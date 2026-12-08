"""L0/L1 核心记忆、SOP 可视化纠偏与一键历史回滚 REST API。"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from app.db.vectors import VisibilityScope
from app.gateway.auth import require_admin
from app.memory.core_memory import (
    CoreMemoryService,
    MemoryBudgetExceededError,
    MemoryCategory,
    MemoryLayer,
)

memories_router = APIRouter(prefix="/api/v1/memories")


class CreateMemoryRequest(BaseModel):
    """新建核心记忆或 SOP 规则请求。"""

    title: str = Field(..., min_length=1, max_length=120)
    content: str = Field(..., min_length=1, max_length=10000)
    memory_layer: MemoryLayer = "L1_SOP"
    category: MemoryCategory = "SOP_RULE"
    visibility_scope: VisibilityScope = "PRIVATE_OWNER"
    priority: int = Field(default=100, ge=1, le=9999)
    is_enabled: bool = True
    source_ref: str = Field(default="web_admin", max_length=120)
    change_reason: str = Field(default="初始创建", max_length=300)


class UpdateMemoryRequest(BaseModel):
    """更新核心记忆或 SOP 规则请求。"""

    title: str | None = Field(default=None, min_length=1, max_length=120)
    content: str | None = Field(default=None, min_length=1, max_length=10000)
    memory_layer: MemoryLayer | None = None
    category: MemoryCategory | None = None
    visibility_scope: VisibilityScope | None = None
    priority: int | None = Field(default=None, ge=1, le=9999)
    is_enabled: bool | None = None
    change_reason: str = Field(default="后台编辑更新", max_length=300)


class RollbackMemoryRequest(BaseModel):
    """历史快照一键回滚请求。"""

    version_no: int = Field(..., ge=1)
    change_reason: str = Field(default="", max_length=300)


@memories_router.get("", summary="查询生效及归档核心记忆与 L0 800-Token 实时水位")
def list_memories(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    memory_layer: str | None = Query(default=None),
    category: str | None = Query(default=None),
    visibility_scope: str | None = Query(default=None),
    is_enabled: bool | None = Query(default=None),
) -> dict[str, Any]:
    svc: CoreMemoryService = request.app.state.core_memory
    return svc.list_memories(
        memory_layer=memory_layer,
        category=category,
        visibility_scope=visibility_scope,
        is_enabled=is_enabled,
    )


@memories_router.post("", summary="新建 L0/L1 核心记忆（超 800 Token 红线返回 422）")
def create_memory(
    body: CreateMemoryRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: CoreMemoryService = request.app.state.core_memory
    try:
        item = svc.create_memory(**body.model_dump())
    except MemoryBudgetExceededError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=exc.to_detail(),
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return {"item": item, "l0_budget": svc.get_l0_budget_summary()}


@memories_router.put("/{memory_id}", summary="更新核心记忆并记录新版本快照")
def update_memory(
    memory_id: str,
    body: UpdateMemoryRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: CoreMemoryService = request.app.state.core_memory
    try:
        item = svc.update_memory(memory_id, **body.model_dump())
    except MemoryBudgetExceededError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=exc.to_detail(),
        ) from exc
    except ValueError as exc:
        msg = str(exc)
        code = status.HTTP_404_NOT_FOUND if "未找到" in msg else status.HTTP_400_BAD_REQUEST
        raise HTTPException(status_code=code, detail=msg) from exc
    return {"item": item, "l0_budget": svc.get_l0_budget_summary()}


@memories_router.delete("/{memory_id}", summary="删除指定核心记忆")
def delete_memory(
    memory_id: str,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: CoreMemoryService = request.app.state.core_memory
    try:
        res = svc.delete_memory(memory_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return {**res, "l0_budget": svc.get_l0_budget_summary()}


@memories_router.get("/{memory_id}/versions", summary="查看核心记忆版本历史快照")
def list_memory_versions(
    memory_id: str,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: CoreMemoryService = request.app.state.core_memory
    try:
        versions = svc.list_versions(memory_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return {"memory_id": memory_id, "versions": versions}


@memories_router.post("/{memory_id}/rollback", summary="一键回滚核心记忆至指定历史版本")
def rollback_memory(
    memory_id: str,
    body: RollbackMemoryRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: CoreMemoryService = request.app.state.core_memory
    try:
        item = svc.rollback_memory(
            memory_id, version_no=body.version_no, change_reason=body.change_reason
        )
    except MemoryBudgetExceededError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=exc.to_detail(),
        ) from exc
    except ValueError as exc:
        msg = str(exc)
        code = status.HTTP_404_NOT_FOUND if "未找到" in msg else status.HTTP_400_BAD_REQUEST
        raise HTTPException(status_code=code, detail=msg) from exc
    return {"item": item, "l0_budget": svc.get_l0_budget_summary()}
