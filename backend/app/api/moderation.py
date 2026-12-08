"""Phase 14 三阶 0-Token 硬风控配置、规则、审计日志与 #Mxx 审批工单 REST API。"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from app.gateway.auth import require_admin
from app.services.moderation_guard import (
    ModerationGuard,
    ModerationMode,
    RiskLevel,
    RuleType,
)

moderation_router = APIRouter(prefix="/api/v1/moderation")


class SetModerationModeRequest(BaseModel):
    """单群硬风控三阶模式切换请求。"""

    mode: ModerationMode


class CreateModerationRuleRequest(BaseModel):
    """新增 0-Token 硬风控规则请求（严禁无人值守全自动踢人）。"""

    group_id: str = Field(..., min_length=5, max_length=32)
    rule_type: RuleType
    risk_level: RiskLevel = "MEDIUM"
    config: dict[str, Any] = Field(default_factory=dict)
    is_enabled: bool = True


class UpdateModerationRuleRequest(BaseModel):
    """更新 0-Token 硬风控规则请求。"""

    risk_level: RiskLevel | None = None
    config: dict[str, Any] | None = None
    is_enabled: bool | None = None


@moderation_router.get("/groups/{group_id}", summary="获取指定群的三阶硬风控模式、规则与近期 #Mxx 工单")
def get_group_moderation_overview(
    group_id: str,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    guard: ModerationGuard = request.app.state.moderation_guard
    cfg = guard.get_group_moderation_config(group_id)
    rules = guard.list_v2_rules(group_id=group_id)
    tickets = guard.list_moderation_tickets(group_id=group_id, limit=30)
    audits = guard.list_audit_logs(group_id=group_id, limit=30)
    return {
        "config": cfg,
        "rules": rules,
        "tickets": tickets,
        "audit_logs": audits,
    }


@moderation_router.put("/groups/{group_id}/mode", summary="切换单群硬风控三阶模式（DISABLED / SHADOW_AUDIT / SEMI_AUTO_CONFIRM）")
def set_group_moderation_mode(
    group_id: str,
    body: SetModerationModeRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    guard: ModerationGuard = request.app.state.moderation_guard
    try:
        return guard.set_group_moderation_mode(group_id, body.mode)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@moderation_router.get("/rules", summary="列出 0-Token 硬风控规则")
def list_moderation_rules(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    group_id: str | None = Query(default=None),
) -> dict[str, Any]:
    guard: ModerationGuard = request.app.state.moderation_guard
    items = guard.list_v2_rules(group_id=group_id)
    return {"items": items, "count": len(items)}


@moderation_router.post("/rules", summary="新增 0-Token 硬风控规则")
def create_moderation_rule(
    body: CreateModerationRuleRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    guard: ModerationGuard = request.app.state.moderation_guard
    try:
        item = guard.create_rule(
            group_id=body.group_id,
            rule_type=body.rule_type,
            risk_level=body.risk_level,
            config=body.config,
            is_enabled=body.is_enabled,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return {"item": item}


@moderation_router.patch("/rules/{rule_id}", summary="更新 0-Token 硬风控规则")
def update_moderation_rule(
    rule_id: str,
    body: UpdateModerationRuleRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    guard: ModerationGuard = request.app.state.moderation_guard
    try:
        item = guard.update_rule(
            rule_id,
            risk_level=body.risk_level,
            config=body.config,
            is_enabled=body.is_enabled,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return {"item": item}


@moderation_router.delete("/rules/{rule_id}", summary="删除硬风控规则")
def delete_moderation_rule(
    rule_id: str,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    guard: ModerationGuard = request.app.state.moderation_guard
    return {"deleted": guard.delete_rule(rule_id), "rule_id": rule_id}


@moderation_router.get("/audit-logs", summary="查询影子审计与风控触发记录")
def list_moderation_audit_logs(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    group_id: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=100),
) -> dict[str, Any]:
    guard: ModerationGuard = request.app.state.moderation_guard
    items = guard.list_audit_logs(group_id=group_id, limit=limit)
    return {"items": items, "count": len(items)}


@moderation_router.get("/tickets", summary="查询 #Mxx 5 分钟半自动风控审批工单")
def list_moderation_tickets(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    group_id: str | None = Query(default=None),
    ticket_status: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    guard: ModerationGuard = request.app.state.moderation_guard
    items = guard.list_moderation_tickets(group_id=group_id, status=ticket_status, limit=limit)
    return {"items": items, "count": len(items)}


@moderation_router.post("/tickets/{ticket_id}/confirm", summary="确认并执行 #Mxx 风控处置工单")
async def confirm_moderation_ticket(
    ticket_id: str,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    guard: ModerationGuard = request.app.state.moderation_guard
    try:
        return await guard.confirm_ticket(ticket_id, actor_is_master=True)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@moderation_router.post("/tickets/{ticket_id}/cancel", summary="取消 #Mxx 风控处置工单")
def cancel_moderation_ticket(
    ticket_id: str,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    guard: ModerationGuard = request.app.state.moderation_guard
    try:
        return guard.cancel_ticket(ticket_id, actor_is_master=True)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
