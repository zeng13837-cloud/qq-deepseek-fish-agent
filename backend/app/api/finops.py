"""FinOps 账单、可编模型单价表与三道保险丝控制台 REST API。"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from app.gateway.auth import require_admin
from app.gateway.budget_repo import top_up_daily_budget, update_daily_budget_defaults
from app.gateway.finops_breaker import FinOpsGateway

finops_router = APIRouter(prefix="/api/v1/finops")


class TopUpRequest(BaseModel):
    """Web 后台渠道 3 一键追加今日临时预算请求。"""

    extra_amount_cny: float = Field(default=0.0, ge=0.0, le=1000.0)
    extra_tokens: int = Field(default=0, ge=0, le=50_000_000)


class BudgetDefaultsRequest(BaseModel):
    """修改默认日预算上限与单次调用上限请求。"""

    default_amount_limit_cny: float = Field(..., gt=0.0, le=10000.0)
    default_token_limit: int = Field(..., gt=0, le=100_000_000)
    per_call_token_cap: int = Field(..., gt=0, le=2_000_000)


class ProviderCreateRequest(BaseModel):
    """新增本地 Ollama 或自定义 OpenAI 兼容模型线路请求。"""

    provider_code: str = Field(..., min_length=2, max_length=48)
    display_name: str = Field(..., min_length=1, max_length=80)
    tier: str = Field(default="ECONOMY_FREE")
    base_url: str = Field(default="http://host.docker.internal:11434/v1")
    model_name: str = Field(..., min_length=1, max_length=120)
    api_key_env_var: str = Field(default="OLLAMA_API_KEY", min_length=3, max_length=64)
    input_price_per_1m_cny: float = Field(default=0.0, ge=0.0)
    output_price_per_1m_cny: float = Field(default=0.0, ge=0.0)
    free_quota_note: str = Field(default="", max_length=300)
    is_enabled: bool = True
    priority: int = Field(default=50, ge=1, le=999)


class ProviderUpdateRequest(BaseModel):
    """编辑模型配置、单价、启用状态与优先级请求。"""

    display_name: str | None = Field(default=None, min_length=1, max_length=80)
    base_url: str | None = None
    model_name: str | None = Field(default=None, min_length=1, max_length=120)
    api_key_env_var: str | None = Field(default=None, min_length=3, max_length=64)
    input_price_per_1m_cny: float | None = Field(default=None, ge=0.0)
    output_price_per_1m_cny: float | None = Field(default=None, ge=0.0)
    free_quota_note: str | None = Field(default=None, max_length=300)
    is_enabled: bool | None = None
    priority: int | None = Field(default=None, ge=1, le=999)


@finops_router.get("/summary", summary="查看今日熔断水位与六大模块账单汇总")
def finops_summary(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    days: int = Query(default=30, ge=1, le=365),
) -> dict[str, Any]:
    gateway: FinOpsGateway = request.app.state.finops
    return gateway.get_summary(days=days)


@finops_router.post("/budget/top-up", summary="Web 后台渠道 3 一键追加今日临时额度并解除熔断")
def top_up_budget(
    body: TopUpRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    if body.extra_amount_cny <= 0 and body.extra_tokens <= 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="追加金额或追加 Token 至少须有一项大于 0",
        )
    gateway: FinOpsGateway = request.app.state.finops
    return top_up_daily_budget(
        gateway.core_db,
        gateway.settings,
        extra_cny=body.extra_amount_cny,
        extra_tokens=body.extra_tokens,
        clock=gateway._clock,
    )


@finops_router.put("/budget/defaults", summary="更新常规日金额/Token 上限与单次调用上限")
def update_budget_defaults(
    body: BudgetDefaultsRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    gateway: FinOpsGateway = request.app.state.finops
    return update_daily_budget_defaults(
        gateway.core_db,
        gateway.settings,
        default_amount_limit_cny=body.default_amount_limit_cny,
        default_token_limit=body.default_token_limit,
        per_call_token_cap=body.per_call_token_cap,
        clock=gateway._clock,
    )


@finops_router.get("/providers", summary="获取四级模型 Provider 列表与脱敏 Key 状态")
def list_providers(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    gateway: FinOpsGateway = request.app.state.finops
    return {"providers": gateway.list_providers_masked()}


@finops_router.post(
    "/providers",
    status_code=status.HTTP_201_CREATED,
    summary="新增本地 Ollama 或自定义 OpenAI 兼容模型线路",
)
def create_provider(
    body: ProviderCreateRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    gateway: FinOpsGateway = request.app.state.finops
    try:
        return gateway.create_provider(
            provider_code=body.provider_code,
            display_name=body.display_name,
            tier=body.tier,  # type: ignore[arg-type]
            base_url=body.base_url,
            model_name=body.model_name,
            api_key_env_var=body.api_key_env_var,
            input_price_per_1m_cny=body.input_price_per_1m_cny,
            output_price_per_1m_cny=body.output_price_per_1m_cny,
            free_quota_note=body.free_quota_note,
            is_enabled=body.is_enabled,
            priority=body.priority,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@finops_router.put("/providers/{provider_id}", summary="编辑指定模型 Provider 配置、单价与启用状态")
def update_provider(
    provider_id: str,
    body: ProviderUpdateRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    gateway: FinOpsGateway = request.app.state.finops
    try:
        updated = gateway.update_provider(
            provider_id,
            display_name=body.display_name,
            base_url=body.base_url,
            model_name=body.model_name,
            api_key_env_var=body.api_key_env_var,
            input_price_per_1m_cny=body.input_price_per_1m_cny,
            output_price_per_1m_cny=body.output_price_per_1m_cny,
            free_quota_note=body.free_quota_note,
            is_enabled=body.is_enabled,
            priority=body.priority,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if updated is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"未找到模型 Provider: {provider_id}",
        )
    return updated


@finops_router.delete("/providers/{provider_id}", summary="删除自定义模型 Provider")
def delete_provider(
    provider_id: str,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    gateway: FinOpsGateway = request.app.state.finops
    try:
        deleted = gateway.delete_provider(provider_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"未找到模型 Provider: {provider_id}",
        )
    return {"deleted": True, "provider_id": provider_id}


@finops_router.post("/providers/{provider_id}/test", summary="0-Token 测试指定模型线路连通性")
async def test_provider(
    provider_id: str,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    gateway: FinOpsGateway = request.app.state.finops
    res = await gateway.test_provider(provider_id)
    if res is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"未找到模型 Provider: {provider_id}",
        )
    return res


@finops_router.get("/logs", summary="分页查询 FinOps 调用流水与故障切换明细")
def list_usage_logs(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    module_name: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    gateway: FinOpsGateway = request.app.state.finops
    items = gateway.list_usage_logs(
        limit=limit,
        offset=offset,
        module_name=module_name,
        status_filter=status_filter,
    )
    return {"items": items, "count": len(items)}
