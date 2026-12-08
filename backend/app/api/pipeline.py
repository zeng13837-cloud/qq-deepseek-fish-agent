"""Phase 3 五段管线、待审聚簇、雷达初筛、A/B 试切与白盒 RAG 调试 REST API。"""

from __future__ import annotations

import mimetypes
from dataclasses import asdict
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.db.init_db import DEFAULT_PROFILE_ID
from app.gateway.auth import require_admin
from app.gateway.finops_breaker import BudgetTrippedError, ProviderUnavailableError
from app.pipeline.contracts import (
    AntiCrawlError,
    ApprovalRequiredError,
    ChunkConfig,
    SearchScope,
    UnsafeUrlError,
    UnsupportedFormatError,
)
from app.pipeline.registry import PipelineRegistry
from app.services.inbox import InboxService
from app.services.ingest_rules import IngestRulesService

pipeline_router = APIRouter(prefix="/api/v1/pipeline")


class RadarUpdateRequest(BaseModel):
    """情报关注雷达配置更新请求。"""

    profile_id: str = Field(default=DEFAULT_PROFILE_ID)
    topics: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    focus_directions: list[str] = Field(default_factory=list)
    exclude_terms: list[str] = Field(default_factory=list)


class ScreenBatchRequest(BaseModel):
    """手动纯文字批处理初筛请求。"""

    raw_msg_ids: list[str] = Field(default_factory=list)
    profile_id: str = Field(default=DEFAULT_PROFILE_ID)


class BatchStatusRequest(BaseModel):
    """批量修改原始消息状态请求。"""

    raw_msg_ids: list[str] = Field(..., min_length=1)
    target_status: Literal[
        "UNPROCESSED",
        "AI_SCREENED",
        "IN_CLEANING",
        "ARCHIVED_TO_KB",
        "IGNORED_NOISE",
        "DEFERRED",
    ]


class ParseAttachmentRequest(BaseModel):
    """人工批准解析附件请求（必须显式传 approved=true）。"""

    approved: bool = False
    max_vlm_pages: int = Field(default=10, ge=1, le=50)
    force: bool = False


class ManualPasteRequest(BaseModel):
    """防爬网页手工粘贴正文补录请求。"""

    pasted_text_md: str = Field(..., min_length=1, max_length=200_000)


class ChunkStrategySpec(BaseModel):
    """单套切片参数规格。"""

    strategy_id: str = Field(default="default_paragraph")
    version: str = Field(default="v1")
    target_tokens: int = Field(default=450, ge=40, le=4000)
    overlap_tokens: int = Field(default=80, ge=0, le=2000)
    min_chunk_tokens: int = Field(default=40, ge=1, le=1000)


class ChunkABPreviewRequest(BaseModel):
    """A/B 试切对比纯计算请求。"""

    text_body: str = Field(..., min_length=1, max_length=200_000)
    strategy_a: ChunkStrategySpec = Field(default_factory=ChunkStrategySpec)
    strategy_b: ChunkStrategySpec = Field(
        default_factory=lambda: ChunkStrategySpec(
            strategy_id="short_insight",
            target_tokens=220,
            overlap_tokens=40,
            min_chunk_tokens=30,
        )
    )


class DebugRetrieveRequest(BaseModel):
    """白盒 RAG 混合检索调试台请求。"""

    query: str = Field(..., min_length=1, max_length=2000)
    search_scope: SearchScope = "ALL"
    top_k: int = Field(default=5, ge=1, le=30)
    vec_weight: float = Field(default=0.65, ge=0.0, le=1.0)
    bm25_weight: float = Field(default=0.35, ge=0.0, le=1.0)
    min_score: float = Field(default=0.0, ge=0.0, le=1.0)
    reranker_mode: Literal["noop", "rrf", "remote"] = "noop"
    use_entity_graph: bool = False


@pipeline_router.get("/registry", summary="查看五段管线已注册组件与默认装配")
def inspect_pipeline_registry(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    reg: PipelineRegistry = request.app.state.pipeline_registry
    return reg.describe()


@pipeline_router.get("/inbox/clusters", summary="按时间间隔聚簇获取待审原始消息")
def list_inbox_clusters(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    visibility_scope: str | None = Query(default=None),
    group_id: str | None = Query(default=None),
    statuses: str | None = Query(default=None),
    gap_minutes: int = Query(default=5, ge=1, le=120),
    max_cluster_size: int = Query(default=30, ge=1, le=100),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    inbox: InboxService = request.app.state.inbox
    status_tuple = (
        tuple(s.strip() for s in statuses.split(",") if s.strip())
        if statuses
        else ("UNPROCESSED", "AI_SCREENED")
    )
    return inbox.list_time_clusters(
        visibility_scope=visibility_scope,
        group_id=group_id,
        statuses=status_tuple,
        gap_minutes=gap_minutes,
        max_cluster_size=max_cluster_size,
        limit=limit,
        offset=offset,
    )


@pipeline_router.get("/radar", summary="读取当前情报关注雷达配置")
def get_radar(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    profile_id: str = Query(default=DEFAULT_PROFILE_ID),
) -> dict[str, Any]:
    inbox: InboxService = request.app.state.inbox
    try:
        return inbox.get_attention_radar(profile_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@pipeline_router.put("/radar", summary="更新情报关注雷达配置")
def update_radar(
    body: RadarUpdateRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    inbox: InboxService = request.app.state.inbox
    try:
        return inbox.update_attention_radar(
            body.profile_id,
            topics=body.topics,
            keywords=body.keywords,
            focus_directions=body.focus_directions,
            exclude_terms=body.exclude_terms,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@pipeline_router.post("/screen/batch", summary="关注雷达引导的纯文字批处理初筛")
async def screen_batch(
    body: ScreenBatchRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    reg: PipelineRegistry = request.app.state.pipeline_registry
    cleaner = reg.get_cleaner()
    try:
        out = await cleaner.screen_messages(body.raw_msg_ids, body.profile_id)
        return asdict(out)
    except BudgetTrippedError as exc:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(exc)) from exc
    except ProviderUnavailableError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc


@pipeline_router.post("/messages/status", summary="批量标记待审消息状态")
def mark_messages_status(
    body: BatchStatusRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    inbox: InboxService = request.app.state.inbox
    return inbox.batch_mark_status(body.raw_msg_ids, body.target_status)


@pipeline_router.post("/attachments/{att_id}/estimate", summary="0-Token 预估附件扫描件占比与解析费用")
def estimate_attachment(
    att_id: str,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    reg: PipelineRegistry = request.app.state.pipeline_registry
    parser = reg.get_parser()
    try:
        return asdict(parser.estimate(att_id))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@pipeline_router.post("/attachments/{att_id}/parse", summary="经人工批准后解析附件或抓取网页")
async def parse_attachment(
    att_id: str,
    body: ParseAttachmentRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    reg: PipelineRegistry = request.app.state.pipeline_registry
    parser = reg.get_parser()
    try:
        out = await parser.parse(
            att_id,
            approved=body.approved,
            max_vlm_pages=body.max_vlm_pages,
            force=body.force,
        )
        return asdict(out)
    except ApprovalRequiredError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except UnsafeUrlError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except AntiCrawlError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    except UnsupportedFormatError as exc:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, detail=str(exc)
        ) from exc
    except BudgetTrippedError as exc:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(exc)) from exc
    except ProviderUnavailableError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        msg = str(exc)
        code = (
            status.HTTP_404_NOT_FOUND
            if "未找到" in msg
            else status.HTTP_400_BAD_REQUEST
        )
        raise HTTPException(status_code=code, detail=msg) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc


_SAFE_INLINE_MIMES = frozenset(
    {"image/png", "image/jpeg", "image/webp", "image/gif", "application/pdf"}
)


@pipeline_router.get(
    "/attachments/{att_id}/preview",
    summary="鉴权读取原始附件预览流（严格防路径穿越与存储型 XSS）",
)
def preview_attachment_file(
    att_id: str,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> FileResponse:
    core_db = request.app.state.core_db
    settings = request.app.state.settings
    with core_db.session() as session:
        att = session.execute(
            text(
                "SELECT id, local_rel_path, mime_type, original_filename "
                "FROM raw_attachments WHERE id = :id"
            ),
            {"id": att_id},
        ).mappings().first()
    if att is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"未找到附件记录: {att_id}"
        )

    rel_raw = str(att["local_rel_path"] or "").strip()
    if not rel_raw:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="附件尚未本地落盘或仅保留外链"
        )

    base_dir = settings.raw_attachments_dir.resolve()
    rel_normalized = rel_raw.replace("\\", "/").removeprefix("raw_attachments/")
    rel_path_obj = Path(rel_normalized)
    if rel_path_obj.is_absolute():
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="非法绝对附件路径")

    try:
        resolved = (base_dir / rel_path_obj).resolve()
    except OSError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="非法附件路径") from exc

    if resolved == base_dir or not resolved.is_relative_to(base_dir):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="拒绝访问越界路径附件"
        )
    if not resolved.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="本地附件原文件已缺失"
        )

    guessed_mime, _ = mimetypes.guess_type(resolved.name)
    raw_mime = str(att["mime_type"] or guessed_mime or "application/octet-stream").lower()
    is_inline = raw_mime in _SAFE_INLINE_MIMES
    media_type = raw_mime if is_inline else "application/octet-stream"
    disp = "inline" if is_inline else "attachment"
    return FileResponse(
        path=resolved,
        media_type=media_type,
        filename=str(att["original_filename"] or resolved.name),
        content_disposition_type=disp,
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, max-age=300",
            "Content-Security-Policy": "default-src 'none'; sandbox",
        },
    )


@pipeline_router.post("/attachments/{att_id}/manual-paste", summary="防爬失败后手工粘贴正文补录")
def manual_paste_attachment(
    att_id: str,
    body: ManualPasteRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    reg: PipelineRegistry = request.app.state.pipeline_registry
    parser = reg.get_parser()
    try:
        return asdict(parser.manual_paste(att_id, body.pasted_text_md))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@pipeline_router.get("/chunking/templates", summary="获取切片预设模板及人话解释气泡元数据")
def get_chunking_templates(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    reg: PipelineRegistry = request.app.state.pipeline_registry
    chunker = reg.get_chunker()
    return {"templates": [asdict(p) for p in chunker.list_presets()]}


@pipeline_router.post("/chunking/ab-preview", summary="纯计算 A/B 试切对比预览（0 写库、0 Token）")
def preview_chunking_ab(
    body: ChunkABPreviewRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    reg: PipelineRegistry = request.app.state.pipeline_registry
    chunker = reg.get_chunker()
    cfg_a = ChunkConfig(**body.strategy_a.model_dump())
    cfg_b = ChunkConfig(**body.strategy_b.model_dump())
    return asdict(chunker.compare_ab(body.text_body, cfg_a, cfg_b))


@pipeline_router.post("/retrieve/debug", summary="白盒 RAG 混合检索调试台")
async def debug_retrieve(
    body: DebugRetrieveRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    reg: PipelineRegistry = request.app.state.pipeline_registry
    retriever = reg.get_debug_retriever()
    try:
        res = await retriever.retrieve(
            body.query,
            top_k=body.top_k,
            vec_weight=body.vec_weight,
            bm25_weight=body.bm25_weight,
            min_score=body.min_score,
            search_scope=body.search_scope,
            reranker_mode=body.reranker_mode,
            use_entity_graph=body.use_entity_graph,
        )
        return asdict(res)
    except BudgetTrippedError as exc:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(exc)) from exc
    except ProviderUnavailableError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc


@pipeline_router.get("/evolution/stats", summary="获取数据库演进仪表盘全口径 0-Token 统计")
def get_evolution_stats(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    inbox: InboxService = request.app.state.inbox
    return inbox.get_evolution_stats()


class IngestRuleSpec(BaseModel):
    """单条白盒手动 / 半自动分流规则。"""

    id: str | None = None
    name: str = Field(default="自定义分流规则", max_length=80)
    enabled: bool = True
    source_group_ids: list[str] = Field(default_factory=list)
    content_types: list[str] = Field(default_factory=list)
    platforms: list[str] = Field(default_factory=list)
    topic_keywords: list[str] = Field(default_factory=list)
    action: Literal["MANUAL_WHITEBOX", "LOW_COST_HALF_AUTO"] = "MANUAL_WHITEBOX"


class IngestRulesUpdateRequest(BaseModel):
    """分流规则集更新请求。"""

    profile_id: str = Field(default=DEFAULT_PROFILE_ID)
    default_channel: Literal["MANUAL_WHITEBOX", "LOW_COST_HALF_AUTO"] = "MANUAL_WHITEBOX"
    half_auto_prefer_free_model: bool = True
    rules: list[IngestRuleSpec] = Field(default_factory=list)


class HalfAutoScreenRequest(BaseModel):
    """低成本半自动初筛请求。"""

    raw_msg_ids: list[str] = Field(..., min_length=1)
    profile_id: str = Field(default=DEFAULT_PROFILE_ID)
    force: bool = False


@pipeline_router.get("/ingest-rules", summary="读取白盒学习手动 / 轻内容半自动分流规则")
def get_ingest_rules(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    profile_id: str = Query(default=DEFAULT_PROFILE_ID),
) -> dict[str, Any]:
    rules_svc: IngestRulesService = request.app.state.ingest_rules
    try:
        return rules_svc.get_rules(profile_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@pipeline_router.put("/ingest-rules", summary="更新白盒学习手动 / 轻内容半自动分流规则")
def update_ingest_rules(
    body: IngestRulesUpdateRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    rules_svc: IngestRulesService = request.app.state.ingest_rules
    try:
        return rules_svc.update_rules(
            profile_id=body.profile_id,
            default_channel=body.default_channel,
            half_auto_prefer_free_model=body.half_auto_prefer_free_model,
            rules=[r.model_dump() for r in body.rules],
        )
    except ValueError as exc:
        msg = str(exc)
        code = status.HTTP_404_NOT_FOUND if "未找到" in msg else status.HTTP_400_BAD_REQUEST
        raise HTTPException(status_code=code, detail=msg) from exc


@pipeline_router.post("/ingest-rules/half-auto-screen", summary="执行低成本半自动初筛并保留可解剖轨迹")
async def run_half_auto_screen(
    body: HalfAutoScreenRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    rules_svc: IngestRulesService = request.app.state.ingest_rules
    try:
        return await rules_svc.process_half_auto(
            body.raw_msg_ids,
            profile_id=body.profile_id,
            force=body.force,
        )
    except BudgetTrippedError as exc:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(exc)) from exc
    except ProviderUnavailableError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc


@pipeline_router.get("/messages/{raw_msg_id}/trace", summary="只读查看消息分流判定与半自动处理轨迹")
def get_message_trace(
    raw_msg_id: str,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    rules_svc: IngestRulesService = request.app.state.ingest_rules
    try:
        return rules_svc.get_processing_trace(raw_msg_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
