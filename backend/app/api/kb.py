"""Phase 3 知识库真相源、同源双轨拆分、密级迁移、回收站硬清除与独立拆迁 REST API。"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from app.db.vectors import VisibilityScope
from app.gateway.auth import require_admin
from app.gateway.finops_breaker import BudgetTrippedError, ProviderUnavailableError
from app.memory.isolation import KnowledgeIsolationService
from app.pipeline.contracts import (
    ApprovalRequiredError,
    ChunkConfig,
    ConcurrencyConflictError,
    EmbeddingDimensionMismatchError,
    IsolationViolationError,
)
from app.services.inbox import InboxService

kb_router = APIRouter(prefix="/api/v1/kb")


class DualTrackSaveRequest(BaseModel):
    """同源双轨清洗保存请求（公开正文与主人私密批注物理分流）。"""

    title: str = Field(..., min_length=1, max_length=200)
    public_content_md: str = Field(default="", max_length=300_000)
    private_note_md: str = Field(default="", max_length=300_000)
    visibility_scope: VisibilityScope = "PUBLIC_GROUP"
    doc_kind: Literal[
        "INSIGHT_CARD",
        "PRIVATE_NOTE",
        "TOPIC_DIGEST",
        "DOC_ARCHIVE",
        "CONSENSUS_NOTE",
        "CREATION_DRAFT",
    ] = "INSIGHT_CARD"
    topic_name: str = Field(default="", max_length=100)
    tags: list[str] = Field(default_factory=list)
    maturity_status: Literal[
        "EMERGING", "DISCUSSING", "TO_VERIFY", "ADOPTED", "DISCARDED"
    ] = "EMERGING"
    proposer_qq_id: str | None = None
    source_raw_msg_ids: list[str] = Field(default_factory=list)
    source_att_ids: list[str] = Field(default_factory=list)
    dynamic_metadata: dict[str, Any] = Field(default_factory=dict)
    sync_external_enabled: bool = True
    chunk_strategy_id: str = Field(default="default_paragraph")
    chunk_strategy_version: str = Field(default="v1")
    expected_updated_at: str | None = None


class AutoSaveDraftRequest(BaseModel):
    """浏览器刷新防丢暂存请求。"""

    draft: dict[str, Any] = Field(default_factory=dict)
    expected_updated_at: str | None = None


class PublishDocRequest(BaseModel):
    """定稿发布入库请求（支持指定切片参数覆盖）。"""

    strategy_id: str | None = None
    version: str | None = None
    target_tokens: int | None = Field(default=None, ge=40, le=4000)
    overlap_tokens: int | None = Field(default=None, ge=0, le=2000)
    min_chunk_tokens: int | None = Field(default=None, ge=1, le=1000)
    change_summary: str = Field(default="", max_length=300)


class DeprecateDocRequest(BaseModel):
    """废弃文档请求。"""

    reason: str = Field(default="", max_length=500)
    superseded_by_doc_id: str | None = None


class MigrateVisibilityRequest(BaseModel):
    """密级迁移请求（私密升格公开必须传 confirm_upgrade=true）。"""

    target_scope: VisibilityScope
    confirm_upgrade: bool = False


class RestoreDocRequest(BaseModel):
    """回收站恢复请求。"""

    republish: bool = False


class MigrationZipRequest(BaseModel):
    """按密级导出独立拆迁 ZIP 请求。"""

    target_scope: VisibilityScope
    include_raw_evidence: bool = True


@kb_router.get("/documents", summary="多维筛选查询知识库文档")
def list_kb_documents(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    visibility_scope: str | None = Query(default=None),
    doc_status: str | None = Query(default=None, alias="status"),
    doc_kind: str | None = Query(default=None),
    topic_name: str | None = Query(default=None),
    maturity_status: str | None = Query(default=None),
    phase: str | None = Query(default=None),
    sync_status: str | None = Query(default=None),
    include_recycle_bin: bool = Query(default=False),
    q: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    isolation: KnowledgeIsolationService = request.app.state.isolation
    filter_kwargs = {
        "visibility_scope": visibility_scope,
        "status": doc_status,
        "doc_kind": doc_kind,
        "topic_name": topic_name,
        "maturity_status": maturity_status,
        "phase": phase,
        "sync_status": sync_status,
        "include_recycle_bin": include_recycle_bin,
        "q": q,
    }
    items = isolation.list_documents(**filter_kwargs, limit=limit, offset=offset)
    total = isolation.count_documents(**filter_kwargs)
    return {"items": items, "count": len(items), "total": total}


@kb_router.post("/documents", summary="同源双轨新建知识库文档草稿")
def create_kb_document(
    body: DualTrackSaveRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    isolation: KnowledgeIsolationService = request.app.state.isolation
    try:
        return isolation.save_dual_track(None, **body.model_dump())
    except IsolationViolationError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@kb_router.put("/documents/{doc_id}", summary="同源双轨更新知识库文档")
def update_kb_document(
    doc_id: str,
    body: DualTrackSaveRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    isolation: KnowledgeIsolationService = request.app.state.isolation
    try:
        return isolation.save_dual_track(doc_id, **body.model_dump())
    except ConcurrencyConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "CONCURRENCY_CONFLICT",
                "message": str(exc),
                "latest_updated_at": exc.latest_updated_at,
            },
        ) from exc
    except IsolationViolationError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@kb_router.get("/documents/{doc_id}", summary="获取同源双轨文档融合详情")
def get_kb_document(
    doc_id: str,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    isolation: KnowledgeIsolationService = request.app.state.isolation
    detail = isolation.get_document_detail(doc_id)
    if detail is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"未找到知识库文档: {doc_id}"
        )
    return detail


@kb_router.get("/documents/{doc_id}/raw-evidence", summary="一键穿透查看未篡改原始聊天证据")
def get_kb_document_raw_evidence(
    doc_id: str,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    isolation: KnowledgeIsolationService = request.app.state.isolation
    inbox: InboxService = request.app.state.inbox
    detail = isolation.get_document_detail(doc_id)
    if detail is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"未找到知识库文档: {doc_id}"
        )
    return {
        "doc_id": doc_id,
        **inbox.get_raw_evidence(detail["source_raw_msg_ids"], detail["source_att_ids"]),
    }


@kb_router.get("/documents/{doc_id}/relations", summary="0-Token 查询同轨实体关联知识脉络")
def get_kb_document_relations(
    doc_id: str,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    public_only: bool = Query(default=False),
) -> dict[str, Any]:
    isolation: KnowledgeIsolationService = request.app.state.isolation
    try:
        return isolation.entity_graph.get_document_relations(doc_id, public_only=public_only)
    except IsolationViolationError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@kb_router.get("/documents/{doc_id}/chunks", summary="只读查看文档及其同源私密批注的已切片明细")
def get_kb_document_chunks(
    doc_id: str,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    include_private_note_chunks: bool = Query(default=True),
) -> dict[str, Any]:
    isolation: KnowledgeIsolationService = request.app.state.isolation
    res = isolation.get_document_chunks(
        doc_id, include_private_note_chunks=include_private_note_chunks
    )
    if res is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"未找到知识库文档: {doc_id}"
        )
    return res


@kb_router.patch("/documents/{doc_id}/autosave", summary="0-Token 刷新防丢自动暂存")
def autosave_kb_document(
    doc_id: str,
    body: AutoSaveDraftRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    isolation: KnowledgeIsolationService = request.app.state.isolation
    try:
        return isolation.autosave_draft(
            doc_id, body.draft, expected_updated_at=body.expected_updated_at
        )
    except ConcurrencyConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "CONCURRENCY_CONFLICT",
                "message": str(exc),
                "latest_updated_at": exc.latest_updated_at,
            },
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@kb_router.post("/documents/{doc_id}/publish", summary="切片、双库向量化并单向同步发布")
async def publish_kb_document(
    doc_id: str,
    body: PublishDocRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    isolation: KnowledgeIsolationService = request.app.state.isolation
    chunk_cfg: ChunkConfig | None = None
    if any(
        x is not None
        for x in (
            body.strategy_id,
            body.version,
            body.target_tokens,
            body.overlap_tokens,
            body.min_chunk_tokens,
        )
    ):
        chunk_cfg = isolation.chunker.resolve_config(
            body.strategy_id,
            version=body.version,
            target_tokens=body.target_tokens,
            overlap_tokens=body.overlap_tokens,
            min_chunk_tokens=body.min_chunk_tokens,
        )

    try:
        return await isolation.publish_document(
            doc_id, chunk_config=chunk_cfg, change_summary=body.change_summary
        )
    except EmbeddingDimensionMismatchError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except BudgetTrippedError as exc:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(exc)) from exc
    except ProviderUnavailableError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@kb_router.get("/documents/{doc_id}/versions", summary="查看文档版本快照历史")
def list_kb_document_versions(
    doc_id: str,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    isolation: KnowledgeIsolationService = request.app.state.isolation
    detail = isolation.get_document_detail(doc_id)
    if detail is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"未找到知识库文档: {doc_id}"
        )
    return {"doc_id": doc_id, "versions": detail["versions"]}


@kb_router.post("/documents/{doc_id}/deprecate", summary="标记文档为已废弃（退出默认检索）")
def deprecate_kb_document(
    doc_id: str,
    body: DeprecateDocRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    isolation: KnowledgeIsolationService = request.app.state.isolation
    try:
        return isolation.deprecate_document(
            doc_id, reason=body.reason, superseded_by_doc_id=body.superseded_by_doc_id
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@kb_router.post("/documents/{doc_id}/migrate-visibility", summary="执行公开/私密密级原子迁移")
async def migrate_kb_visibility(
    doc_id: str,
    body: MigrateVisibilityRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    isolation: KnowledgeIsolationService = request.app.state.isolation
    try:
        return await isolation.migrate_visibility(
            doc_id, body.target_scope, confirm_upgrade=body.confirm_upgrade
        )
    except IsolationViolationError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ApprovalRequiredError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except BudgetTrippedError as exc:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@kb_router.post("/documents/{doc_id}/recycle", summary="软删除至 30 天回收站（即时退出检索）")
def recycle_kb_document(
    doc_id: str,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    isolation: KnowledgeIsolationService = request.app.state.isolation
    try:
        return isolation.soft_delete_to_recycle_bin(doc_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@kb_router.post("/documents/{doc_id}/restore", summary="从回收站恢复文档")
async def restore_kb_document(
    doc_id: str,
    body: RestoreDocRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    isolation: KnowledgeIsolationService = request.app.state.isolation
    try:
        return await isolation.restore_from_recycle_bin(doc_id, republish=body.republish)
    except EmbeddingDimensionMismatchError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except BudgetTrippedError as exc:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(exc)) from exc
    except ProviderUnavailableError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@kb_router.delete("/documents/{doc_id}/purge", summary="四端级联彻底硬清除（零隐私残留）")
def purge_kb_document(
    doc_id: str,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    cascade_private_children: bool = Query(default=False),
) -> dict[str, Any]:
    isolation: KnowledgeIsolationService = request.app.state.isolation
    try:
        return isolation.hard_purge_document(
            doc_id, cascade_private_children=cascade_private_children
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@kb_router.post("/documents/{doc_id}/export/retry", summary="手动重试或触发外部知识库单向导出")
def retry_kb_export(
    doc_id: str,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    isolation: KnowledgeIsolationService = request.app.state.isolation
    try:
        return {"doc_id": doc_id, "exports": isolation.retry_export(doc_id)}
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@kb_router.post("/export/migration-zip", summary="按密级流式导出独立拆迁 ZIP 包（零交叉引用）")
def export_migration_zip(
    body: MigrationZipRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> FileResponse:
    isolation: KnowledgeIsolationService = request.app.state.isolation
    zip_path = isolation.build_migration_zip_file(
        body.target_scope, include_raw_evidence=body.include_raw_evidence
    )
    return FileResponse(
        path=zip_path,
        media_type="application/zip",
        filename=zip_path.name,
        background=BackgroundTask(zip_path.unlink, missing_ok=True),
    )
