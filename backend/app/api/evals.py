"""黄金测试题集（golden_queries）CRUD 与一键回归对比 REST API。"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from app.gateway.auth import require_admin
from app.gateway.finops_breaker import ProviderUnavailableError
from app.pipeline.contracts import SearchScope
from app.services.golden_eval import (
    EvalAlreadyRunningError,
    EvalBudgetBlockedError,
    GoldenEvalService,
)

evals_router = APIRouter(prefix="/api/v1/evals")


class GoldenQueryCreateRequest(BaseModel):
    """创建黄金测试题请求。"""

    title: str = Field(..., min_length=1, max_length=120)
    query_text: str = Field(..., min_length=1, max_length=2000)
    search_scope: SearchScope = "ALL"
    expected_doc_ids: list[str] = Field(default_factory=list)
    expected_keywords: list[str] = Field(default_factory=list)


class GoldenQueryUpdateRequest(BaseModel):
    """更新黄金测试题请求。"""

    title: str | None = Field(default=None, min_length=1, max_length=120)
    query_text: str | None = Field(default=None, min_length=1, max_length=2000)
    search_scope: SearchScope | None = None
    expected_doc_ids: list[str] | None = None
    expected_keywords: list[str] | None = None


class RunGoldenQueriesRequest(BaseModel):
    """一键回测黄金测试题集请求。"""

    query_ids: list[str] | None = None
    top_k: int = Field(default=5, ge=1, le=30)
    vec_weight: float = Field(default=0.65, ge=0.0, le=1.0)
    bm25_weight: float = Field(default=0.35, ge=0.0, le=1.0)
    min_score: float = Field(default=0.0, ge=0.0, le=1.0)


@evals_router.get("/golden-queries", summary="分页查询黄金测试题集与最近得分")
def list_golden_queries(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    search_scope: Annotated[SearchScope | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    svc: GoldenEvalService = request.app.state.golden_eval
    return svc.list_queries(search_scope=search_scope, limit=limit, offset=offset)


@evals_router.post("/golden-queries", summary="新建黄金测试题")
def create_golden_query(
    body: GoldenQueryCreateRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: GoldenEvalService = request.app.state.golden_eval
    try:
        return svc.create_query(**body.model_dump())
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc


@evals_router.put("/golden-queries/{query_id}", summary="更新黄金测试题")
def update_golden_query(
    query_id: str,
    body: GoldenQueryUpdateRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: GoldenEvalService = request.app.state.golden_eval
    try:
        return svc.update_query(query_id, **body.model_dump())
    except ValueError as exc:
        msg = str(exc)
        code = (
            status.HTTP_404_NOT_FOUND
            if "未找到" in msg
            else status.HTTP_422_UNPROCESSABLE_ENTITY
        )
        raise HTTPException(status_code=code, detail=msg) from exc


@evals_router.delete("/golden-queries/{query_id}", summary="删除黄金测试题")
def delete_golden_query(
    query_id: str,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: GoldenEvalService = request.app.state.golden_eval
    try:
        return svc.delete_query(query_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@evals_router.post("/golden-queries/run", summary="一键回测黄金测试集并计算 Delta 对比")
async def run_golden_queries(
    body: RunGoldenQueriesRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: GoldenEvalService = request.app.state.golden_eval
    try:
        return await svc.run_queries(**body.model_dump())
    except EvalAlreadyRunningError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except EvalBudgetBlockedError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(exc)
        ) from exc
    except ProviderUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc
