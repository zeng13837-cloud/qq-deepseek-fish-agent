"""Phase 0 基础系统与单管理员鉴权 API 路由。"""

from __future__ import annotations

import json
import re
import threading
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.config import Settings
from app.db.init_db import DEFAULT_PROFILE_ID
from app.gateway.auth import create_access_token, require_admin, verify_admin_credentials
from app.pipeline.text_utils import now_cst_iso
from app.services.account_shield import GLOBAL_OWNER_PROFILE_ID, AccountShieldService
from app.services.preflight import PreflightService

router = APIRouter(prefix="/api/v1")


class LoginRequest(BaseModel):
    """管理员登录请求体。"""

    username: str = Field(..., min_length=1, max_length=128)
    password: str = Field(..., min_length=1, max_length=256)


class TokenResponse(BaseModel):
    """JWT 登录响应体。"""

    access_token: str
    token_type: str = "bearer"
    expires_in_seconds: int


_PHASE_CODE_RE = re.compile(r"^[A-Z0-9_]{2,32}$")
_PROFILE_UPDATE_LOCK = threading.RLock()
_BUILTIN_PHASES: tuple[dict[str, str], ...] = (
    {"code": "INCUBATION", "label": "孵化探索期", "description": "项目早中期头脑风暴、方案原型与高变动假设沉淀"},
    {"code": "EXECUTION", "label": "稳态执行期", "description": "口径已锁定，聚焦研发落地、SOP 执行与对外协作"},
    {"code": "REVIEW", "label": "复盘归档期", "description": "阶段收口总结、经验沉淀与跨专题规律抽象"},
)


class ShieldUpdateRequest(BaseModel):
    """QQ 账号安全护盾与养号观察开关更新请求。"""

    quiet_nursing_mode: bool | None = None
    emergency_global_mute: bool | None = None
    global_send_per_min_limit: int | None = Field(default=None, ge=1, le=120)
    global_send_per_hour_limit: int | None = Field(default=None, ge=1, le=1000)
    clear_disconnect_lock: bool = False


class SceneProfileUpdateRequest(BaseModel):
    """场景预设模板与动态字段 Schema 更新请求。"""

    profile_id: str = Field(default=DEFAULT_PROFILE_ID, max_length=64)
    scene_template: str = Field(..., min_length=1, max_length=64)
    active_phase: str | None = Field(default=None, min_length=1, max_length=64)
    inherited_phases: list[str] | None = None
    dynamic_schema: dict[str, Any] | None = None


def _parse_inherited_phases(raw: Any, *, active_phase: str) -> list[str]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "[]")
        except ValueError:
            raw = []
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        code = str(item).strip().upper()
        if code and code != active_phase and code not in out:
            out.append(code)
    return out


@router.get("/system/health", summary="公开容器存活探针")
def system_health(request: Request) -> dict[str, Any]:
    """仅供容器健康检查使用，绝不暴露配置、密钥或数据库路径等敏感信息。"""
    settings: Settings = request.app.state.settings
    return {
        "status": "ok",
        "app": "dafeiyu",
        "version": settings.app_version,
    }


@router.post("/auth/login", response_model=TokenResponse, summary="单管理员 JWT 登录")
def login(body: LoginRequest, request: Request) -> TokenResponse:
    """校验管理员凭据并签发短期 Bearer JWT。"""
    settings: Settings = request.app.state.settings
    if not verify_admin_credentials(body.username, body.password, settings):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="管理员用户名或密码错误（或尚未配置强密码）",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token, expires_in = create_access_token(body.username, settings)
    return TokenResponse(access_token=token, expires_in_seconds=expires_in)


@router.get("/system/info", summary="管理员鉴权后的系统状态与脱敏配置")
def system_info(
    request: Request,
    admin_user: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    """返回脱敏后的系统配置、三物理库运行状态与 V2/V3 预留模块状态面板摘要。"""
    settings: Settings = request.app.state.settings
    core_db = request.app.state.core_db
    public_vec = request.app.state.public_vec
    private_vec = request.app.state.private_vec

    with core_db.session() as session:
        profile_row = session.execute(
            text(
                "SELECT id, agent_id, qq_group_id, group_name, bot_group_role, "
                "active_phase, inherited_phases_json, scene_template, dynamic_schema_json "
                "FROM group_profiles "
                "WHERE id != :global_pid AND COALESCE(qq_group_id, '') != :global_pid "
                "ORDER BY CASE WHEN id = :default_pid THEN 0 ELSE 1 END, created_at ASC "
                "LIMIT 1"
            ),
            {"global_pid": GLOBAL_OWNER_PROFILE_ID, "default_pid": DEFAULT_PROFILE_ID},
        ).mappings().first()
        reserved_counts = {
            "agent_kb_mount_rows": session.execute(
                text("SELECT COUNT(*) FROM agent_kb_mount")
            ).scalar_one(),
            "moderation_rules_rows": session.execute(
                text("SELECT COUNT(*) FROM moderation_rules")
            ).scalar_one(),
            "entity_relations_rows": session.execute(
                text("SELECT COUNT(*) FROM entity_relations")
            ).scalar_one(),
        }

    runtime_context: dict[str, Any] | None = None
    if profile_row:
        raw_profile = dict(profile_row)
        raw_schema = raw_profile.pop("dynamic_schema_json", None)
        raw_inh = raw_profile.pop("inherited_phases_json", "[]")
        raw_profile["dynamic_schema"] = json.loads(raw_schema) if raw_schema else {}
        raw_profile["inherited_phases"] = _parse_inherited_phases(
            raw_inh, active_phase=str(raw_profile.get("active_phase") or "INCUBATION")
        )
        runtime_context = raw_profile

    masked = settings.masked_summary()
    feishu_sync = getattr(request.app.state, "feishu_sync", None)
    if feishu_sync is not None and isinstance(masked.get("feishu"), dict):
        masked["feishu"]["runtime_enabled"] = feishu_sync.is_runtime_enabled()
    account_shield: AccountShieldService | None = getattr(request.app.state, "account_shield", None)

    return {
        "admin_user": admin_user,
        "version": settings.app_version,
        "runtime_context": runtime_context,
        "databases": {
            "core": {
                **core_db.verify_pragmas(),
                **core_db.inspect_schema_objects(),
            },
            "public_vec": public_vec.health_check(),
            "private_vec": private_vec.health_check(),
        },
        "settings_masked": masked,
        "account_shield": account_shield.get_status() if account_shield is not None else None,
        "v2_v3_reserved_slots": {
            "moderation_guard": {"status": "V2_THREE_STAGE_ACTIVE", **reserved_counts},
            "multi_group_kb_mount": {"status": "V2_ACTIVE", **reserved_counts},
            "entity_relations_graph": {"status": "V2_ACTIVE", **reserved_counts},
        },
    }


@router.post("/system/preflight-check", summary="一键全链路绿灯自检（0-Token 六维诊断）")
async def run_preflight_check(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    preflight: PreflightService = request.app.state.preflight
    return await preflight.run_check()


@router.get("/system/shield", summary="获取 QQ 账号安全护盾、养号开关与全账号总阀状态")
def get_account_shield_status(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    account_shield: AccountShieldService = request.app.state.account_shield
    return account_shield.get_status()


@router.put("/system/shield", summary="更新静默养号观察开关、全账号级总阀或解除停机锁")
def update_account_shield_status(
    body: ShieldUpdateRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    account_shield: AccountShieldService = request.app.state.account_shield
    return account_shield.update_prefs(
        quiet_nursing_mode=body.quiet_nursing_mode,
        emergency_global_mute=body.emergency_global_mute,
        global_send_per_min_limit=body.global_send_per_min_limit,
        global_send_per_hour_limit=body.global_send_per_hour_limit,
        clear_disconnect_lock=body.clear_disconnect_lock,
    )


@router.put("/system/scene-profile", summary="更新群配置场景预设模板与动态字段 Schema")
def update_scene_profile(
    body: SceneProfileUpdateRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    core_db = request.app.state.core_db
    now_iso = now_cst_iso()
    with core_db.profile_lock, core_db.session() as session:
        existing = session.execute(
            text(
                "SELECT id, active_phase, inherited_phases_json, dynamic_schema_json "
                "FROM group_profiles WHERE id = :pid"
            ),
            {"pid": body.profile_id},
        ).mappings().first()
        if existing is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"未找到群配置记录: {body.profile_id}",
            )
        next_phase = (
            body.active_phase.strip().upper()
            if body.active_phase and body.active_phase.strip()
            else str(existing["active_phase"])
        )
        if not _PHASE_CODE_RE.match(next_phase):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="时期标识仅允许 2~32 位大写字母、数字或下划线",
            )
        next_inherited = (
            _parse_inherited_phases(body.inherited_phases, active_phase=next_phase)
            if body.inherited_phases is not None
            else _parse_inherited_phases(existing["inherited_phases_json"], active_phase=next_phase)
        )
        if body.dynamic_schema is not None:
            try:
                old_schema = json.loads(str(existing["dynamic_schema_json"] or "{}"))
            except ValueError:
                old_schema = {}
            client_schema = {
                k: v for k, v in body.dynamic_schema.items() if not str(k).startswith("_")
            }
            merged_schema = {
                **{k: v for k, v in old_schema.items() if str(k).startswith("_")},
                **client_schema,
            }
            schema_json = json.dumps(merged_schema, ensure_ascii=False)
        else:
            schema_json = str(existing["dynamic_schema_json"] or "{}")
        session.execute(
            text(
                """
                UPDATE group_profiles
                SET scene_template = :tpl,
                    active_phase = :phase,
                    inherited_phases_json = :inh_json,
                    dynamic_schema_json = :schema_json,
                    updated_at = :now_iso
                WHERE id = :pid
                """
            ),
            {
                "tpl": body.scene_template.strip(),
                "phase": next_phase,
                "inh_json": json.dumps(next_inherited, ensure_ascii=False),
                "schema_json": schema_json,
                "now_iso": now_iso,
                "pid": body.profile_id,
            },
        )
        updated = session.execute(
            text(
                "SELECT id, agent_id, qq_group_id, group_name, bot_group_role, "
                "active_phase, inherited_phases_json, scene_template, dynamic_schema_json "
                "FROM group_profiles WHERE id = :pid"
            ),
            {"pid": body.profile_id},
        ).mappings().one()
    res = dict(updated)
    raw_schema = res.pop("dynamic_schema_json", None)
    raw_inh = res.pop("inherited_phases_json", "[]")
    res["dynamic_schema"] = json.loads(raw_schema) if raw_schema else {}
    res["inherited_phases"] = _parse_inherited_phases(
        raw_inh, active_phase=str(res.get("active_phase") or "INCUBATION")
    )
    return {"runtime_context": res, "updated_at": now_iso}
