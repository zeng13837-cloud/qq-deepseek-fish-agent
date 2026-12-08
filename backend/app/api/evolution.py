"""Phase 6 进化引擎 REST API：防重定时调度、/纠偏 提案箱、专题滚动摘要与影子重索引。"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from app.db.init_db import DEFAULT_PROFILE_ID
from app.db.vectors import VisibilityScope
from app.gateway.auth import require_admin
from app.gateway.finops_breaker import BudgetTrippedError, ProviderUnavailableError
from app.memory.core_memory import (
    MemoryBudgetExceededError,
    MemoryCategory,
    MemoryLayer,
)
from app.memory.proposals import (
    MemoryProposalService,
    ProposalSource,
    ProposalStateConflictError,
    ProposalStatus,
    ReviewAction,
)
from app.pipeline.contracts import (
    ApprovalRequiredError,
    ConcurrencyConflictError,
    EmbeddingDimensionMismatchError,
    ReindexAlreadyRunningError,
)
from app.services.scheduler_jobs import SchedulerJobsService
from app.services.shadow_reindex import ShadowReindexService
from app.services.topic_digest import TopicDigestService

evolution_router = APIRouter(prefix="/api/v1/evolution")


class SchedulerConfigUpdateRequest(BaseModel):
    """定时初筛、群务提案与待审简报配置更新请求。"""

    profile_id: str = Field(default=DEFAULT_PROFILE_ID, max_length=64)
    auto_screen_enabled: bool | None = None
    auto_screen_cron: str | None = Field(default=None, max_length=64)
    screen_batch_limit: int | None = Field(default=None, ge=1, le=45)
    group_proposal_enabled: bool | None = None
    group_proposal_cron: str | None = Field(default=None, max_length=64)
    digest_brief_enabled: bool | None = None
    digest_brief_cron: str | None = Field(default=None, max_length=64)


class CreateMemoryProposalRequest(BaseModel):
    """Web 调试台 / 沙盒送回记忆纠偏提案请求。"""

    proposal_source: ProposalSource = "WEB_LOG_FEEDBACK"
    proposed_title: str = Field(..., min_length=1, max_length=120)
    proposed_content: str = Field(..., min_length=1, max_length=10000)
    proposed_layer: MemoryLayer = "L1_SOP"
    proposed_category: MemoryCategory = "SOP_RULE"
    target_memory_id: str | None = None
    group_id: str = Field(default="", max_length=64)
    original_query: str = Field(default="", max_length=4000)
    original_answer: str = Field(default="", max_length=10000)
    retrieved_context: list[dict[str, Any]] = Field(default_factory=list)


class ReviewMemoryProposalRequest(BaseModel):
    """四态审批记忆纠偏提案请求。"""

    action: ReviewAction
    title: str | None = Field(default=None, min_length=1, max_length=120)
    content: str | None = Field(default=None, min_length=1, max_length=10000)
    memory_layer: MemoryLayer | None = None
    category: MemoryCategory | None = None
    visibility_scope: VisibilityScope | None = None
    priority: int = Field(default=100, ge=1, le=9999)
    merge_target_memory_id: str | None = None
    change_reason: str = Field(default="", max_length=300)


class RebuildDigestRequest(BaseModel):
    """按单轨隔离生成/更新专题滚动摘要请求。"""

    topic_name: str = Field(..., min_length=1, max_length=100)
    visibility_scope: VisibilityScope = "PUBLIC_GROUP"


class ReindexEstimateRequest(BaseModel):
    """影子重索引 0-Token 费用预估请求。"""

    visibility_scope: VisibilityScope = "PUBLIC_GROUP"
    provider_id: str | None = None
    target_model_id: str | None = Field(default=None, max_length=128)


class ReindexStartRequest(BaseModel):
    """启动不断服影子重索引请求（必须 explicit approved=true）。"""

    visibility_scope: VisibilityScope = "PUBLIC_GROUP"
    approved: bool = False
    provider_id: str | None = None
    target_model_id: str | None = Field(default=None, max_length=128)


# ================= 1. 防重定时流水线与异步任务 =================


@evolution_router.get("/scheduler/config", summary="读取 Phase 6 定时调度开关与最近执行状态")
def get_scheduler_config(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    profile_id: str = Query(default=DEFAULT_PROFILE_ID),
) -> dict[str, Any]:
    svc: SchedulerJobsService = request.app.state.scheduler_jobs
    return svc.get_scheduler_config(profile_id=profile_id)


@evolution_router.put("/scheduler/config", summary="更新定时初筛/群务提案开关并热重载 APScheduler")
def update_scheduler_config(
    body: SchedulerConfigUpdateRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: SchedulerJobsService = request.app.state.scheduler_jobs
    try:
        updated = svc.update_scheduler_config(**body.model_dump())
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=f"Cron 表达式非法: {exc}"
        ) from exc

    scheduler = getattr(request.app.state, "scheduler", None)
    if scheduler is not None:
        svc.sync_apscheduler_jobs(scheduler)
    return updated


@evolution_router.post("/scheduler/run-screen", summary="触发一次防重纯文字定时初筛（空跑 0-Token 跳过）")
async def trigger_scheduled_screen(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    force: bool = Query(default=False),
) -> dict[str, Any]:
    svc: SchedulerJobsService = request.app.state.scheduler_jobs
    try:
        return await svc.run_initial_screen_job(force=force)
    except BudgetTrippedError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(exc)
        ) from exc
    except ProviderUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@evolution_router.post("/scheduler/run-group-proposal", summary="触发生成定时群务整理 DRAFT 草案")
async def trigger_scheduled_group_proposal(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    force: bool = Query(default=False),
) -> dict[str, Any]:
    svc: SchedulerJobsService = request.app.state.scheduler_jobs
    try:
        return await svc.run_group_proposal_job(force=force)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@evolution_router.get("/jobs", summary="分页查询 async_jobs 后台任务队列")
def list_async_jobs(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    job_type: str | None = Query(default=None),
    limit: Annotated[int, Query(ge=1, le=200)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    svc: SchedulerJobsService = request.app.state.scheduler_jobs
    return svc.list_async_jobs(job_type=job_type, limit=limit, offset=offset)


# ================= 2. /纠偏 记忆提案箱与冲突标红 =================


@evolution_router.get("/memory-proposals", summary="查询记忆变更与 /纠偏 提案箱（含冲突详情）")
def list_memory_proposals(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    proposal_status: Annotated[ProposalStatus | None, Query(alias="status")] = None,
    proposal_source: Annotated[ProposalSource | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    svc: MemoryProposalService = request.app.state.memory_proposals
    return svc.list_proposals(
        status=proposal_status,
        proposal_source=proposal_source,
        limit=limit,
        offset=offset,
    )


@evolution_router.post("/memory-proposals", summary="从 Web 沙盒或调试台送回记忆纠偏提案（自动冲突检测）")
def create_memory_proposal(
    body: CreateMemoryProposalRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: MemoryProposalService = request.app.state.memory_proposals
    try:
        item = svc.create_proposal(**body.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return {"item": item}


@evolution_router.post(
    "/memory-proposals/{proposal_id}/review",
    summary="四态原子审批纠偏提案（L0 超 800T 严格返回 422 阻断）",
)
def review_memory_proposal(
    proposal_id: str,
    body: ReviewMemoryProposalRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: MemoryProposalService = request.app.state.memory_proposals
    try:
        return svc.review_proposal(proposal_id, **body.model_dump())
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ProposalStateConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except MemoryBudgetExceededError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=exc.to_detail()
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


# ================= 3. 专题滚动摘要层 =================


@evolution_router.get("/topic-digests", summary="查询双轨已发布专题及其 TOPIC_DIGEST 滚动摘要状态")
def list_topic_digests(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    visibility_scope: Annotated[VisibilityScope | None, Query()] = None,
) -> dict[str, Any]:
    svc: TopicDigestService = request.app.state.topic_digest
    items = svc.list_topics(visibility_scope=visibility_scope)
    return {"items": items, "count": len(items)}


@evolution_router.post("/topic-digests/rebuild", summary="按单一密级轨道合成并发布专题滚动摘要")
async def rebuild_topic_digest(
    body: RebuildDigestRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: TopicDigestService = request.app.state.topic_digest
    try:
        return await svc.rebuild_digest(
            topic_name=body.topic_name, visibility_scope=body.visibility_scope
        )
    except (ConcurrencyConflictError, EmbeddingDimensionMismatchError) as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except BudgetTrippedError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(exc)
        ) from exc
    except ProviderUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc


# ================= 4. 维度兼容影子重索引 =================


@evolution_router.get("/reindex/overview", summary="查询双轨 ACTIVE 向量索引代次与影子重索引任务流水")
def get_reindex_overview(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: ShadowReindexService = request.app.state.shadow_reindex
    return svc.get_overview()


@evolution_router.post("/reindex/estimate", summary="0-Token 预估影子重索引切片数与预算可行性")
def estimate_shadow_reindex(
    body: ReindexEstimateRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: ShadowReindexService = request.app.state.shadow_reindex
    return svc.estimate(
        scope=body.visibility_scope,
        provider_id=body.provider_id,
        target_model_id=body.target_model_id,
    )


@evolution_router.post("/reindex/start", summary="启动不断服影子重索引异步任务（需 approved=true）")
async def start_shadow_reindex(
    body: ReindexStartRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: ShadowReindexService = request.app.state.shadow_reindex
    try:
        job = await svc.start_reindex(
            scope=body.visibility_scope,
            approved=body.approved,
            provider_id=body.provider_id,
            target_model_id=body.target_model_id,
        )
    except ApprovalRequiredError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except BudgetTrippedError as exc:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(exc)) from exc
    except ProviderUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc
    except ReindexAlreadyRunningError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return {"job": job}


@evolution_router.get("/reindex/jobs/{job_id}", summary="查询单个影子重索引任务实时进度")
def get_shadow_reindex_job(
    job_id: str,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: ShadowReindexService = request.app.state.shadow_reindex
    job = svc.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"未找到任务 {job_id}")
    return {"job": job}
