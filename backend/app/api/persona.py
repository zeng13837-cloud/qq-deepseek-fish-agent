"""Phase 16 主人私聊精细性格、定时主动私聊日程与双路线 ASR 配置 API。"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from app.adapters.asr.backends import PluggableAsrRouter
from app.gateway.auth import require_admin
from app.services.owner_scheduler import OwnerSchedulerService, ScheduleMode, TriggerKind
from app.services.private_persona import PrivatePersonaService

persona_router = APIRouter(prefix="/api/v1/persona")


class PrivatePersonaUpdateRequest(BaseModel):
    enabled: bool | None = None
    style_intensity: Literal["ADVISOR_ONLY", "BALANCED", "GENTLE_COMPANION"] | None = None
    owner_nickname: str | None = Field(default=None, max_length=32)
    schedule_habits: str | None = Field(default=None, max_length=300)
    emotional_taboos: str | None = Field(default=None, max_length=300)
    companion_tone_notes: str | None = Field(default=None, max_length=300)
    reason: str = Field(default="", max_length=120)


class OwnerScheduleCreateRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=60)
    trigger_kind: TriggerKind = "TASK_REMINDER"
    schedule_mode: ScheduleMode = "ONCE"
    run_at_cst: str | None = None
    cron_expr: str | None = None
    topic_prompt: str = Field(default="", max_length=300)
    is_enabled: bool = True


class OwnerSchedulePatchRequest(BaseModel):
    is_enabled: bool | None = None
    title: str | None = Field(default=None, max_length=60)
    topic_prompt: str | None = Field(default=None, max_length=300)
    run_at_cst: str | None = None
    cron_expr: str | None = None


class OwnerScheduleTriggerRequest(BaseModel):
    simulated_delay_minutes: int = Field(default=0, ge=0, le=10080)


class AsrConfigUpdateRequest(BaseModel):
    preferred_route: Literal["AUTO", "CLOUD", "LOCAL"] | None = None
    private_prefer_local: bool | None = None
    private_strict_local: bool | None = None
    cloud_model: str | None = Field(default=None, max_length=120)
    cloud_price_per_minute_cny: float | None = Field(default=None, ge=0.0, le=5.0)
    ffmpeg_preprocess_enabled: bool | None = None


class AsrTestRequest(BaseModel):
    route: Literal["ALL", "CLOUD", "LOCAL"] = "ALL"


@persona_router.get("/private", summary="获取主人私聊专属精细性格与 <=250T 配额状态")
def get_private_persona(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: PrivatePersonaService = request.app.state.private_persona
    return svc.get_persona()


@persona_router.put("/private", summary="更新主人私聊专属精细性格（硬拦截超 250 Tokens）")
def update_private_persona(
    body: PrivatePersonaUpdateRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: PrivatePersonaService = request.app.state.private_persona
    try:
        return svc.update_persona(
            enabled=body.enabled,
            style_intensity=body.style_intensity,
            owner_nickname=body.owner_nickname,
            schedule_habits=body.schedule_habits,
            emotional_taboos=body.emotional_taboos,
            companion_tone_notes=body.companion_tone_notes,
            reason=body.reason,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc


@persona_router.post("/private/rollback/{target_version}", summary="回滚私聊精细性格至历史快照")
def rollback_private_persona(
    target_version: int,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: PrivatePersonaService = request.app.state.private_persona
    try:
        return svc.rollback_version(target_version)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc


@persona_router.get("/schedules", summary="列出定时事务提醒、预约主动私聊与护盾期 Web 温和提示")
def list_owner_schedules(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: OwnerSchedulerService = request.app.state.owner_scheduler
    return svc.list_schedules()


@persona_router.post("/schedules", summary="新增主人定时事务提醒或预约定时主动私聊")
def create_owner_schedule(
    body: OwnerScheduleCreateRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: OwnerSchedulerService = request.app.state.owner_scheduler
    try:
        return svc.create_schedule(
            title=body.title,
            trigger_kind=body.trigger_kind,
            schedule_mode=body.schedule_mode,
            run_at_cst=body.run_at_cst,
            cron_expr=body.cron_expr,
            topic_prompt=body.topic_prompt,
            is_enabled=body.is_enabled,
            created_source="WEB",
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc


@persona_router.patch("/schedules/{schedule_id}", summary="启停或修改主人定时私聊日程")
def update_owner_schedule(
    schedule_id: str,
    body: OwnerSchedulePatchRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: OwnerSchedulerService = request.app.state.owner_scheduler
    try:
        return svc.update_schedule(
            schedule_id,
            is_enabled=body.is_enabled,
            title=body.title,
            topic_prompt=body.topic_prompt,
            run_at_cst=body.run_at_cst,
            cron_expr=body.cron_expr,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc


@persona_router.delete("/schedules/{schedule_id}", summary="删除主人定时私聊日程")
def delete_owner_schedule(
    schedule_id: str,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: OwnerSchedulerService = request.app.state.owner_scheduler
    try:
        return svc.delete_schedule(schedule_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@persona_router.post("/schedules/{schedule_id}/trigger", summary="立即触发或模拟关机延迟评估主人日程")
async def trigger_owner_schedule(
    schedule_id: str,
    body: OwnerScheduleTriggerRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: OwnerSchedulerService = request.app.state.owner_scheduler
    try:
        return await svc.trigger_schedule_now(
            schedule_id,
            simulated_delay_minutes=body.simulated_delay_minutes,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@persona_router.post("/schedules/reconcile", summary="执行一次关机错过补扫与到期主动私聊巡检")
async def reconcile_owner_schedules(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: OwnerSchedulerService = request.app.state.owner_scheduler
    return await svc.evaluate_due_schedules()


@persona_router.post("/schedules/notices/ack", summary="已读关闭护盾期 Web 温和提示")
def ack_owner_schedule_notices(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    notice_id: str | None = None,
) -> dict[str, Any]:
    svc: OwnerSchedulerService = request.app.state.owner_scheduler
    count = svc.ack_web_notices(notice_id=notice_id)
    return {"acknowledged": count}


@persona_router.get("/asr", summary="查看双路线语音 ASR 配置、密级分流开关与 ffmpeg 就绪度")
def get_asr_status(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    router: PluggableAsrRouter = request.app.state.asr_router
    return router.get_status()


@persona_router.put("/asr", summary="更新双路线语音 ASR 路由与密级优先策略")
def update_asr_config(
    body: AsrConfigUpdateRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    router: PluggableAsrRouter = request.app.state.asr_router
    try:
        router.update_prefs(
            preferred_route=body.preferred_route,
            private_prefer_local=body.private_prefer_local,
            private_strict_local=body.private_strict_local,
            cloud_model=body.cloud_model,
            cloud_price_per_minute_cny=body.cloud_price_per_minute_cny,
            ffmpeg_preprocess_enabled=body.ffmpeg_preprocess_enabled,
        )
        return router.get_status()
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc


@persona_router.post("/asr/test", summary="只读测试云端与宿主机本地 ASR 连通性（本地绕代理）")
async def test_asr_connectivity(
    body: AsrTestRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    router: PluggableAsrRouter = request.app.state.asr_router
    return await router.test_connectivity(body.route)
