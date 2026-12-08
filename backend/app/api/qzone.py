"""QQ 空间图文说说管理、权限自由度设置与图文合成台 REST API。"""

from __future__ import annotations

import json
from typing import Annotated, Any

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
    status,
)
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.gateway.auth import require_admin
from app.services.qzone_publisher import (
    QZoneError,
    QZonePermissionError,
    QZoneService,
    guess_media_mime,
)

qzone_router = APIRouter(prefix="/api/v1/qzone")


class QZoneSettingsUpdateRequest(BaseModel):
    """更新后台 QQ 空间发送权限与自由度分级配置。"""

    freedom_mode: str | None = Field(default=None, max_length=32)
    default_visibility: str | None = Field(default=None, max_length=32)
    allow_ai_rewrite: bool | None = None
    daily_post_limit: int | None = Field(default=None, ge=1, le=20)
    min_interval_minutes: int | None = Field(default=None, ge=0, le=1440)
    default_tone_prompt: str | None = Field(default=None, max_length=300)


@qzone_router.get("/settings", summary="查询 QQ 空间说说权限自由度与今日限额状态")
def get_qzone_settings(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: QZoneService = request.app.state.qzone
    return svc.get_settings()


@qzone_router.put("/settings", summary="更新 QQ 空间说说权限自由度、默认可见性与冷却限额")
def update_qzone_settings(
    body: QZoneSettingsUpdateRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: QZoneService = request.app.state.qzone
    try:
        return svc.update_settings(
            freedom_mode=body.freedom_mode,
            default_visibility=body.default_visibility,
            allow_ai_rewrite=body.allow_ai_rewrite,
            daily_post_limit=body.daily_post_limit,
            min_interval_minutes=body.min_interval_minutes,
            default_tone_prompt=body.default_tone_prompt,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@qzone_router.get("/materials", summary="多源一键选材（灵感卡/开源兵器库/A-B商业情报/群精华）")
def list_qzone_materials(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    limit: int = Query(default=12, ge=1, le=30),
) -> dict[str, Any]:
    svc: QZoneService = request.app.state.qzone
    return svc.list_material_candidates(limit_per_source=limit)


@qzone_router.get("/posts", summary="查询 QQ 空间说说草稿、待确认与发布台账")
def list_qzone_posts(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    status_filter: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    svc: QZoneService = request.app.state.qzone
    items = svc.list_posts(limit=limit, status_filter=status_filter)
    return {"items": items, "count": len(items)}


@qzone_router.post("/posts", summary="从 Web 后台创建或直发 QQ 空间图文说说（最多 9 图）")
async def create_qzone_post(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    content_text: Annotated[str, Form()] = "",
    use_ai_rewrite: Annotated[bool, Form()] = False,
    visibility_mode: Annotated[str | None, Form()] = None,
    publish_immediately: Annotated[bool, Form()] = False,
    material_doc_ids_json: Annotated[str, Form()] = "[]",
    confirm_private_material: Annotated[bool, Form()] = False,
    images: Annotated[list[UploadFile], File()] = (),  # type: ignore[assignment]
) -> dict[str, Any]:
    svc: QZoneService = request.app.state.qzone
    file_tuples: list[tuple[str, bytes]] = []
    for up in images:
        raw = await up.read()
        if raw:
            file_tuples.append((up.filename or "image.jpg", raw))
    try:
        parsed_mat_ids = json.loads(material_doc_ids_json or "[]")
        mat_ids = [str(x) for x in parsed_mat_ids] if isinstance(parsed_mat_ids, list) else []
    except ValueError:
        mat_ids = []

    try:
        return await svc.create_post(
            source_channel="WEB_ADMIN",
            source_prompt=content_text,
            uploaded_images=file_tuples,
            use_ai_rewrite=use_ai_rewrite,
            visibility_mode=visibility_mode,
            request_direct_publish=publish_immediately,
            material_doc_ids=mat_ids,
            confirm_private_material=confirm_private_material,
        )
    except QZonePermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except (ValueError, QZoneError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@qzone_router.post("/posts/{post_id}/confirm", summary="确认并执行发送指定说说")
async def confirm_qzone_post(
    post_id: str,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: QZoneService = request.app.state.qzone
    try:
        return await svc.confirm_post(post_id)
    except QZonePermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@qzone_router.post("/posts/{post_id}/retry", summary="重试发送失败或兜底的说说")
async def retry_qzone_post(
    post_id: str,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: QZoneService = request.app.state.qzone
    try:
        return await svc.retry_post(post_id)
    except QZonePermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@qzone_router.post("/posts/{post_id}/cancel", summary="取消待确认或兜底说说")
def cancel_qzone_post(
    post_id: str,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: QZoneService = request.app.state.qzone
    try:
        return svc.cancel_post(post_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@qzone_router.delete("/posts/{post_id}", summary="删除说说台账记录与本地配图")
def delete_qzone_post(
    post_id: str,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: QZoneService = request.app.state.qzone
    if not svc.delete_post(post_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"未找到说说: {post_id}")
    return {"deleted": True, "post_id": post_id}


@qzone_router.get("/posts/{post_id}/media/{filename}", summary="鉴权预览说说配图")
def preview_qzone_media(
    post_id: str,
    filename: str,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> FileResponse:
    svc: QZoneService = request.app.state.qzone
    path = svc.resolve_media_file(post_id, filename)
    if path is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="未找到配图文件")
    return FileResponse(
        path=path,
        media_type=guess_media_mime(path),
        headers={"X-Content-Type-Options": "nosniff"},
    )
