"""Phase 12 全站悬浮智能体 REST API 路由（/api/v1/agent/floating/*）。"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from app.gateway.auth import require_admin
from app.services.floating_agent import FloatingAgentService

floating_agent_router = APIRouter(prefix="/api/v1/agent/floating", tags=["floating-agent"])


class FloatingChatRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=2000)
    session_id: str = Field(default="global_floating", max_length=64)
    current_route: str = Field(default="/", max_length=200)
    page_context: dict[str, Any] = Field(default_factory=dict)
    target_id: str | None = Field(default=None, max_length=128)
    offline_only: bool = False
    explicit_trigger: bool = True


@floating_agent_router.get("/status", summary="0-Token 获取全站悬浮智能体状态与预算熔断开关")
def get_floating_status(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: FloatingAgentService = request.app.state.floating_agent
    return svc.get_status()


@floating_agent_router.get("/diagnose", summary="0-Token 执行四段式只读故障定位")
def run_floating_diagnose(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    query: str = Query(default="", max_length=500),
    target_id: str | None = Query(default=None, max_length=128),
    current_route: str = Query(default="/", max_length=200),
) -> dict[str, Any]:
    svc: FloatingAgentService = request.app.state.floating_agent
    return svc.diagnose_system(query=query, target_id=target_id, current_route=current_route)


@floating_agent_router.get("/governance", summary="0-Token 执行全站数据治理只读盘点")
def get_floating_governance(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    stale_days: Annotated[int, Query(ge=1, le=90)] = 7,
) -> dict[str, Any]:
    svc: FloatingAgentService = request.app.state.floating_agent
    return svc.get_governance_audit(stale_days=stale_days)


@floating_agent_router.get("/history", summary="读取 WEB_COPILOT 隔离对话历史")
def get_floating_history(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    session_id: str = Query(default="global_floating", max_length=64),
) -> dict[str, Any]:
    svc: FloatingAgentService = request.app.state.floating_agent
    return svc.get_history(session_id=session_id)


@floating_agent_router.delete("/history", summary="清空 WEB_COPILOT 隔离对话历史")
def clear_floating_history(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    session_id: str = Query(default="global_floating", max_length=64),
) -> dict[str, Any]:
    svc: FloatingAgentService = request.app.state.floating_agent
    return svc.clear_history(session_id=session_id)


@floating_agent_router.post("/chat", summary="显式触发全站悬浮智能体（支持断网/熔断 0-Token 自动兜底）")
async def post_floating_chat(
    body: FloatingChatRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: FloatingAgentService = request.app.state.floating_agent
    try:
        return await svc.chat(
            body.question,
            session_id=body.session_id,
            current_route=body.current_route,
            page_context=body.page_context,
            target_id=body.target_id,
            offline_only=body.offline_only,
            explicit_trigger=body.explicit_trigger,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
