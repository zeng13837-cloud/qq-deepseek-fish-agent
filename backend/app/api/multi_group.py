"""Phase 14 多群隔离管理、agent_kb_mount 授权矩阵、紧急静默总闸与群文件三态对账 REST API。"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from app.adapters.onebot_v11 import OneBotAPIError
from app.gateway.auth import require_admin
from app.pipeline.contracts import IsolationViolationError
from app.services.group_file_sync import GroupFileSyncService
from app.services.multi_group import GroupType, MultiGroupService

multi_group_router = APIRouter(prefix="/api/v1/groups")


class UpsertGroupRequest(BaseModel):
    """注册或更新 QQ 群档案及运行策略请求。"""

    qq_group_id: str = Field(..., min_length=5, max_length=18)
    group_name: str = Field(default="", max_length=80)
    group_type: GroupType = "INCUBATION"
    scene_template: str | None = Field(default=None, max_length=64)
    at_trigger_mode: Literal["ALL_COOLDOWN", "MASTER_WHITELIST"] = "ALL_COOLDOWN"
    at_cooldown_sec: int = Field(default=30, ge=0, le=3600)
    whitelist_qq_ids: list[str] | None = None
    runtime_patch: dict[str, Any] | None = None


class EmergencyMuteRequest(BaseModel):
    """0-Token 一键紧急静默总闸请求（支持全群 ALL 或指定单群）。"""

    group_id: str = Field(default="ALL", max_length=32)
    muted: bool = True


class SetMountRequest(BaseModel):
    """agent_kb_mount 跨群知识库挂载授权请求（严禁 PRIVATE_OWNER）。"""

    source_group_id: str = Field(..., min_length=5, max_length=32)
    target_group_id: str = Field(..., min_length=5, max_length=32)
    target_phase: str = Field(default="*", max_length=32)
    visibility_scope: str = Field(default="PUBLIC_GROUP", max_length=32)
    access_mode: Literal["READ_ONLY", "READ_WRITE"] = "READ_ONLY"
    is_enabled: bool = True


class ConfirmExternalDeleteRequest(BaseModel):
    """确认 QQ 端已外部删除群文件对应知识文档转 DEPRECATED 请求。"""

    att_id: str = Field(..., min_length=3, max_length=64)
    doc_ids: list[str] | None = None


class ConfirmSupersedeRequest(BaseModel):
    """确认文件群同名新版取代旧版文档请求。"""

    old_doc_id: str = Field(..., min_length=3, max_length=64)
    new_doc_id: str | None = Field(default=None, max_length=64)


@multi_group_router.get("", summary="列出全部已接入 QQ 群与单群策略/预算水位（过滤 GLOBAL_OWNER）")
def list_groups(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: MultiGroupService = request.app.state.multi_group
    groups = svc.list_groups()
    shield = svc.account_shield.get_status() if svc.account_shield is not None else {}
    return {
        "groups": groups,
        "count": len(groups),
        "emergency_global_mute": bool(shield.get("emergency_global_mute", False)),
        "quiet_nursing_mode": bool(shield.get("quiet_nursing_mode", False)),
    }


@multi_group_router.post("", summary="新增或更新 QQ 群类型、白名单、单群预算硬墙与防线策略")
def upsert_group(
    body: UpsertGroupRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: MultiGroupService = request.app.state.multi_group
    try:
        item = svc.upsert_group(
            qq_group_id=body.qq_group_id,
            group_name=body.group_name,
            group_type=body.group_type,
            scene_template=body.scene_template,
            at_trigger_mode=body.at_trigger_mode,
            at_cooldown_sec=body.at_cooldown_sec,
            whitelist_qq_ids=body.whitelist_qq_ids,
            runtime_patch=body.runtime_patch,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return {"group": item}


@multi_group_router.post("/{group_id}/probe", summary="0-Token 异步只读探测群管理员权限与群文件支持度")
async def probe_group_capabilities(
    group_id: str,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: MultiGroupService = request.app.state.multi_group
    try:
        return await svc.probe_group_capabilities(group_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@multi_group_router.post("/emergency-mute", summary="0-Token 一键紧急静默总闸（单群或全群）")
def toggle_emergency_mute(
    body: EmergencyMuteRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: MultiGroupService = request.app.state.multi_group
    try:
        return svc.set_emergency_mute(group_id=body.group_id, muted=body.muted)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@multi_group_router.get("/mounts", summary="查看 agent_kb_mount 跨群知识库隔离挂载矩阵")
def list_group_mounts(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    source_group_id: str | None = Query(default=None),
) -> dict[str, Any]:
    svc: MultiGroupService = request.app.state.multi_group
    items = svc.list_mounts(source_group_id=source_group_id)
    return {"items": items, "count": len(items)}


@multi_group_router.post("/mounts", summary="授权跨群只读公开库挂载（物理拒绝 PRIVATE_OWNER）")
def set_group_mount(
    body: SetMountRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: MultiGroupService = request.app.state.multi_group
    try:
        item = svc.set_mount(
            source_group_id=body.source_group_id,
            target_group_id=body.target_group_id,
            target_phase=body.target_phase,
            visibility_scope=body.visibility_scope,
            access_mode=body.access_mode,
            is_enabled=body.is_enabled,
        )
    except IsolationViolationError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return {"item": item}


@multi_group_router.delete("/mounts/{mount_id}", summary="取消跨群知识库挂载授权")
def delete_group_mount(
    mount_id: str,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: MultiGroupService = request.app.state.multi_group
    deleted = svc.delete_mount(mount_id)
    return {"deleted": deleted, "mount_id": mount_id}


@multi_group_router.get("/{group_id}/files/reconciliation", summary="0-Token 获取文件管理群三态对账台账")
def get_group_file_reconciliation(
    group_id: str,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    sync_svc: GroupFileSyncService = request.app.state.group_file_sync
    return sync_svc.get_reconciliation_view(group_id)


@multi_group_router.post("/{group_id}/files/reconcile", summary="0-Token 触发文件管理群 QQ 群文件三态增量对账")
async def reconcile_group_files(
    group_id: str,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    sync_svc: GroupFileSyncService = request.app.state.group_file_sync
    try:
        return await sync_svc.reconcile_group_files(group_id)
    except OneBotAPIError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc


@multi_group_router.post("/{group_id}/files/confirm-delete", summary="主人确认外部删档对应文档转 DEPRECATED")
def confirm_external_deleted_file(
    group_id: str,
    body: ConfirmExternalDeleteRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    sync_svc: GroupFileSyncService = request.app.state.group_file_sync
    try:
        return sync_svc.confirm_external_deletion_deprecate(
            group_id=group_id,
            att_id=body.att_id,
            doc_ids=body.doc_ids,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@multi_group_router.post("/{group_id}/files/confirm-supersede", summary="确认同名新版取代旧版文档（旧版转 DEPRECATED）")
def confirm_version_supersede(
    group_id: str,
    body: ConfirmSupersedeRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    sync_svc: GroupFileSyncService = request.app.state.group_file_sync
    try:
        return sync_svc.confirm_version_supersede(
            group_id=group_id,
            old_doc_id=body.old_doc_id,
            new_doc_id=body.new_doc_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
