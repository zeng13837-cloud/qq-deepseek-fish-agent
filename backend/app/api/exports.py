"""Phase 8 飞书公开/私密双 Wiki 单向同步管理与自检接口（仅鉴权后台）。"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from app.db.vectors import VisibilityScope
from app.gateway.auth import require_admin

exports_router = APIRouter(prefix="/api/v1/exports/feishu")


class FeishuToggleRequest(BaseModel):
    """运行时飞书同步总开关切换请求。"""

    enabled: bool


class FeishuBackfillRequest(BaseModel):
    """历史已发布并勾选外推文档一键补推请求。"""

    visibility_scope: VisibilityScope | None = None
    limit: int = Field(default=100, ge=1, le=500)


class FeishuRetryFailedRequest(BaseModel):
    """批量重试同步失败条目请求。"""

    doc_ids: list[str] | None = None


@exports_router.get("/status", summary="获取飞书双 Wiki 同步脱敏配置、队列水位与失败明细")
def get_feishu_sync_status(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    feishu_sync = request.app.state.feishu_sync
    return feishu_sync.get_status_summary()


@exports_router.put("/toggle", summary="免重启切换飞书双 Wiki 同步运行态总开关")
def toggle_feishu_sync(
    body: FeishuToggleRequest,
    request: Request,
    admin_user: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    feishu_sync = request.app.state.feishu_sync
    try:
        return feishu_sync.set_runtime_enabled(body.enabled, actor=admin_user)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc


@exports_router.post("/test-connection", summary="实时测试飞书应用与公开/私密双空间连通权限")
async def test_feishu_connection(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    feishu_sync = request.app.state.feishu_sync
    return await feishu_sync.test_connection(timeout_sec=8.0)


@exports_router.post("/backfill", summary="一键异步补推历史已发布且勾选外推的知识条目")
def backfill_feishu_sync(
    body: FeishuBackfillRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    feishu_sync = request.app.state.feishu_sync
    try:
        return feishu_sync.backfill_pending(
            visibility_scope=body.visibility_scope, limit=body.limit
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc


@exports_router.post("/retry-failed", summary="一键重试飞书同步失败映射条目")
def retry_failed_feishu_sync(
    body: FeishuRetryFailedRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    feishu_sync = request.app.state.feishu_sync
    try:
        return feishu_sync.retry_failed(doc_ids=body.doc_ids)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc
