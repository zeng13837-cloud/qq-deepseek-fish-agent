"""Phase 16 主人定时事务提醒与预约定时主动私聊开话题服务（零 DDL + 仅限 MASTER_QQ_ID 私聊）。

【严格边界】
1. 数据全部存于 GLOBAL_OWNER._owner_schedules，运行审计复用 async_jobs(job_type='SCHEDULED_BRIEF')，严守 26 表零 DDL。
2. 所有投递 100% 物理锁定 MASTER_QQ_ID 私聊通道，严禁向任何 QQ 群发送主动提醒或闲聊。
3. 关机错过策略：事务提醒 <= 24 小时补发（带 [开机补提醒]）；预约主动闲聊 > 2 小时自动跳过。
4. 护盾联动：静默养号 / 全账号静默 / 停机锁 / OneBot 离线时暂停 QQ 推送，转为 Web 驾驶舱温和提示。
5. 本模块严禁直接 import httpx/openai 等外部客户端；PROACTIVE_CHAT 生成优先走注入的 finops_gateway，熔断时自动降级 0-Token 性格化暖心模板。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any, Literal, Protocol, runtime_checkable

from apscheduler.triggers.cron import CronTrigger
from sqlalchemy import text

from app.adapters.onebot_v11 import OneBotAPIError, OneBotV11Adapter
from app.config import Settings
from app.db.core import CoreDatabaseManager
from app.services.account_shield import AccountShieldService, read_global_pref, write_global_pref
from app.services.private_persona import (
    PrivatePersonaService,
    compile_private_persona_prompt,
    default_private_persona_prefs,
)

logger = logging.getLogger(__name__)
_CST = timezone(timedelta(hours=8))

OWNER_SCHEDULES_PREF_KEY = "_owner_schedules"
TASK_REMINDER_GRACE_MINUTES = 24 * 60
PROACTIVE_CHAT_GRACE_MINUTES = 2 * 60
_MAX_PENDING_WEB_NOTICES = 20

TriggerKind = Literal["TASK_REMINDER", "PROACTIVE_CHAT"]
ScheduleMode = Literal["ONCE", "CRON"]

_WEEKDAY_MAP: dict[str, int] = {
    "一": 0,
    "二": 1,
    "三": 2,
    "四": 3,
    "五": 4,
    "六": 5,
    "日": 6,
    "天": 6,
}
_CRON_DOW_MAP: dict[int, str] = {0: "mon", 1: "tue", 2: "wed", 3: "thu", 4: "fri", 5: "sat", 6: "sun"}
_TIME_RE = re.compile(
    r"(?P<period>凌晨|早上|上午|中午|下午|傍晚|晚上|今晚|明晚|今早|明早|夜里)?\s*"
    r"(?:(?P<hour>\d{1,2})\s*(?:[:：点时]\s*(?P<minute>\d{1,2}|半|整)?\s*分?))"
)
_WEEK_RECURRING_RE = re.compile(r"每周\s*([一二三四五六日天])")
_WEEK_ONCE_RE = re.compile(r"(?:这|本)?周\s*([一二三四五六日天])")
_EVERY_DAY_RE = re.compile(r"每天|每日")


def default_owner_schedules_prefs() -> dict[str, Any]:
    return {
        "items": [],
        "pending_web_notices": [],
        "last_reconciled_at": None,
        "updated_at": None,
    }


def _now_cst(clock: Callable[[], datetime] | None = None) -> datetime:
    if clock is None:
        return datetime.now(_CST)
    dt = clock()
    if dt.tzinfo is None:
        return dt.replace(tzinfo=_CST)
    return dt.astimezone(_CST)


def _to_cst_iso(dt: datetime) -> str:
    return dt.astimezone(_CST).isoformat(timespec="seconds")


def _parse_cst_iso(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).strip())
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=_CST)
    return dt.astimezone(_CST)


def _compute_next_due_cst(item: dict[str, Any], now_dt: datetime) -> str | None:
    if not item.get("is_enabled", True):
        return None
    mode = str(item.get("schedule_mode") or "ONCE").upper()
    if mode == "ONCE":
        if item.get("last_status") in {"SENT_QQ", "WEB_DEFERRED_SHIELD", "MISSED_SKIPPED", "COMPLETED"}:
            return None
        return str(item.get("run_at_cst") or "") or None
    cron_expr = str(item.get("cron_expr") or "").strip()
    if not cron_expr:
        return None
    trigger = CronTrigger.from_crontab(cron_expr, timezone=_CST)
    nxt = trigger.get_next_fire_time(None, now_dt)
    return _to_cst_iso(nxt) if nxt is not None else None


@runtime_checkable
class ProactiveTriggerProtocol(Protocol):
    """插件化主动私聊/提醒触发器扩展契约（供 V2/V3 平滑接入新场景）。"""

    trigger_kind: str

    async def render_message(
        self,
        schedule: dict[str, Any],
        *,
        persona_prefs: dict[str, Any],
        recent_context: str,
        missed_delay_minutes: int,
    ) -> dict[str, Any]:
        """返回 {"skip": bool, "skip_reason": str, "text": str, "degraded_zero_token": bool}。"""


class TaskReminderTrigger:
    """定时事务提醒触发器（纯 0-Token，支持 24h 关机补提醒）。"""

    trigger_kind = "TASK_REMINDER"

    async def render_message(
        self,
        schedule: dict[str, Any],
        *,
        persona_prefs: dict[str, Any],
        recent_context: str,
        missed_delay_minutes: int,
    ) -> dict[str, Any]:
        if missed_delay_minutes > TASK_REMINDER_GRACE_MINUTES:
            return {
                "skip": True,
                "skip_reason": f"事务提醒已超时 {missed_delay_minutes} 分钟（> 24 小时宽限期），自动跳过",
                "text": "",
                "degraded_zero_token": True,
            }
        nickname = str(persona_prefs.get("owner_nickname") or "主人").strip() or "主人"
        title = str(schedule.get("title") or "定时事务提醒").strip()
        topic = str(schedule.get("topic_prompt") or title).strip()
        prefix = (
            f"⏰ [开机补提醒] {nickname}，刚才设备重启/离线错过了预定时间（晚了约 {missed_delay_minutes} 分钟）：\n"
            if missed_delay_minutes >= 2
            else f"⏰ {nickname}，到点提醒：\n"
        )
        msg = f"{prefix}📌 {title}\n📝 {topic}"
        if recent_context:
            msg = f"{msg}\n（顺便附带近期一条公开/私密待办线索供参考：{recent_context[:90]}）"
        return {"skip": False, "skip_reason": "", "text": msg, "degraded_zero_token": True}


class ProactiveChatTrigger:
    """预约定时主动私聊开话题触发器（超 2h 自动跳过，预算熔断自动退回 0-Token 暖心模板）。"""

    trigger_kind = "PROACTIVE_CHAT"

    def __init__(self, finops_gateway: Any | None = None) -> None:
        self.finops_gateway = finops_gateway

    @staticmethod
    def _zero_token_template(
        schedule: dict[str, Any],
        *,
        persona_prefs: dict[str, Any],
        recent_context: str,
        missed_delay_minutes: int,
    ) -> str:
        nickname = str(persona_prefs.get("owner_nickname") or "主人").strip() or "主人"
        intensity = str(persona_prefs.get("style_intensity") or "BALANCED").upper()
        topic = str(schedule.get("topic_prompt") or schedule.get("title") or "今天的新灵感").strip()
        delay_note = "（比约好的时间晚了几分钟，刚开机立刻来找你啦）" if missed_delay_minutes >= 5 else ""

        if intensity == "ADVISOR_ONLY":
            base = f"💬 {nickname}{delay_note}，按约定来跟你对齐一下「{topic}」。方便的话说说你现在的最新进展或卡点，我们顺手理一版结论。"
        elif intensity == "GENTLE_COMPANION":
            base = f"🌙 {nickname}{delay_note}，忙完这阵记得喘口气呀～按咱们的约定来陪你聊聊「{topic}」，今天感觉怎么样？有新想法随时跟我说。"
        else:
            base = f"✨ {nickname}{delay_note}，按约好的时间来找你聊聊「{topic}」。现在方便的话，可以随口跟我说说今天的新思路或节奏安排。"
        if recent_context:
            base = f"{base}\n💡 刚扫到你近期提到过：{recent_context[:80]}"
        return base

    async def render_message(
        self,
        schedule: dict[str, Any],
        *,
        persona_prefs: dict[str, Any],
        recent_context: str,
        missed_delay_minutes: int,
    ) -> dict[str, Any]:
        if missed_delay_minutes > PROACTIVE_CHAT_GRACE_MINUTES:
            return {
                "skip": True,
                "skip_reason": f"预约主动私聊已超时 {missed_delay_minutes} 分钟（> 2 小时宽限期），自动跳过不打扰",
                "text": "",
                "degraded_zero_token": True,
            }

        if self.finops_gateway is None:
            return {
                "skip": False,
                "skip_reason": "",
                "text": self._zero_token_template(
                    schedule,
                    persona_prefs=persona_prefs,
                    recent_context=recent_context,
                    missed_delay_minutes=missed_delay_minutes,
                ),
                "degraded_zero_token": True,
            }

        persona_prompt = compile_private_persona_prompt(persona_prefs)
        topic = str(schedule.get("topic_prompt") or schedule.get("title") or "近况与新灵感").strip()
        user_prompt = (
            f"现在到了与主人预约主动私聊的时间。约聊主题：{topic}。\n"
            f"近期上下文线索：{recent_context or '暂无额外新线索'}\n"
            "请生成一段 80~160 字的自然私聊开场白，严禁编造具体数据出处，符合上述专属风格即可。"
        )
        messages = [
            {
                "role": "system",
                "content": (
                    "你是大肥鱼的主人专属私聊助手，仅对主人一人温和自然地发起预约话题。\n"
                    f"{persona_prompt}"
                ).strip(),
            },
            {"role": "user", "content": user_prompt},
        ]
        try:
            res = await self.finops_gateway.call_chat(
                tier="ECONOMY_FREE",
                module_name="QA_CREATION",
                messages=messages,
                group_id="",
                max_tokens=220,
                temperature=0.7,
            )
            data = res.get("data") or {}
            choices = data.get("choices") or []
            reply = ""
            if choices and isinstance(choices[0], dict):
                reply = str((choices[0].get("message") or {}).get("content") or "").strip()
            if not reply:
                reply = str(data.get("content") or "").strip()
            if reply:
                return {
                    "skip": False,
                    "skip_reason": "",
                    "text": reply,
                    "degraded_zero_token": False,
                }
        except (RuntimeError, ValueError, OSError, TimeoutError, LookupError) as exc:
            logger.info("预约主动私聊触发大模型异常/熔断，自动退回 0-Token 性格模板: %s", exc)

        return {
            "skip": False,
            "skip_reason": "",
            "text": self._zero_token_template(
                schedule,
                persona_prefs=persona_prefs,
                recent_context=recent_context,
                missed_delay_minutes=missed_delay_minutes,
            ),
            "degraded_zero_token": True,
        }


def parse_natural_schedule_instruction(
    raw_text: str,
    *,
    now_dt: datetime,
) -> dict[str, Any]:
    """0-Token 解析主人自然语言或 /提醒 指令为结构化日程规格。"""
    cleaned = raw_text.strip()
    is_chat = any(
        kw in cleaned for kw in ("约聊", "聊会", "聊聊", "陪我聊", "主动来找我", "问我进度", "开话题")
    )
    trigger_kind: TriggerKind = "PROACTIVE_CHAT" if is_chat else "TASK_REMINDER"

    hour = 21 if is_chat else 9
    minute = 0
    time_match = _TIME_RE.search(cleaned)
    if time_match:
        h_raw = int(time_match.group("hour"))
        period = str(time_match.group("period") or "")
        if (period in {"下午", "傍晚", "晚上", "今晚", "明晚", "夜里"} and h_raw < 12) or (
            period == "中午" and h_raw < 11
        ):
            h_raw += 12
        elif period in {"凌晨", "零点"} and h_raw == 12:
            h_raw = 0
        hour = max(0, min(23, h_raw))
        m_raw = time_match.group("minute")
        if m_raw == "半":
            minute = 30
        elif m_raw in (None, "", "整"):
            minute = 0
        else:
            minute = max(0, min(59, int(m_raw)))

    # 判断周期 vs 单次
    week_rec = _WEEK_RECURRING_RE.search(cleaned)
    every_day = _EVERY_DAY_RE.search(cleaned)
    schedule_mode: ScheduleMode = "ONCE"
    cron_expr = ""
    run_at_cst = ""

    if week_rec:
        schedule_mode = "CRON"
        dow_idx = _WEEKDAY_MAP[week_rec.group(1)]
        cron_expr = f"{minute} {hour} * * {_CRON_DOW_MAP[dow_idx]}"
    elif every_day:
        schedule_mode = "CRON"
        cron_expr = f"{minute} {hour} * * *"
    else:
        schedule_mode = "ONCE"
        target_date = now_dt.date()
        if any(k in cleaned for k in ("明天", "明晚", "明早")):
            target_date = target_date + timedelta(days=1)
        elif "后天" in cleaned:
            target_date = target_date + timedelta(days=2)
        else:
            wk_once = _WEEK_ONCE_RE.search(cleaned)
            if wk_once:
                target_dow = _WEEKDAY_MAP[wk_once.group(1)]
                delta_days = (target_dow - now_dt.weekday()) % 7
                if delta_days == 0 and datetime.combine(target_date, datetime.min.time(), tzinfo=_CST).replace(hour=hour, minute=minute) <= now_dt:
                    delta_days = 7
                target_date = target_date + timedelta(days=delta_days)
        candidate = datetime(
            target_date.year,
            target_date.month,
            target_date.day,
            hour,
            minute,
            0,
            tzinfo=_CST,
        )
        if candidate <= now_dt and not any(k in cleaned for k in ("明天", "明晚", "明早", "后天")) and not _WEEK_ONCE_RE.search(cleaned):
            candidate = candidate + timedelta(days=1)
        run_at_cst = _to_cst_iso(candidate)

    # 提取主题短文
    topic = cleaned
    for strip_pat in (
        r"^/(?:提醒|约聊)\s*",
        r"^(?:提醒|约聊)\s*[:：]\s*",
        _TIME_RE.pattern,
        r"每周\s*[一二三四五六日天]",
        r"(?:这|本)?周\s*[一二三四五六日天]",
        r"每天|每日|今晚|今天|明天|明晚|明早|后天",
        r"(?:请|记得)?(?:主动来)?(?:找我|提醒我|叫我|通知我)",
    ):
        topic = re.sub(strip_pat, " ", topic)
    topic = re.sub(r"\s+", " ", topic).strip(" ，,。：:!")
    if not topic:
        topic = "整理灵感与近况聊聊" if trigger_kind == "PROACTIVE_CHAT" else "按时处理既定事项"

    title = topic[:28]
    return {
        "title": title,
        "trigger_kind": trigger_kind,
        "schedule_mode": schedule_mode,
        "run_at_cst": run_at_cst,
        "cron_expr": cron_expr,
        "topic_prompt": topic,
    }


class OwnerSchedulerService:
    """管理主人私聊定时提醒与预约主动私聊开话题，整合关机补发、护盾停发与插件扩展口。"""

    def __init__(
        self,
        *,
        core_db: CoreDatabaseManager,
        settings: Settings,
        private_persona: PrivatePersonaService | None = None,
        account_shield: AccountShieldService | None = None,
        onebot_adapter: OneBotV11Adapter | None = None,
        finops_gateway: Any | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.core_db = core_db
        self.settings = settings
        self.private_persona = private_persona or PrivatePersonaService(core_db=core_db)
        self.account_shield = account_shield
        self.onebot = onebot_adapter
        self.finops = finops_gateway
        self._clock = clock
        self._lock = threading.RLock()
        self._async_lock = asyncio.Lock()
        self._triggers: dict[str, ProactiveTriggerProtocol] = {}
        self.register_trigger(TaskReminderTrigger())
        self.register_trigger(ProactiveChatTrigger(finops_gateway=finops_gateway))

    def register_trigger(self, trigger: ProactiveTriggerProtocol) -> None:
        """注册插件化 ProactiveTriggerProtocol 实例。"""
        self._triggers[str(trigger.trigger_kind).upper()] = trigger

    def registered_trigger_kinds(self) -> list[str]:
        return sorted(self._triggers.keys())

    def _load_prefs(self) -> dict[str, Any]:
        raw = read_global_pref(
            self.core_db,
            OWNER_SCHEDULES_PREF_KEY,
            default_owner_schedules_prefs,
        )
        items = raw.get("items")
        notices = raw.get("pending_web_notices")
        return {
            "items": [dict(x) for x in items if isinstance(x, dict)] if isinstance(items, list) else [],
            "pending_web_notices": (
                [dict(x) for x in notices if isinstance(x, dict)] if isinstance(notices, list) else []
            ),
            "last_reconciled_at": raw.get("last_reconciled_at"),
            "updated_at": raw.get("updated_at"),
        }

    def _save_prefs(self, prefs: dict[str, Any]) -> dict[str, Any]:
        prefs["pending_web_notices"] = list(prefs.get("pending_web_notices") or [])[-_MAX_PENDING_WEB_NOTICES:]
        prefs["updated_at"] = _to_cst_iso(_now_cst(self._clock))
        write_global_pref(self.core_db, OWNER_SCHEDULES_PREF_KEY, prefs)
        return prefs

    def list_schedules(self) -> dict[str, Any]:
        with self._lock:
            prefs = self._load_prefs()
            now_dt = _now_cst(self._clock)
            shield_st = self.account_shield.get_status() if self.account_shield is not None else {}
            onebot_online = bool(getattr(self.onebot, "connected", False))
            items_out: list[dict[str, Any]] = []
            for item in prefs["items"]:
                row = dict(item)
                row["next_due_cst"] = row.get("next_due_cst") or _compute_next_due_cst(row, now_dt)
                items_out.append(row)
            return {
                "items": items_out,
                "pending_web_notices": [
                    n for n in prefs["pending_web_notices"] if not n.get("ack")
                ],
                "registered_triggers": self.registered_trigger_kinds(),
                "delivery_channel": "QQ_PRIVATE_MASTER_ONLY",
                "master_qq_configured": bool(str(self.settings.master_qq_id or "").strip()),
                "onebot_connected": onebot_online,
                "shield_paused": bool(
                    shield_st.get("quiet_nursing_mode")
                    or shield_st.get("emergency_global_mute")
                    or shield_st.get("disconnect_protection_locked")
                    or not onebot_online
                ),
                "grace_policy": {
                    "task_reminder_grace_hours": 24,
                    "proactive_chat_grace_hours": 2,
                },
                "last_reconciled_at": prefs.get("last_reconciled_at"),
            }

    def create_schedule(
        self,
        *,
        title: str,
        trigger_kind: TriggerKind,
        schedule_mode: ScheduleMode = "ONCE",
        run_at_cst: str | None = None,
        cron_expr: str | None = None,
        topic_prompt: str = "",
        is_enabled: bool = True,
        created_source: str = "WEB",
    ) -> dict[str, Any]:
        kind = str(trigger_kind).strip().upper()
        if kind not in self._triggers:
            raise ValueError(f"未注册的主动触发器类型: {trigger_kind}")
        mode = str(schedule_mode).strip().upper()
        if mode not in {"ONCE", "CRON"}:
            raise ValueError(f"不支持的调度模式: {schedule_mode}")

        now_dt = _now_cst(self._clock)
        norm_run_at = ""
        norm_cron = ""
        if mode == "ONCE":
            parsed_dt = _parse_cst_iso(run_at_cst)
            if parsed_dt is None:
                raise ValueError("单次提醒/约聊必须提供合法的 ISO 时间（例如 2026-12-08T21:00:00+08:00）")
            norm_run_at = _to_cst_iso(parsed_dt)
        else:
            norm_cron = str(cron_expr or "").strip()
            if not norm_cron:
                raise ValueError("周期日程必须提供标准 5 段 Cron 表达式")
            try:
                CronTrigger.from_crontab(norm_cron, timezone=_CST)
            except ValueError as exc:
                raise ValueError(f"Cron 表达式格式无效: {exc}") from exc

        item: dict[str, Any] = {
            "id": f"sched_{uuid.uuid4().hex[:10]}",
            "title": str(title or "").strip()[:60] or "主人日程",
            "trigger_kind": kind,
            "schedule_mode": mode,
            "run_at_cst": norm_run_at,
            "cron_expr": norm_cron,
            "topic_prompt": str(topic_prompt or title or "").strip()[:300],
            "is_enabled": bool(is_enabled),
            "last_fired_at": None,
            "last_status": "PENDING",
            "last_status_note": "",
            "last_message_preview": "",
            "created_source": created_source,
            "created_at": _to_cst_iso(now_dt),
            "updated_at": _to_cst_iso(now_dt),
        }
        item["next_due_cst"] = _compute_next_due_cst(item, now_dt)

        with self._lock:
            prefs = self._load_prefs()
            prefs["items"].append(item)
            self._save_prefs(prefs)
        return item

    def update_schedule(
        self,
        schedule_id: str,
        *,
        is_enabled: bool | None = None,
        title: str | None = None,
        topic_prompt: str | None = None,
        run_at_cst: str | None = None,
        cron_expr: str | None = None,
    ) -> dict[str, Any]:
        now_dt = _now_cst(self._clock)
        with self._lock:
            prefs = self._load_prefs()
            target = next((x for x in prefs["items"] if x.get("id") == schedule_id), None)
            if target is None:
                raise LookupError(f"未找到定时日程: {schedule_id}")
            if is_enabled is not None:
                target["is_enabled"] = bool(is_enabled)
            if title is not None and title.strip():
                target["title"] = title.strip()[:60]
            if topic_prompt is not None:
                target["topic_prompt"] = topic_prompt.strip()[:300]
            if run_at_cst is not None and target.get("schedule_mode") == "ONCE":
                parsed_dt = _parse_cst_iso(run_at_cst)
                if parsed_dt is None:
                    raise ValueError("时间格式无效")
                target["run_at_cst"] = _to_cst_iso(parsed_dt)
                target["last_status"] = "PENDING"
            if cron_expr is not None and target.get("schedule_mode") == "CRON":
                CronTrigger.from_crontab(cron_expr.strip(), timezone=_CST)
                target["cron_expr"] = cron_expr.strip()
            target["next_due_cst"] = _compute_next_due_cst(target, now_dt)
            target["updated_at"] = _to_cst_iso(now_dt)
            self._save_prefs(prefs)
            return dict(target)

    def delete_schedule(self, schedule_id: str) -> dict[str, Any]:
        with self._lock:
            prefs = self._load_prefs()
            before = len(prefs["items"])
            prefs["items"] = [x for x in prefs["items"] if x.get("id") != schedule_id]
            if len(prefs["items"]) == before:
                raise LookupError(f"未找到定时日程: {schedule_id}")
            self._save_prefs(prefs)
            return {"deleted": True, "schedule_id": schedule_id}

    def ack_web_notices(self, notice_id: str | None = None) -> int:
        with self._lock:
            prefs = self._load_prefs()
            acked = 0
            for notice in prefs["pending_web_notices"]:
                if not notice.get("ack") and (notice_id is None or notice.get("id") == notice_id):
                    notice["ack"] = True
                    acked += 1
            self._save_prefs(prefs)
            return acked

    def _collect_recent_context(self) -> str:
        """只读读取近期 OPEN 待办或最新灵感片段作自然开场依据。"""
        with self.core_db.session() as session:
            todo = session.execute(
                text(
                    "SELECT title FROM todos WHERE status IN ('DRAFT', 'IN_PROGRESS') "
                    "ORDER BY updated_at DESC LIMIT 1"
                )
            ).first()
            if todo and todo[0]:
                return f"待办「{todo[0]}」"
            doc = session.execute(
                text(
                    "SELECT title FROM kb_documents WHERE status = 'PUBLISHED' "
                    "ORDER BY updated_at DESC LIMIT 1"
                )
            ).first()
            if doc and doc[0]:
                return f"最近归档文档《{doc[0]}》"
        return ""

    def _record_job_audit(self, *, status: str, payload: dict[str, Any]) -> None:
        now_iso = _to_cst_iso(_now_cst(self._clock))
        with self.core_db.session() as session:
            session.execute(
                text(
                    """
                    INSERT INTO async_jobs (
                        id, job_type, payload_json, status, progress_pct, attempts, max_attempts, created_at, updated_at
                    ) VALUES (
                        :id, 'SCHEDULED_BRIEF', :payload, :status, 100, 1, 1, :ts, :ts
                    )
                    """
                ),
                {
                    "id": f"job_os_{uuid.uuid4().hex[:12]}",
                    "payload": json.dumps({"brief_kind": "OWNER_SCHEDULE", **payload}, ensure_ascii=False),
                    "status": status,
                    "ts": now_iso,
                },
            )

    def _check_delivery_shield(self) -> tuple[bool, str]:
        master_qq = str(self.settings.master_qq_id or "").strip()
        if not master_qq:
            return False, "未配置 MASTER_QQ_ID，仅在 Web 驾驶舱留存温和提醒"
        if self.account_shield is not None:
            st = self.account_shield.get_status()
            if st.get("quiet_nursing_mode"):
                return False, "当前处于静默养号观察模式，已暂停向 QQ 推送"
            if st.get("emergency_global_mute"):
                return False, "全账号紧急静默总阀开启中，已暂停向 QQ 推送"
            if st.get("disconnect_protection_locked"):
                return False, "账号处于防二次封号停机锁，已暂停向 QQ 推送"
            allowed, reason = self.account_shield.check_outbound_allowed("owner_proactive", consume=True)
            if not allowed:
                return False, reason or "账号护盾出站流控生效，转为 Web 提示"
        if not getattr(self.onebot, "connected", False):
            return False, "QQ 协议端当前离线，已转为 Web 驾驶舱温和提示"
        return True, ""

    async def _execute_one_schedule(
        self,
        schedule_id: str,
        *,
        missed_delay_minutes: int,
        now_dt: datetime,
    ) -> dict[str, Any]:
        with self._lock:
            prefs = self._load_prefs()
            item = next((x for x in prefs["items"] if x.get("id") == schedule_id), None)
            if item is None:
                raise LookupError(f"未找到定时日程: {schedule_id}")
            item_copy = dict(item)

        trigger_kind = str(item_copy.get("trigger_kind") or "TASK_REMINDER").upper()
        trigger = self._triggers.get(trigger_kind)
        if trigger is None:
            raise ValueError(f"未知触发器类型: {trigger_kind}")

        persona_raw = read_global_pref(
            self.core_db,
            "_private_persona_prefs",
            default_private_persona_prefs,
        )
        recent_ctx = self._collect_recent_context()
        rendered = await trigger.render_message(
            item_copy,
            persona_prefs=persona_raw,
            recent_context=recent_ctx,
            missed_delay_minutes=missed_delay_minutes,
        )

        if rendered.get("skip"):
            status_val = "MISSED_SKIPPED"
            reason = str(rendered.get("skip_reason") or "已超过宽限期跳过")
            with self._lock:
                prefs = self._load_prefs()
                target = next((x for x in prefs["items"] if x.get("id") == schedule_id), None)
                if target is not None:
                    target["last_fired_at"] = _to_cst_iso(now_dt)
                    target["last_status"] = status_val
                    target["last_status_note"] = reason
                    if target.get("schedule_mode") == "ONCE":
                        target["is_enabled"] = False
                        target["next_due_cst"] = None
                    else:
                        target["next_due_cst"] = _compute_next_due_cst(target, now_dt)
                    target["updated_at"] = _to_cst_iso(now_dt)
                    self._save_prefs(prefs)
            self._record_job_audit(
                status="SUCCEEDED",
                payload={"schedule_id": schedule_id, "result": status_val, "reason": reason},
            )
            return {
                "schedule_id": schedule_id,
                "status": status_val,
                "reason": reason,
                "sent_qq": False,
                "web_notice_added": False,
                "message_preview": "",
            }

        msg_text = str(rendered.get("text") or "").strip()
        can_send_qq, shield_reason = self._check_delivery_shield()
        sent_qq = False
        web_notice_added = False
        final_status = "WEB_DEFERRED_SHIELD"

        if can_send_qq and self.onebot is not None:
            master_qq = str(self.settings.master_qq_id or "").strip()
            try:
                await self.onebot.send_private_msg(master_qq, msg_text)
                sent_qq = True
                final_status = "SENT_QQ"
            except (OneBotAPIError, OSError, RuntimeError) as exc:
                shield_reason = f"QQ 私聊推送失败已转 Web 提示: {exc}"

        with self._lock:
            prefs = self._load_prefs()
            if not sent_qq:
                web_notice_added = True
                prefs["pending_web_notices"].append(
                    {
                        "id": f"wn_{uuid.uuid4().hex[:10]}",
                        "schedule_id": schedule_id,
                        "title": str(item_copy.get("title") or ""),
                        "trigger_kind": trigger_kind,
                        "reason": shield_reason,
                        "preview_text": msg_text,
                        "created_at": _to_cst_iso(now_dt),
                        "ack": False,
                    }
                )
            target = next((x for x in prefs["items"] if x.get("id") == schedule_id), None)
            if target is not None:
                target["last_fired_at"] = _to_cst_iso(now_dt)
                target["last_status"] = final_status
                target["last_status_note"] = shield_reason if not sent_qq else "已仅向主人私聊推送"
                target["last_message_preview"] = msg_text
                if target.get("schedule_mode") == "ONCE":
                    target["is_enabled"] = False
                    target["next_due_cst"] = None
                else:
                    target["next_due_cst"] = _compute_next_due_cst(target, now_dt)
                target["updated_at"] = _to_cst_iso(now_dt)
            self._save_prefs(prefs)

        self._record_job_audit(
            status="SUCCEEDED",
            payload={
                "schedule_id": schedule_id,
                "trigger_kind": trigger_kind,
                "result": final_status,
                "degraded_zero_token": bool(rendered.get("degraded_zero_token", False)),
            },
        )
        return {
            "schedule_id": schedule_id,
            "status": final_status,
            "reason": shield_reason,
            "sent_qq": sent_qq,
            "web_notice_added": web_notice_added,
            "degraded_zero_token": bool(rendered.get("degraded_zero_token", False)),
            "message_preview": msg_text,
        }

    async def trigger_schedule_now(
        self,
        schedule_id: str,
        *,
        simulated_delay_minutes: int = 0,
    ) -> dict[str, Any]:
        """手工触发（或按模拟关机延迟评估）单条主人私聊日程。"""
        async with self._async_lock:
            now_dt = _now_cst(self._clock)
            return await self._execute_one_schedule(
                schedule_id,
                missed_delay_minutes=max(0, int(simulated_delay_minutes)),
                now_dt=now_dt,
            )

    async def evaluate_due_schedules(self) -> dict[str, Any]:
        """扫描已到期（含关机重启错过的）日程：<=24h 提醒补发，>2h 闲聊跳过，仅发主人私聊。"""
        async with self._async_lock:
            now_dt = _now_cst(self._clock)
            due_tasks: list[tuple[str, int]] = []
            with self._lock:
                prefs = self._load_prefs()
                for item in prefs["items"]:
                    if not item.get("is_enabled", True):
                        continue
                    due_iso = item.get("next_due_cst") or _compute_next_due_cst(item, now_dt)
                    due_dt = _parse_cst_iso(due_iso)
                    if due_dt is None:
                        continue
                    if due_dt <= now_dt:
                        # 防止 Cron 同一分钟内重复触发
                        last_fired = _parse_cst_iso(item.get("last_fired_at"))
                        if last_fired is not None and abs((now_dt - last_fired).total_seconds()) < 55:
                            continue
                        delay_min = max(0, int((now_dt - due_dt).total_seconds() // 60))
                        due_tasks.append((str(item["id"]), delay_min))

            results: list[dict[str, Any]] = []
            for sid, delay_min in due_tasks:
                res = await self._execute_one_schedule(
                    sid,
                    missed_delay_minutes=delay_min,
                    now_dt=now_dt,
                )
                results.append(res)

            with self._lock:
                prefs = self._load_prefs()
                prefs["last_reconciled_at"] = _to_cst_iso(now_dt)
                self._save_prefs(prefs)

            return {
                "checked_at": _to_cst_iso(now_dt),
                "processed_count": len(results),
                "results": results,
            }

    def handle_private_command(self, body_text: str) -> str:
        """0-Token 处理主人私聊 /提醒 /约聊 /自然语言创建、查看与取消。"""
        cleaned = body_text.strip()
        if not cleaned or cleaned in {"列表", "查看", "有哪些", "查看提醒"}:
            data = self.list_schedules()
            active = [x for x in data["items"] if x.get("is_enabled", True)]
            if not active:
                return "📅 当前暂无启用中的私聊定时提醒或预约约聊。发送 `/提醒 今晚21:00 复盘今日灵感` 或 `/提醒 取消 ID` 即可管理。"
            lines = [f"📅 主人私聊专属日程（共 {len(active)} 条启用中）："]
            for idx, item in enumerate(active[:10], start=1):
                tag = "约聊" if item["trigger_kind"] == "PROACTIVE_CHAT" else "提醒"
                due = item.get("next_due_cst") or item.get("cron_expr") or "-"
                lines.append(f"{idx}. [{tag}] {item['title']}（`{item['id']}`｜下一次：{due}）")
            return "\n".join(lines)

        if any(k in cleaned for k in ("取消", "删除", "停用")):
            with self._lock:
                prefs = self._load_prefs()
                target = next(
                    (
                        x
                        for x in prefs["items"]
                        if x["id"] in cleaned or (x.get("title") and x["title"] in cleaned)
                    ),
                    None,
                )
                if target is None and len(prefs["items"]) == 1:
                    target = prefs["items"][0]
            if target is None:
                return "❓ 未匹配到要取消的提醒编号或标题，请先发送 `/提醒 列表` 查看 ID。"
            self.update_schedule(str(target["id"]), is_enabled=False)
            return f"🛑 已停用私聊日程「{target['title']}」（`{target['id']}`）。"

        now_dt = _now_cst(self._clock)
        spec = parse_natural_schedule_instruction(cleaned, now_dt=now_dt)
        created = self.create_schedule(
            title=spec["title"],
            trigger_kind=spec["trigger_kind"],
            schedule_mode=spec["schedule_mode"],
            run_at_cst=spec["run_at_cst"] or None,
            cron_expr=spec["cron_expr"] or None,
            topic_prompt=spec["topic_prompt"],
            created_source="QQ_PRIVATE",
        )
        kind_lbl = "预约主动私聊开话题" if created["trigger_kind"] == "PROACTIVE_CHAT" else "定时事务提醒"
        when_lbl = created.get("next_due_cst") or created.get("cron_expr")
        return (
            f"✅ 已为您登记{kind_lbl}：`{created['title']}`（`{created['id']}`）\n"
            f"🕒 下次触发（仅限主人私聊）：{when_lbl}\n"
            "🛡️ 已绑定养号护盾与关机宽限策略（提醒 24h 内补发 / 约聊超 2h 自动跳过）。"
        )
