"""Phase 15 每周三层商情洞察、AI 6 维商业案例库、反茧房调权与老板汇报 REST API。"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from app.gateway.auth import require_admin
from app.services.weekly_insight import (
    BossReportTemplate,
    CredibilityGrade,
    WeeklyInsightService,
)

insights_router = APIRouter(prefix="/api/v1/insights")


class InsightsSettingsUpdateRequest(BaseModel):
    """每周洞察调度、关注提示词、外源 RSS 与偏好权重更新请求。"""

    enabled: bool | None = None
    cron: str | None = Field(default=None, max_length=64)
    custom_focus_prompt: str | None = Field(default=None, max_length=1000)
    proactive_nudge_enabled: bool | None = None
    rss_sources: list[dict[str, Any]] | None = None
    topic_weights: dict[str, float] | None = None


class RunWeeklyReportRequest(BaseModel):
    """手动/立即生成每周三层洞察请求。"""

    force: bool = True
    extra_links: list[dict[str, Any]] | None = None
    custom_focus_prompt: str | None = Field(default=None, max_length=1000)
    use_llm: bool = True


class CardFeedbackRequest(BaseModel):
    """周报卡片旁快捷按钮反馈请求（戳中/无感/一键转存待审箱）。"""

    title: str = Field(..., min_length=1, max_length=200)
    topic: str = Field(default="AI商业落地", max_length=60)
    action: Literal["hit", "meh", "save_to_inbox"]
    summary: str = Field(default="", max_length=1000)
    url: str = Field(default="", max_length=500)


class NlWeightFeedbackRequest(BaseModel):
    """自然语言偏好调权提案请求（0-Token 严格拦截高危权限修改）。"""

    instruction: str = Field(..., min_length=1, max_length=500)
    source: str = Field(default="WEB", max_length=32)
    auto_apply: bool = False


class RollbackWeightsRequest(BaseModel):
    """回滚权重至历史快照请求。"""

    snapshot_id: str | None = Field(default=None, max_length=64)


class UpsertBizCaseRequest(BaseModel):
    """录入或更新 AI 企业化落地 6 维真实商业案例请求。"""

    doc_id: str | None = Field(default=None, max_length=64)
    title: str = Field(..., min_length=1, max_length=200)
    industry_baseline: dict[str, Any] = Field(default_factory=dict)
    tech_solution: dict[str, Any] = Field(default_factory=dict)
    tco: dict[str, Any] = Field(default_factory=dict)
    roi_profit: dict[str, Any] = Field(default_factory=dict)
    pitfalls: dict[str, Any] = Field(default_factory=dict)
    source_url: str = Field(default="", max_length=500)
    published_at: str = Field(default="", max_length=32)
    credibility_grade: CredibilityGrade = "B"
    cross_sources: list[str] = Field(default_factory=list)
    exaggerated_flag: bool = False
    is_counter_sample: bool = False
    visibility_scope: Literal["PUBLIC_GROUP", "PRIVATE_OWNER"] = "PUBLIC_GROUP"
    topic_name: str = Field(default="AI商业落地", max_length=64)
    publish_immediately: bool = True


class BossReportRequest(BaseModel):
    """三套老板汇报模板与结构化 JSON 导出请求（C 级案例硬拦截）。"""

    case_doc_ids: list[str] = Field(..., min_length=1, max_length=20)
    template_kind: BossReportTemplate = "ROI_BRIEF"
    provider_id: str | None = Field(default=None, max_length=64)
    model_override: str | None = Field(default=None, max_length=128)
    custom_instruction: str = Field(default="", max_length=1000)
    use_llm: bool = True


@insights_router.get("/settings", summary="查询每周商情洞察配置、外源 RSS、权重与四道反茧房规则")
def get_insights_settings(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: WeeklyInsightService = request.app.state.weekly_insight
    return svc.get_settings()


@insights_router.put("/settings", summary="更新每周洞察定时开关、外源列表、专注提示词与轻量主动建议开关")
def update_insights_settings(
    body: InsightsSettingsUpdateRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: WeeklyInsightService = request.app.state.weekly_insight
    return svc.update_settings(**body.model_dump())


@insights_router.post("/weights/reset", summary="一键重置关注雷达权重与连续上榜疲劳计数")
def reset_insights_weights(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: WeeklyInsightService = request.app.state.weekly_insight
    return svc.reset_weights()


@insights_router.post("/weights/rollback", summary="将雷达关注权重一键回滚至历史快照")
def rollback_insights_weights(
    body: RollbackWeightsRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: WeeklyInsightService = request.app.state.weekly_insight
    try:
        return svc.rollback_weights(snapshot_id=body.snapshot_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@insights_router.post("/feedback/card", summary="周报卡片快捷反馈（戳中 +权 / 无感 -权 / 一键转存待审箱）")
def submit_card_feedback(
    body: CardFeedbackRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: WeeklyInsightService = request.app.state.weekly_insight
    return svc.record_card_feedback(**body.model_dump())


@insights_router.post("/feedback/nl", summary="自然语言偏好调权提案（0-Token 严格拒绝高危权限越权）")
def propose_nl_feedback(
    body: NlWeightFeedbackRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: WeeklyInsightService = request.app.state.weekly_insight
    try:
        return svc.propose_nl_weight_adjustment(**body.model_dump())
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@insights_router.post("/feedback/nl/{proposal_id}/apply", summary="应用自然语言权重变更提案")
def apply_nl_proposal(
    proposal_id: str,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: WeeklyInsightService = request.app.state.weekly_insight
    try:
        return svc.apply_weight_proposal(proposal_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@insights_router.get("/reports", summary="列出已生成的每周三层主动洞察周报")
def list_weekly_reports(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    limit: int = Query(default=12, ge=1, le=50),
) -> dict[str, Any]:
    svc: WeeklyInsightService = request.app.state.weekly_insight
    items = svc.list_reports(limit=limit)
    return {"items": items, "count": len(items)}


@insights_router.get("/reports/{doc_id}", summary="获取单期每周三层商情洞察详情")
def get_weekly_report(
    doc_id: str,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: WeeklyInsightService = request.app.state.weekly_insight
    item = svc.get_report(doc_id)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="未找到指定周报文档")
    return item


@insights_router.post("/reports/run", summary="立即生成一份「1 份内生复盘 + 3 层外源发现 + 6 维案例」周报")
async def run_weekly_report(
    body: RunWeeklyReportRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: WeeklyInsightService = request.app.state.weekly_insight
    return await svc.generate_weekly_report(**body.model_dump())


@insights_router.get("/cases", summary="查询 AI 企业化落地 6 维真实商业案例库")
def list_biz_cases(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    grade: str | None = Query(default=None),
    include_c_grade: bool = Query(default=True),
    include_stale: bool = Query(default=True),
    limit: int = Query(default=100, ge=1, le=200),
) -> dict[str, Any]:
    svc: WeeklyInsightService = request.app.state.weekly_insight
    items = svc.list_biz_cases(
        grade=grade,
        include_c_grade=include_c_grade,
        include_stale=include_stale,
        limit=limit,
    )
    return {"items": items, "count": len(items)}


@insights_router.post("/cases", summary="手工录入或更新 AI 企业化落地 6 维商业盈利案例")
def upsert_biz_case(
    body: UpsertBizCaseRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: WeeklyInsightService = request.app.state.weekly_insight
    try:
        return {"item": svc.upsert_biz_case(**body.model_dump())}
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@insights_router.post("/boss-report", summary="基于已选 A/B 级商业案例生成三套老板汇报与 JSON 导出包（C 级物理拦截）")
async def create_boss_report(
    body: BossReportRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: WeeklyInsightService = request.app.state.weekly_insight
    try:
        return await svc.generate_boss_report(**body.model_dump())
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@insights_router.post("/nudge/evaluate", summary="触发评估事件驱动轻量私聊建议（受养号护盾保护）")
async def evaluate_proactive_nudge(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    force_check: bool = Query(default=False),
) -> dict[str, Any]:
    svc: WeeklyInsightService = request.app.state.weekly_insight
    return await svc.evaluate_proactive_nudge(force_check=force_check)
