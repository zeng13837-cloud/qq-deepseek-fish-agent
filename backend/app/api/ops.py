"""Phase 5 群/私注入沙盒、群待办台账 (To-Do)、#Txx 群管工单流水与 V1 冻结风控 API。"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from app.gateway.auth import require_admin
from app.gateway.finops_breaker import BudgetTrippedError, ProviderUnavailableError
from app.memory.injector import LayeredPromptInjector
from app.services.group_manager import (
    ActionType,
    GroupManagerService,
    MasterPermissionError,
    ProposalStatus,
    TodoStatus,
)
from app.services.moderation_guard import ModerationGuard

ops_router = APIRouter(prefix="/api/v1")


class PromptPreviewRequest(BaseModel):
    """Web `/lab` 第 3 Tab 群/私上下文注入白盒沙盒请求（不调用 LLM 对话）。"""

    mode: Literal["GROUP", "PRIVATE"] = "GROUP"
    query: str = Field(..., min_length=1, max_length=2000)
    group_id: str = Field(default="", max_length=64)
    top_k: int = Field(default=5, ge=1, le=20)


class CreateTodoRequest(BaseModel):
    """新建群待办事项请求。"""

    title: str = Field(..., min_length=1, max_length=200)
    group_id: str = Field(default="", max_length=64)
    description: str = Field(default="", max_length=2000)
    assignee_qq_id: str = Field(default="", max_length=64)
    due_at: str = Field(default="", max_length=64)
    status: TodoStatus = "DRAFT"
    visibility_scope: Literal["PUBLIC_GROUP", "PRIVATE_OWNER"] = "PUBLIC_GROUP"


class UpdateTodoStatusRequest(BaseModel):
    """更新群待办状态请求。"""

    status: TodoStatus


class CreateProposalRequest(BaseModel):
    """新建 #Txx 群管确认工单请求。"""

    action_type: ActionType
    group_id: str = Field(..., min_length=1, max_length=64)
    payload: dict[str, Any] = Field(default_factory=dict)


@ops_router.post("/lab/prompt-preview", summary="群/私四层上下文注入白盒沙盒预览（不耗对话 LLM）")
async def preview_layered_prompt(
    body: PromptPreviewRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    injector: LayeredPromptInjector = request.app.state.layered_injector
    try:
        bundle = await injector.preview_sandbox(
            mode=body.mode,
            query=body.query,
            group_id=body.group_id,
            top_k=body.top_k,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except (BudgetTrippedError, ProviderUnavailableError) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc
    return bundle.to_whitebox_dict()


@ops_router.get("/ops/sessions", summary="查看群/私短时滑动窗口隔离状态")
def list_short_term_sessions(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    injector: LayeredPromptInjector = request.app.state.layered_injector
    items = injector.window_store.list_sessions()
    return {"items": items, "count": len(items)}


@ops_router.delete("/ops/sessions/{session_key}", summary="清空指定短时滑动窗口（测试/排障用）")
def clear_short_term_session(
    session_key: str,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    injector: LayeredPromptInjector = request.app.state.layered_injector
    cleared = injector.window_store.clear_session(session_key)
    return {"cleared": cleared, "session_key": session_key}


@ops_router.get("/ops/todos", summary="分页查询群待办台账")
def list_todos(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    group_id: str | None = Query(default=None),
    todo_status: Annotated[TodoStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    gm: GroupManagerService = request.app.state.group_manager
    return gm.list_todos(group_id=group_id, status=todo_status, limit=limit, offset=offset)


@ops_router.post("/ops/todos", summary="创建群待办事项")
def create_todo(
    body: CreateTodoRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    gm: GroupManagerService = request.app.state.group_manager
    try:
        item = gm.create_todo(
            title=body.title,
            group_id=body.group_id,
            description=body.description,
            assignee_qq_id=body.assignee_qq_id,
            due_at=body.due_at,
            status=body.status,
            visibility_scope=body.visibility_scope,
            actor_is_master=True,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return {"item": item}


@ops_router.patch("/ops/todos/{todo_id}", summary="更新群待办状态")
def update_todo_status(
    todo_id: str,
    body: UpdateTodoStatusRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    gm: GroupManagerService = request.app.state.group_manager
    try:
        item = gm.update_todo_status(
            todo_id, target_status=body.status, actor_is_master=True
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return {"item": item}


@ops_router.get("/ops/proposals", summary="查询 #Txx 群管确认工单流水（自动刷新过期状态）")
def list_proposals(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    group_id: str | None = Query(default=None),
    proposal_status: Annotated[ProposalStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    gm: GroupManagerService = request.app.state.group_manager
    return gm.list_proposals(
        group_id=group_id, status=proposal_status, limit=limit, offset=offset
    )


@ops_router.post("/ops/proposals", summary="新建 5 分钟 #Txx 群管确认工单")
def create_proposal(
    body: CreateProposalRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    gm: GroupManagerService = request.app.state.group_manager
    try:
        item = gm.create_proposal(
            action_type=body.action_type,
            group_id=body.group_id,
            payload=body.payload,
            trigger_source="MANUAL",
            actor_is_master=True,
        )
    except (ValueError, MasterPermissionError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return {"item": item}


@ops_router.post("/ops/proposals/{ticket_id}/activate", summary="将定时 DRAFT 草案激活为 5 分钟 #Txx 确认工单")
def activate_draft_proposal(
    ticket_id: str,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    gm: GroupManagerService = request.app.state.group_manager
    try:
        return gm.activate_draft_proposal(ticket_id, actor_is_master=True)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@ops_router.post("/ops/proposals/{ticket_id}/confirm", summary="确认执行 #Txx 群管工单")
async def confirm_proposal(
    ticket_id: str,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    gm: GroupManagerService = request.app.state.group_manager
    try:
        return await gm.confirm_proposal(ticket_id, actor_is_master=True)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@ops_router.post("/ops/proposals/{ticket_id}/cancel", summary="取消 #Txx 群管工单")
def cancel_proposal(
    ticket_id: str,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    gm: GroupManagerService = request.app.state.group_manager
    try:
        return gm.cancel_proposal(ticket_id, actor_is_master=True)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@ops_router.get("/ops/moderation", summary="查询 V1 冻结风控守卫只读状态（DISABLED_V1）")
def get_moderation_guard_status(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    group_id: str | None = Query(default=None),
) -> dict[str, Any]:
    guard: ModerationGuard = request.app.state.moderation_guard
    return guard.list_rules(group_id=group_id)
