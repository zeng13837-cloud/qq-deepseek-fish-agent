"""Phase 1 数据采集、存量扫描、Web 手工导入、热备管理与 OneBot 反向 WS 路由。"""

from __future__ import annotations

import json
from typing import Annotated, Any, Literal

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
    WebSocket,
    status,
)
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.adapters.onebot_v11 import OneBotAPIError, OneBotV11Adapter
from app.gateway.auth import require_admin
from app.services.backup_alert import BackupAndAlertService
from app.services.ingest import IngestService

ingest_router = APIRouter(prefix="/api/v1")
ws_router = APIRouter()


class ManualNoteRequest(BaseModel):
    """Web 后台手工新建笔记请求。"""

    title: str = Field(default="", max_length=200)
    content: str = Field(..., min_length=1, max_length=100_000)
    visibility_scope: Literal["PUBLIC_GROUP", "PRIVATE_OWNER"] = "PRIVATE_OWNER"


@ws_router.websocket("/ws/onebot")
async def onebot_reverse_ws(websocket: WebSocket) -> None:
    """OneBot v11 (NapCatQQ) 反向 WebSocket 接入点。"""
    onebot: OneBotV11Adapter = websocket.app.state.onebot
    if not onebot.authenticate_websocket(websocket):
        await websocket.close(code=1008, reason="Unauthorized OneBot WS token")
        return
    await onebot.handle_websocket(websocket)


@ingest_router.get("/ingest/status", summary="获取采集通道、权限、补拉状态与待审计数")
def ingest_status(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    onebot: OneBotV11Adapter = request.app.state.onebot
    ingest: IngestService = request.app.state.ingest
    backup_alert: BackupAndAlertService = request.app.state.backup_alert
    core_db = request.app.state.core_db

    with core_db.session() as session:
        profile = session.execute(
            text(
                "SELECT qq_group_id, group_name, bot_group_role, last_backfill_msg_id, last_backfill_time "
                "FROM group_profiles "
                "WHERE id != 'GLOBAL_OWNER' AND COALESCE(qq_group_id, '') != 'GLOBAL_OWNER' "
                "ORDER BY CASE WHEN id = 'prof_incubation_main' THEN 0 ELSE 1 END, created_at ASC "
                "LIMIT 1"
            )
        ).mappings().first()
        total_raw = int(session.execute(text("SELECT COUNT(*) FROM raw_messages")).scalar_one())
        total_att = int(session.execute(text("SELECT COUNT(*) FROM raw_attachments")).scalar_one())

    return {
        "onebot": onebot.status_snapshot(),
        "group_profile": dict(profile) if profile else None,
        "backfill": ingest.backfill_status,
        "pending_brief": backup_alert.compute_pending_brief_stats(),
        "totals": {"raw_messages": total_raw, "raw_attachments": total_att},
    }


@ingest_router.get("/ingest/messages", summary="分页查询原始消息与关联附件")
def list_raw_messages(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    status_filter: str | None = Query(default=None, alias="status"),
    visibility_scope: str | None = Query(default=None),
    group_id: str | None = Query(default=None),
    include_noise: bool = Query(default=False),
    include_recalled: bool = Query(default=True),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    core_db = request.app.state.core_db
    conditions = ["1=1"]
    params: dict[str, Any] = {"limit": limit, "offset": offset}

    if status_filter:
        conditions.append("m.status = :status_filter")
        params["status_filter"] = status_filter
    if visibility_scope:
        conditions.append("m.visibility_scope = :scope")
        params["scope"] = visibility_scope
    if group_id:
        conditions.append("m.group_id = :gid")
        params["gid"] = group_id.strip()
    if not include_noise:
        conditions.append("m.is_local_noise = 0")
    if not include_recalled:
        conditions.append("m.is_recalled = 0")

    where_sql = " AND ".join(conditions)
    with core_db.session() as session:
        rows = session.execute(
            text(
                f"""
                SELECT m.id, m.source_type, m.visibility_scope, m.onebot_message_id,
                       m.sender_qq_id, m.sender_card_snapshot, mi.custom_alias,
                       m.plain_text, m.raw_segments_json, m.unpacked_cards_json,
                       m.msg_timestamp, m.is_recalled, m.is_system_command, m.is_local_noise,
                       m.status, m.created_at
                FROM raw_messages m
                LEFT JOIN member_identities mi ON mi.qq_user_id = m.sender_qq_id
                WHERE {where_sql}
                ORDER BY m.msg_timestamp DESC, m.created_at DESC
                LIMIT :limit OFFSET :offset
                """
            ),
            params,
        ).mappings().all()

        msg_ids = [r["id"] for r in rows]
        atts_by_msg: dict[str, list[dict[str, Any]]] = {}
        if msg_ids:
            placeholders = ",".join(f":mid_{idx}" for idx in range(len(msg_ids)))
            att_params = {f"mid_{idx}": mid for idx, mid in enumerate(msg_ids)}
            att_rows = session.execute(
                text(
                    f"""
                    SELECT id, raw_message_id, attachment_type, original_filename,
                           file_size_bytes, local_rel_path, normalized_url, sha256_hash,
                           download_status, parse_status, extracted_text_md
                    FROM raw_attachments
                    WHERE raw_message_id IN ({placeholders})
                    """
                ),
                att_params,
            ).mappings().all()
            for att in att_rows:
                atts_by_msg.setdefault(str(att["raw_message_id"]), []).append(dict(att))

    items = []
    for row in rows:
        item = dict(row)
        item["raw_segments"] = json.loads(item.pop("raw_segments_json") or "[]")
        item["unpacked_cards"] = json.loads(item.pop("unpacked_cards_json") or "[]")
        item["attachments"] = atts_by_msg.get(str(row["id"]), [])
        items.append(item)

    return {"items": items, "count": len(items)}


@ingest_router.post("/ingest/backfill", summary="手动触发断点补拉历史群消息")
async def trigger_backfill(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    group_id: str | None = Query(default=None),
) -> dict[str, Any]:
    ingest: IngestService = request.app.state.ingest
    return await ingest.run_backfill(group_id=group_id)


@ingest_router.post("/ingest/scan-group-files", summary="0-Token 扫描存量群文件目录入待审箱")
async def scan_group_files(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    group_id: str | None = Query(default=None),
) -> dict[str, Any]:
    ingest: IngestService = request.app.state.ingest
    try:
        return await ingest.scan_group_files(group_id=group_id)
    except OneBotAPIError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc


@ingest_router.post("/ingest/notes", summary="Web 后台手工新建笔记进入待审箱")
def create_manual_note(
    body: ManualNoteRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    ingest: IngestService = request.app.state.ingest
    return ingest.create_manual_note(
        title=body.title,
        content=body.content,
        visibility_scope=body.visibility_scope,
    )


@ingest_router.post("/ingest/upload", summary="Web 后台手工上传历史文档/聊天导出")
async def upload_manual_file(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    file: Annotated[UploadFile, File(...)],
    visibility_scope: Annotated[
        Literal["PUBLIC_GROUP", "PRIVATE_OWNER"], Form()
    ] = "PRIVATE_OWNER",
    note: Annotated[str, Form()] = "",
) -> dict[str, Any]:
    ingest: IngestService = request.app.state.ingest

    async def _file_chunks():
        while True:
            chunk = await file.read(65536)
            if not chunk:
                break
            yield chunk

    try:
        return await ingest.ingest_uploaded_file(
            chunks=_file_chunks(),
            filename=file.filename or "upload.bin",
            mime_type=file.content_type or "application/octet-stream",
            visibility_scope=visibility_scope,
            note=note,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=str(exc),
        ) from exc


@ingest_router.get("/system/backups", summary="查看可用在线备份包列表")
def list_system_backups(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    backup_alert: BackupAndAlertService = request.app.state.backup_alert
    return {
        "last_backup": backup_alert.last_backup_info,
        "backups": backup_alert.list_backups(),
    }


@ingest_router.post("/system/backups", summary="立即执行一次 SQLite 在线安全热备")
async def create_system_backup(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    backup_alert: BackupAndAlertService = request.app.state.backup_alert
    return await backup_alert.run_online_backup()


@ingest_router.get("/system/backups/{filename}", summary="安全下载指定备份包")
def download_system_backup(
    filename: str,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> FileResponse:
    backup_alert: BackupAndAlertService = request.app.state.backup_alert
    resolved = backup_alert.resolve_backup_file(filename)
    if resolved is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="备份文件不存在或文件名不合法",
        )
    return FileResponse(
        path=resolved,
        media_type="application/zip",
        filename=resolved.name,
    )
