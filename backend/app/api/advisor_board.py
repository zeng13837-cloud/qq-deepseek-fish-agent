"""Phase 7 REST API：双模技术顾问（Co-pilot/架构师）、灵感看板组合创作、回流与时期切换。"""

from __future__ import annotations

import json
import re
import threading
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.db.init_db import DEFAULT_PROFILE_ID
from app.db.vectors import VisibilityScope
from app.gateway.auth import require_admin
from app.gateway.finops_breaker import BudgetTrippedError, ProviderUnavailableError
from app.pipeline.contracts import ApprovalRequiredError
from app.pipeline.text_utils import now_cst_iso
from app.services.inspiration_board import ComposeGoal, InspirationBoardService
from app.services.tech_advisor import TechAdvisorService

advisor_board_router = APIRouter(prefix="/api/v1")

_PHASE_CODE_RE = re.compile(r"^[A-Z0-9_]{2,32}$")
_PHASE_TRANSITION_LOCK = threading.RLock()
_BUILTIN_PHASES: tuple[dict[str, Any], ...] = (
    {
        "code": "INCUBATION",
        "label": "孵化探索期",
        "description": "项目早中期头脑风暴、方案原型与高变动假设沉淀",
        "is_builtin": True,
    },
    {
        "code": "EXECUTION",
        "label": "稳态执行期",
        "description": "口径已锁定，聚焦研发落地、SOP 执行与对外协作",
        "is_builtin": True,
    },
    {
        "code": "REVIEW",
        "label": "复盘归档期",
        "description": "阶段收口总结、经验沉淀与跨专题规律抽象",
        "is_builtin": True,
    },
)


class CopilotAskRequest(BaseModel):
    """伴随副驾驶 Co-pilot 按需请教请求体（explicit_trigger 必须显式为 True）。"""

    explicit_trigger: bool = False
    doc_key: str = Field(default="draft_new", max_length=128)
    question: str = Field(default="", max_length=2000)
    title: str = Field(default="", max_length=200)
    public_content_md: str = Field(default="", max_length=24000)
    private_note_md: str = Field(default="", max_length=12000)
    visibility_scope: VisibilityScope = "PUBLIC_GROUP"
    doc_kind: str = Field(default="INSIGHT_CARD", max_length=64)
    topic_name: str = Field(default="", max_length=120)
    tags: list[str] = Field(default_factory=list)
    maturity_status: str = Field(default="DRAFT", max_length=32)
    chunk_strategy_id: str = Field(default="short_note_v1", max_length=64)
    chunk_config: dict[str, Any] | None = None


class ArchitectAskRequest(BaseModel):
    """系统架构师模式提问请求体。"""

    question: str = Field(..., min_length=1, max_length=4000)
    session_id: str = Field(default="main", min_length=1, max_length=64)
    include_metrics: bool = True


class BoardComposeRequest(BaseModel):
    """多卡勾选组合创作请求体（2~10 张）。"""

    doc_ids: list[str] = Field(..., min_length=2, max_length=10)
    compose_goal: ComposeGoal = "draft"
    instruction: str = Field(default="", max_length=2000)
    include_private_notes: bool = True


class BoardBackflowRequest(BaseModel):
    """Web 创作成果一键回流待审箱请求体。"""

    title: str = Field(default="", max_length=200)
    content_md: str = Field(..., min_length=1, max_length=32000)
    visibility_scope: VisibilityScope = "PRIVATE_OWNER"
    source_doc_ids: list[str] = Field(default_factory=list)
    topic_name: str = Field(default="", max_length=120)
    confirm_mix_override: bool = False


class PhaseTransitionRequest(BaseModel):
    """时期切换与只读继承配置请求体。"""

    profile_id: str = Field(default=DEFAULT_PROFILE_ID, max_length=64)
    active_phase: str = Field(..., min_length=2, max_length=32)
    inherited_phases: list[str] = Field(default_factory=list)
    create_if_missing: bool = True
    label: str = Field(default="", max_length=64)
    description: str = Field(default="", max_length=240)
    scene_template: str | None = Field(default=None, min_length=1, max_length=64)


# ================= 1. 模式 A：Web 伴随副驾驶 Co-pilot =================


@advisor_board_router.get("/advisor/copilot/history", summary="读取 Co-pilot 会话历史（0-Token）")
def get_copilot_history(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    doc_key: str = Query(default="draft_new", max_length=128),
) -> dict[str, Any]:
    svc: TechAdvisorService = request.app.state.tech_advisor
    return svc.get_copilot_history(doc_key=doc_key)


@advisor_board_router.post("/advisor/copilot/ask", summary="显式按需请教大肥鱼伴随副驾驶")
async def ask_copilot(
    body: CopilotAskRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: TechAdvisorService = request.app.state.tech_advisor
    try:
        return await svc.ask_copilot(**body.model_dump())
    except ApprovalRequiredError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@advisor_board_router.delete("/advisor/copilot/history/{doc_key}", summary="清空指定条目 Co-pilot 历史")
def clear_copilot_history(
    doc_key: str,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: TechAdvisorService = request.app.state.tech_advisor
    return svc.clear_copilot_history(doc_key=doc_key)


# ================= 2. 模式 B：系统自知与脱敏指标架构师 =================


@advisor_board_router.get("/advisor/architect/metrics", summary="实时脱敏运行指标快照探针（0-Token）")
def get_architect_metrics(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: TechAdvisorService = request.app.state.tech_advisor
    metrics = svc.collect_sanitized_metrics()
    return {"metrics": metrics, "checked_at": metrics["collected_at"]}


@advisor_board_router.get("/advisor/architect/history", summary="读取架构师独立会话历史（0-Token）")
def get_architect_history(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    session_id: str = Query(default="main", max_length=64),
) -> dict[str, Any]:
    svc: TechAdvisorService = request.app.state.tech_advisor
    return svc.get_architect_history(session_id=session_id)


@advisor_board_router.post("/advisor/architect/ask", summary="系统自知架构师深度咨询")
async def ask_architect(
    body: ArchitectAskRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: TechAdvisorService = request.app.state.tech_advisor
    return await svc.ask_architect(
        question=body.question,
        session_type="WEB_ARCHITECT",
        target_id=body.session_id,
        include_metrics=body.include_metrics,
    )


@advisor_board_router.delete("/advisor/architect/history", summary="清空架构师会话历史")
def clear_architect_history(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    session_id: str = Query(default="main", max_length=64),
) -> dict[str, Any]:
    svc: TechAdvisorService = request.app.state.tech_advisor
    return svc.clear_architect_history(session_id=session_id)


# ================= 3. 灵感专题聚合看板 & 多卡组合创作 + 回流 =================


@advisor_board_router.get("/board/cards", summary="灵感专题看板多维查询（默认 0-Token，semantic_q 按需触发）")
async def list_board_cards(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    visibility_scope: Annotated[VisibilityScope | None, Query()] = None,
    topic_name: str | None = Query(default=None),
    doc_kind: str | None = Query(default=None),
    maturity_status: str | None = Query(default=None),
    phase: str | None = Query(default=None),
    phase_mode: Literal["ALL", "CURRENT_AND_INHERITED", "EXACT"] = Query(default="ALL"),
    tag: str | None = Query(default=None),
    date_from: str | None = Query(default=None),
    date_to: str | None = Query(default=None),
    status_filter: str = Query(default="PUBLISHED", alias="status"),
    q: str | None = Query(default=None),
    semantic_q: str | None = Query(default=None),
    include_private_notes: bool = Query(default=False),
    limit: Annotated[int, Query(ge=1, le=100)] = 40,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    svc: InspirationBoardService = request.app.state.inspiration_board
    try:
        return await svc.list_cards(
            visibility_scope=visibility_scope,
            topic_name=topic_name,
            doc_kind=doc_kind,
            maturity_status=maturity_status,
            phase=phase,
            phase_mode=phase_mode,
            tag=tag,
            date_from=date_from,
            date_to=date_to,
            status=status_filter,
            q=q,
            semantic_q=semantic_q,
            include_private_notes=include_private_notes,
            limit=limit,
            offset=offset,
        )
    except BudgetTrippedError as exc:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(exc)) from exc
    except ProviderUnavailableError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc


@advisor_board_router.post("/board/compose", summary="多卡勾选组合创作（含混选私密强锁定预警）")
async def compose_board_cards(
    body: BoardComposeRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: InspirationBoardService = request.app.state.inspiration_board
    try:
        return await svc.compose_cards(
            doc_ids=body.doc_ids,
            compose_goal=body.compose_goal,
            instruction=body.instruction,
            include_private_notes=body.include_private_notes,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except BudgetTrippedError as exc:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(exc)) from exc
    except ProviderUnavailableError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc


@advisor_board_router.post("/board/backflow", summary="0-Token 将多卡组合创作结果一键回流待审箱")
def backflow_board_draft(
    body: BoardBackflowRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: InspirationBoardService = request.app.state.inspiration_board
    try:
        return svc.backflow_to_inbox(
            title=body.title,
            content_md=body.content_md,
            visibility_scope=body.visibility_scope,
            source_doc_ids=body.source_doc_ids,
            topic_name=body.topic_name,
            confirm_mix_override=body.confirm_mix_override,
        )
    except (ApprovalRequiredError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


# ================= 4. 时期演进与只读继承配置 =================


def _load_phases_snapshot(core_db: Any, profile_id: str) -> dict[str, Any]:
    with core_db.session() as session:
        prof = session.execute(
            text(
                "SELECT id, active_phase, inherited_phases_json, dynamic_schema_json, scene_template "
                "FROM group_profiles WHERE id = :pid LIMIT 1"
            ),
            {"pid": profile_id},
        ).mappings().first()
        if prof is None:
            raise LookupError(f"未找到群配置记录: {profile_id}")

        doc_counts = session.execute(
            text(
                "SELECT phase, COUNT(*) AS cnt FROM kb_documents "
                "WHERE status != 'RECYCLE_BIN' GROUP BY phase"
            )
        ).mappings().all()
        raw_counts = session.execute(
            text("SELECT phase, COUNT(*) AS cnt FROM raw_messages GROUP BY phase")
        ).mappings().all()

    doc_map = {str(r["phase"]): int(r["cnt"]) for r in doc_counts}
    raw_map = {str(r["phase"]): int(r["cnt"]) for r in raw_counts}
    active = str(prof["active_phase"] or "INCUBATION").strip() or "INCUBATION"
    try:
        inh_raw = json.loads(str(prof["inherited_phases_json"] or "[]"))
    except ValueError:
        inh_raw = []
    inherited = [
        str(x).strip().upper()
        for x in (inh_raw if isinstance(inh_raw, list) else [])
        if str(x).strip() and str(x).strip().upper() != active
    ]
    try:
        dyn = json.loads(str(prof["dynamic_schema_json"] or "{}"))
    except ValueError:
        dyn = {}
    reg_items = dyn.get("_phase_registry") if isinstance(dyn, dict) else []

    by_code: dict[str, dict[str, Any]] = {p["code"]: dict(p) for p in _BUILTIN_PHASES}
    if isinstance(reg_items, list):
        for item in reg_items:
            if not isinstance(item, dict):
                continue
            code = str(item.get("code") or "").strip().upper()
            if code and code not in by_code:
                by_code[code] = {
                    "code": code,
                    "label": str(item.get("label") or code),
                    "description": str(item.get("description") or "自定义项目时期"),
                    "is_builtin": False,
                }
    for extra_code in [active, *inherited, *doc_map.keys(), *raw_map.keys()]:
        c = str(extra_code or "").strip().upper()
        if c and c not in by_code:
            by_code[c] = {
                "code": c,
                "label": c,
                "description": "已有数据沉淀时期",
                "is_builtin": False,
            }

    phases_out = [
        {
            **meta,
            "doc_count": doc_map.get(code, 0),
            "raw_count": raw_map.get(code, 0),
            "is_active": code == active,
            "is_inherited": code in inherited,
        }
        for code, meta in by_code.items()
    ]
    return {
        "profile_id": str(prof["id"]),
        "active_phase": active,
        "inherited_phases": inherited,
        "scene_template": str(prof["scene_template"]),
        "phases": phases_out,
    }


@advisor_board_router.get("/system/phases", summary="列出所有时期、继承状态及各时期数据计数（0-Token）")
def list_system_phases(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    profile_id: str = Query(default=DEFAULT_PROFILE_ID, max_length=64),
) -> dict[str, Any]:
    try:
        return _load_phases_snapshot(request.app.state.core_db, profile_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@advisor_board_router.post("/system/phases/transition", summary="切换或创建新时期并配置只读继承列表（0-Token）")
def transition_system_phase(
    body: PhaseTransitionRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    core_db = request.app.state.core_db
    target_phase = body.active_phase.strip().upper()
    if not _PHASE_CODE_RE.match(target_phase):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="时期标识仅允许 2~32 位大写字母、数字或下划线（如 EXECUTION_S2）",
        )

    cleaned_inherited: list[str] = []
    for item in body.inherited_phases:
        code = str(item).strip().upper()
        if not code or code == target_phase:
            continue
        if not _PHASE_CODE_RE.match(code):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"非法继承时期标识: {item}",
            )
        if code not in cleaned_inherited:
            cleaned_inherited.append(code)

    now_iso = now_cst_iso()
    with core_db.profile_lock, core_db.session() as session:
        existing = session.execute(
            text(
                "SELECT id, active_phase, scene_template, dynamic_schema_json "
                "FROM group_profiles WHERE id = :pid"
            ),
            {"pid": body.profile_id},
        ).mappings().first()
        if existing is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"未找到群配置记录: {body.profile_id}",
            )

        try:
            dyn = json.loads(str(existing["dynamic_schema_json"] or "{}"))
        except ValueError:
            dyn = {}
        if not isinstance(dyn, dict):
            dyn = {}

        builtin_codes = {p["code"] for p in _BUILTIN_PHASES}
        custom_list = dyn.get("_phase_registry")
        if not isinstance(custom_list, list):
            custom_list = []
        existing_codes = set(builtin_codes) | {
            str(x.get("code") or "").strip().upper()
            for x in custom_list
            if isinstance(x, dict)
        }

        if target_phase not in existing_codes:
            if not body.create_if_missing:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"未知时期 {target_phase}（请开启 create_if_missing 以新建时期）",
                )
            custom_list.append(
                {
                    "code": target_phase,
                    "label": body.label.strip() or target_phase,
                    "description": body.description.strip() or "自定义演进时期",
                    "created_at": now_iso,
                }
            )
        dyn["_phase_registry"] = custom_list

        next_tpl = (
            body.scene_template.strip()
            if body.scene_template and body.scene_template.strip()
            else str(existing["scene_template"])
        )
        session.execute(
            text(
                """
                UPDATE group_profiles
                SET active_phase = :phase,
                    inherited_phases_json = :inh_json,
                    scene_template = :tpl,
                    dynamic_schema_json = :dyn_json,
                    updated_at = :now_iso
                WHERE id = :pid
                """
            ),
            {
                "phase": target_phase,
                "inh_json": json.dumps(cleaned_inherited, ensure_ascii=False),
                "tpl": next_tpl,
                "dyn_json": json.dumps(dyn, ensure_ascii=False),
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

    ctx = dict(updated)
    raw_dyn = ctx.pop("dynamic_schema_json", None)
    raw_inh = ctx.pop("inherited_phases_json", "[]")
    ctx["dynamic_schema"] = json.loads(raw_dyn) if raw_dyn else {}
    ctx["inherited_phases"] = json.loads(raw_inh) if raw_inh else []
    snapshot = _load_phases_snapshot(core_db, body.profile_id)
    return {"runtime_context": ctx, "phases_state": snapshot, "updated_at": now_iso}
