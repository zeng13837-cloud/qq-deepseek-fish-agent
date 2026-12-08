"""Phase 12 4 合 1 专业白盒实验室 REST API（/api/v1/lab/*）。"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from app.gateway.auth import require_admin
from app.pipeline.contracts import SearchScope
from app.services.whitebox_lab import WhiteboxLabService

lab_v2_router = APIRouter(prefix="/api/v1/lab")


class SandboxVariantConfig(BaseModel):
    """控制变量沙盒单组配置参数。"""

    top_k: int = Field(default=5, ge=1, le=20)
    vec_weight: float = Field(default=0.65, ge=0.0, le=1.0)
    bm25_weight: float = Field(default=0.35, ge=0.0, le=1.0)
    min_score: float = Field(default=0.0, ge=0.0, le=1.0)
    reranker_mode: Literal["noop", "rrf", "remote"] = "noop"
    use_entity_graph: bool = False
    target_tokens: int = Field(default=450, ge=40, le=4000)
    overlap_tokens: int = Field(default=80, ge=0, le=2000)


class SandboxCompareRequest(BaseModel):
    """控制变量左右对比请求。"""

    query: str = Field(..., min_length=1, max_length=2000)
    search_scope: SearchScope = "ALL"
    baseline: SandboxVariantConfig = Field(default_factory=SandboxVariantConfig)
    experiment: SandboxVariantConfig = Field(
        default_factory=lambda: SandboxVariantConfig(
            vec_weight=0.5, bm25_weight=0.5, reranker_mode="rrf", use_entity_graph=True
        )
    )
    golden_query_ids: list[str] = Field(default_factory=list)
    sample_text: str | None = Field(default=None, max_length=100_000)


class CaseDiagnoseRequest(BaseModel):
    """真实病例诊断微任务调优复测请求。"""

    vec_weight: float = Field(default=0.5, ge=0.0, le=1.0)
    bm25_weight: float = Field(default=0.5, ge=0.0, le=1.0)
    reranker_mode: Literal["noop", "rrf", "remote"] = "rrf"
    use_entity_graph: bool = True
    top_k: int = Field(default=5, ge=1, le=20)


class DlIntuitionRequest(BaseModel):
    """深度学习直觉透视请求（真实库切片余弦聚簇与分词分析）。"""

    query: str = Field(..., min_length=1, max_length=2000)
    search_scope: SearchScope = "ALL"
    top_k: int = Field(default=6, ge=1, le=12)


@lab_v2_router.get("/curriculum", summary="获取新手阶梯导览与白话三件套术语气泡")
def get_lab_curriculum(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: WhiteboxLabService = request.app.state.whitebox_lab
    return svc.get_curriculum()


@lab_v2_router.get("/xray/candidates", summary="列出可供 X 光显微镜透视的真实库样本")
def list_xray_candidates(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    limit: int = Query(default=24, ge=1, le=100),
) -> dict[str, Any]:
    svc: WhiteboxLabService = request.app.state.whitebox_lab
    return svc.list_xray_candidates(limit=limit)


@lab_v2_router.get("/xray/trace/{item_type}/{item_id}", summary="0-Token 展开全链路 X 光变换与表映射")
def inspect_xray_trace(
    item_type: Literal["kb_doc", "raw_msg", "attachment"],
    item_id: str,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: WhiteboxLabService = request.app.state.whitebox_lab
    try:
        return svc.inspect_xray_trace(item_type, item_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@lab_v2_router.post("/sandbox/compare", summary="运行控制变量左右对比沙盒（支持黄金题 Delta）")
async def compare_sandbox_configs(
    body: SandboxCompareRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: WhiteboxLabService = request.app.state.whitebox_lab
    return await svc.run_sandbox_compare(
        query=body.query,
        search_scope=body.search_scope,
        baseline=body.baseline.model_dump(),
        experiment=body.experiment.model_dump(),
        golden_query_ids=body.golden_query_ids or None,
        sample_text=body.sample_text,
    )


@lab_v2_router.get("/cases", summary="从真实库指标与纠偏现场拉取实战诊断病例")
def list_lab_cases(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    limit: int = Query(default=12, ge=1, le=50),
) -> dict[str, Any]:
    svc: WhiteboxLabService = request.app.state.whitebox_lab
    return svc.list_real_cases(limit=limit)


@lab_v2_router.post("/cases/{case_id}/diagnose", summary="提交调参方案复测真实病例并输出复盘")
async def diagnose_lab_case(
    case_id: str,
    body: CaseDiagnoseRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: WhiteboxLabService = request.app.state.whitebox_lab
    try:
        return await svc.diagnose_case(
            case_id,
            vec_weight=body.vec_weight,
            bm25_weight=body.bm25_weight,
            reranker_mode=body.reranker_mode,
            use_entity_graph=body.use_entity_graph,
            top_k=body.top_k,
        )
    except ValueError as exc:
        msg = str(exc)
        code = status.HTTP_404_NOT_FOUND if "未找到" in msg else status.HTTP_400_BAD_REQUEST
        raise HTTPException(status_code=code, detail=msg) from exc


@lab_v2_router.get("/agent-replay", summary="Agent 决策与分层注入回放仪")
async def get_agent_replay(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    query: str | None = Query(default=None, max_length=2000),
    mode: Literal["GROUP", "PRIVATE"] = Query(default="GROUP"),
    group_id: str = Query(default="", max_length=64),
    top_k: int = Query(default=5, ge=1, le=20),
) -> dict[str, Any]:
    svc: WhiteboxLabService = request.app.state.whitebox_lab
    return await svc.get_agent_decision_replay(
        query=query, mode=mode, group_id=group_id, top_k=top_k
    )


@lab_v2_router.post("/dl-intuition", summary="深度学习直觉图解（真实切片余弦聚簇与上下文衰减）")
async def analyze_dl_intuition(
    body: DlIntuitionRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: WhiteboxLabService = request.app.state.whitebox_lab
    try:
        return await svc.analyze_dl_intuition(
            query=body.query, search_scope=body.search_scope, top_k=body.top_k
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
