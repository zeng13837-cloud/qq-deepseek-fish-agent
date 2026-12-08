"""Phase 5/14 群硬风控引擎（严守 0-Token AST 门禁，支持 V1 兼容冻结 + V2 三阶渐进解冻与 #Mxx 审批）。"""

from __future__ import annotations

import asyncio
import json
import re
import threading
import time
import uuid
from collections import defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

from sqlalchemy import text

from app.adapters.onebot_v11 import (
    OneBotAPIError,
    OneBotV11Adapter,
    extract_plain_text,
    normalize_onebot_segments,
)
from app.config import Settings
from app.db.core import CoreDatabaseManager
from app.db.init_db import DEFAULT_AGENT_ID, DEFAULT_PROFILE_ID
from app.pipeline.text_utils import now_cst, now_cst_iso
from app.services.account_shield import GLOBAL_OWNER_PROFILE_ID, AccountShieldService

V1_FROZEN_REASON = "V1 明确冻结：禁止任何自动踢人/禁言/撤回，仅允许只读审计与记录"

ModerationMode = Literal["DISABLED", "SHADOW_AUDIT", "SEMI_AUTO_CONFIRM"]
RuleType = Literal["NEW_MEMBER", "AD_SPAM", "BANNED_WORD", "FLOOD"]
RiskLevel = Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"]
ModActionType = Literal[
    "RECALL_MSG",
    "MUTE_MEMBER",
    "KICK_MEMBER",
    "APPROVE_JOIN",
    "REJECT_JOIN",
    "WELCOME_MEMBER",
]

_VALID_MODES: frozenset[str] = frozenset({"DISABLED", "SHADOW_AUDIT", "SEMI_AUTO_CONFIRM"})
_VALID_RULE_TYPES: frozenset[str] = frozenset({"NEW_MEMBER", "AD_SPAM", "BANNED_WORD", "FLOOD"})
_VALID_RISK_LEVELS: frozenset[str] = frozenset({"LOW", "MEDIUM", "HIGH", "CRITICAL"})
_VALID_MOD_ACTIONS: frozenset[str] = frozenset(
    {"RECALL_MSG", "MUTE_MEMBER", "KICK_MEMBER", "APPROVE_JOIN", "REJECT_JOIN", "WELCOME_MEMBER"}
)

_DEFAULT_AD_SPAM_RE = re.compile(
    r"(?:加(?:我)?(?:微|vx|v)\s*[:：]?|刷单兼职|代考包过|低价引流|扫码领福利|t\.cn/[a-zA-Z0-9]+)",
    re.IGNORECASE,
)
_MOD_TICKET_TTL_MINUTES = 5


def _safe_json_dict(raw: Any) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(str(raw))
        return parsed if isinstance(parsed, dict) else {}
    except ValueError:
        return {}


@dataclass(frozen=True)
class ModerationCheckResult:
    """风控只读检查结果（V1 兼容结构，check_event_frozen 恒返回 DISABLED_V1 + NONE）。"""

    group_id: str
    effective_action_mode: str
    action_taken: str
    v1_frozen: bool
    reason: str
    rule_count: int


class ModerationGuard:
    """0-Token 硬风控守卫：保留 V1 兼容探针，同时支持 V2 三阶渐进解冻与 #Mxx 5 分钟审批工单。"""

    def __init__(
        self,
        core_db: CoreDatabaseManager,
        *,
        settings: Settings | None = None,
        onebot_adapter: OneBotV11Adapter | None = None,
        account_shield: AccountShieldService | None = None,
        monotonic_clock: Callable[[], float] | None = None,
    ) -> None:
        self.core_db = core_db
        self.settings = settings
        self.onebot_adapter = onebot_adapter
        self.account_shield = account_shield
        self._clock = monotonic_clock or time.monotonic
        self._db_lock = threading.RLock()
        self._ticket_async_locks: dict[str, asyncio.Lock] = {}
        self._flood_windows: dict[tuple[str, str], deque[float]] = defaultdict(deque)

    def _get_ticket_lock(self, ticket_id: str) -> asyncio.Lock:
        lock = self._ticket_async_locks.get(ticket_id)
        if lock is None:
            lock = asyncio.Lock()
            self._ticket_async_locks[ticket_id] = lock
        return lock

    # ================= V1 兼容冻结探针（保持 Phase 5 既有测试 100% 兼容） =================

    def list_rules(
        self,
        *,
        group_id: str | None = None,
        agent_id: str = DEFAULT_AGENT_ID,
    ) -> dict[str, Any]:
        conditions = ["agent_id = :aid"]
        params: dict[str, Any] = {"aid": agent_id}
        if group_id:
            conditions.append("group_id = :gid")
            params["gid"] = group_id
        where_sql = " AND ".join(conditions)

        with self.core_db.session() as session:
            rows = session.execute(
                text(f"SELECT * FROM moderation_rules WHERE {where_sql} ORDER BY id ASC"),
                params,
            ).mappings().all()

        items = [
            {
                "id": r["id"],
                "group_id": r["group_id"],
                "rule_type": r["rule_type"],
                "risk_level": r["risk_level"],
                "configured_action_mode": r["action_mode"],
                "effective_action_mode": "DISABLED_V1",
                "is_enabled": bool(r["is_enabled"]),
                "v1_frozen": True,
            }
            for r in rows
        ]
        return {
            "v1_frozen": True,
            "effective_action_mode": "DISABLED_V1",
            "frozen_reason": V1_FROZEN_REASON,
            "items": items,
            "count": len(items),
        }

    def check_event_frozen(
        self, event: dict[str, Any], *, agent_id: str = DEFAULT_AGENT_ID
    ) -> ModerationCheckResult:
        """V1 兼容接口：检查群事件但不执行任何强制处罚（100% 强制钳位 DISABLED_V1）。"""
        group_id = str(event.get("group_id") or "").strip()
        rule_count = 0
        if group_id:
            with self.core_db.session() as session:
                cnt = session.execute(
                    text(
                        "SELECT COUNT(*) FROM moderation_rules "
                        "WHERE agent_id = :aid AND group_id = :gid"
                    ),
                    {"aid": agent_id, "gid": group_id},
                ).scalar_one()
                rule_count = int(cnt or 0)

        return ModerationCheckResult(
            group_id=group_id,
            effective_action_mode="DISABLED_V1",
            action_taken="NONE",
            v1_frozen=True,
            reason=V1_FROZEN_REASON,
            rule_count=rule_count,
        )

    # ================= V2 三阶渐进解冻配置与规则管理 =================

    def _resolve_group_profile_row(self, session: Any, group_id: str) -> Any:
        gid = str(group_id or "").strip()
        row = None
        if gid and gid != GLOBAL_OWNER_PROFILE_ID:
            row = session.execute(
                text(
                    "SELECT id, agent_id, qq_group_id, group_name, dynamic_schema_json "
                    "FROM group_profiles WHERE qq_group_id = :gid AND id != :global_pid LIMIT 1"
                ),
                {"gid": gid, "global_pid": GLOBAL_OWNER_PROFILE_ID},
            ).mappings().first()
        return row

    def get_group_moderation_config(self, group_id: str) -> dict[str, Any]:
        gid = str(group_id or "").strip()
        with self.core_db.session() as session:
            row = self._resolve_group_profile_row(session, gid)
            dyn = _safe_json_dict(row["dynamic_schema_json"]) if row else {}
            prefs = dyn.get("_moderation_prefs")
            if not isinstance(prefs, dict):
                prefs = {}
            mode = str(prefs.get("mode") or "DISABLED").upper()
            if mode not in _VALID_MODES:
                mode = "DISABLED"
            audit_logs = prefs.get("audit_logs")
            if not isinstance(audit_logs, list):
                audit_logs = []
            rules_cnt = int(
                session.execute(
                    text("SELECT COUNT(*) FROM moderation_rules WHERE group_id = :gid"),
                    {"gid": gid},
                ).scalar_one()
                or 0
            )
        return {
            "group_id": gid,
            "profile_id": str(row["id"]) if row else None,
            "mode": mode,
            "unattended_auto_kick_forbidden": True,
            "rule_count": rules_cnt,
            "audit_log_count": len(audit_logs),
            "updated_at": prefs.get("updated_at"),
        }

    def set_group_moderation_mode(self, group_id: str, mode: ModerationMode) -> dict[str, Any]:
        """按群设置三阶硬风控模式（DISABLED / SHADOW_AUDIT / SEMI_AUTO_CONFIRM）。"""
        gid = str(group_id or "").strip()
        norm_mode = str(mode or "").strip().upper()
        if norm_mode not in _VALID_MODES:
            raise ValueError(f"不支持的风控模式: {mode}（仅支持 DISABLED / SHADOW_AUDIT / SEMI_AUTO_CONFIRM）")
        now_iso = now_cst_iso()
        with self.core_db.profile_lock, self.core_db.session() as session:
            row = self._resolve_group_profile_row(session, gid)
            if row is None:
                raise LookupError(f"未找到 QQ 群档案: {gid}")
            dyn = _safe_json_dict(row["dynamic_schema_json"])
            prefs = dyn.get("_moderation_prefs")
            if not isinstance(prefs, dict):
                prefs = {}
            prefs["mode"] = norm_mode
            prefs["updated_at"] = now_iso
            dyn["_moderation_prefs"] = prefs
            session.execute(
                text(
                    "UPDATE group_profiles SET dynamic_schema_json = :dyn, updated_at = :ts "
                    "WHERE id = :pid"
                ),
                {"dyn": json.dumps(dyn, ensure_ascii=False), "ts": now_iso, "pid": row["id"]},
            )
        return self.get_group_moderation_config(gid)

    def list_v2_rules(self, *, group_id: str | None = None) -> list[dict[str, Any]]:
        conditions = ["1=1"]
        params: dict[str, Any] = {}
        if group_id:
            conditions.append("group_id = :gid")
            params["gid"] = group_id.strip()
        with self.core_db.session() as session:
            rows = session.execute(
                text(
                    f"SELECT * FROM moderation_rules WHERE {' AND '.join(conditions)} "
                    "ORDER BY created_at DESC, id ASC"
                ),
                params,
            ).mappings().all()
        out: list[dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            item["config"] = _safe_json_dict(item.pop("config_json", "{}"))
            item["is_enabled"] = bool(item["is_enabled"])
            out.append(item)
        return out

    def create_rule(
        self,
        *,
        group_id: str,
        rule_type: RuleType,
        risk_level: RiskLevel = "MEDIUM",
        config: dict[str, Any] | None = None,
        is_enabled: bool = True,
    ) -> dict[str, Any]:
        gid = str(group_id or "").strip()
        if not gid:
            raise ValueError("group_id 不能为空")
        if rule_type not in _VALID_RULE_TYPES:
            raise ValueError(f"不支持的风控规则类型: {rule_type}")
        if risk_level not in _VALID_RISK_LEVELS:
            raise ValueError(f"不支持的风险等级: {risk_level}")

        cfg = dict(config or {})
        suggested_action = str(cfg.get("mod_action") or "").upper()
        if cfg.get("auto_kick") or (suggested_action == "KICK_MEMBER" and cfg.get("unattended")):
            raise ValueError("V2 安全红线：严禁启用无人值守全自动踢人")
        if suggested_action and suggested_action not in _VALID_MOD_ACTIONS:
            raise ValueError(f"不支持的拟建议动作: {suggested_action}")

        now_iso = now_cst_iso()
        rid = f"mrule_{uuid.uuid4().hex[:14]}"
        with self.core_db.profile_lock, self.core_db.session() as session:
            row = self._resolve_group_profile_row(session, gid)
            if row is None:
                raise LookupError(f"未找到 QQ 群档案: {gid}")
            session.execute(
                text(
                    """
                    INSERT INTO moderation_rules (
                        id, agent_id, profile_id, group_id, rule_type,
                        risk_level, action_mode, config_json, is_enabled,
                        created_at, updated_at
                    ) VALUES (
                        :id, :aid, :pid, :gid, :rtype,
                        :rlevel, 'ALERT_MASTER_CONFIRM', :cfg, :en,
                        :ts, :ts
                    )
                    """
                ),
                {
                    "id": rid,
                    "aid": str(row["agent_id"]),
                    "pid": str(row["id"]),
                    "gid": gid,
                    "rtype": rule_type,
                    "rlevel": risk_level,
                    "cfg": json.dumps(cfg, ensure_ascii=False),
                    "en": 1 if is_enabled else 0,
                    "ts": now_iso,
                },
            )
            saved = session.execute(
                text("SELECT * FROM moderation_rules WHERE id = :id"), {"id": rid}
            ).mappings().one()
        out = dict(saved)
        out["config"] = _safe_json_dict(out.pop("config_json", "{}"))
        out["is_enabled"] = bool(out["is_enabled"])
        return out

    def update_rule(
        self,
        rule_id: str,
        *,
        risk_level: RiskLevel | None = None,
        config: dict[str, Any] | None = None,
        is_enabled: bool | None = None,
    ) -> dict[str, Any]:
        now_iso = now_cst_iso()
        with self.core_db.profile_lock, self.core_db.session() as session:
            existing = session.execute(
                text("SELECT * FROM moderation_rules WHERE id = :id"), {"id": rule_id}
            ).mappings().first()
            if existing is None:
                raise LookupError(f"未找到风控规则: {rule_id}")
            next_risk = risk_level or str(existing["risk_level"])
            if next_risk not in _VALID_RISK_LEVELS:
                raise ValueError(f"不支持的风险等级: {next_risk}")
            next_cfg = dict(config) if config is not None else _safe_json_dict(existing["config_json"])
            if next_cfg.get("auto_kick") or next_cfg.get("unattended"):
                raise ValueError("V2 安全红线：严禁启用无人值守全自动踢人")
            next_en = int(is_enabled) if is_enabled is not None else int(existing["is_enabled"])
            session.execute(
                text(
                    """
                    UPDATE moderation_rules
                    SET risk_level = :rl,
                        action_mode = 'ALERT_MASTER_CONFIRM',
                        config_json = :cfg,
                        is_enabled = :en,
                        updated_at = :ts
                    WHERE id = :id
                    """
                ),
                {
                    "rl": next_risk,
                    "cfg": json.dumps(next_cfg, ensure_ascii=False),
                    "en": next_en,
                    "ts": now_iso,
                    "id": rule_id,
                },
            )
            saved = session.execute(
                text("SELECT * FROM moderation_rules WHERE id = :id"), {"id": rule_id}
            ).mappings().one()
        out = dict(saved)
        out["config"] = _safe_json_dict(out.pop("config_json", "{}"))
        out["is_enabled"] = bool(out["is_enabled"])
        return out

    def delete_rule(self, rule_id: str) -> bool:
        with self.core_db.profile_lock, self.core_db.session() as session:
            res = session.execute(
                text("DELETE FROM moderation_rules WHERE id = :id"), {"id": rule_id}
            )
            return int(res.rowcount or 0) > 0

    def list_audit_logs(self, *, group_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        with self.core_db.session() as session:
            if group_id:
                rows = session.execute(
                    text(
                        "SELECT qq_group_id, dynamic_schema_json FROM group_profiles "
                        "WHERE qq_group_id = :gid AND id != :global_pid"
                    ),
                    {"gid": group_id.strip(), "global_pid": GLOBAL_OWNER_PROFILE_ID},
                ).mappings().all()
            else:
                rows = session.execute(
                    text(
                        "SELECT qq_group_id, dynamic_schema_json FROM group_profiles "
                        "WHERE id != :global_pid AND COALESCE(qq_group_id, '') != :global_pid"
                    ),
                    {"global_pid": GLOBAL_OWNER_PROFILE_ID},
                ).mappings().all()
        logs: list[dict[str, Any]] = []
        for r in rows:
            dyn = _safe_json_dict(r["dynamic_schema_json"])
            prefs = dyn.get("_moderation_prefs")
            if isinstance(prefs, dict) and isinstance(prefs.get("audit_logs"), list):
                for entry in prefs["audit_logs"]:
                    if isinstance(entry, dict):
                        logs.append(entry)
        logs.sort(key=lambda x: str(x.get("created_at") or ""), reverse=True)
        return logs[:limit]

    # ================= 0-Token 实时风控规则匹配与 #Mxx 建单 =================

    def _append_audit_log(self, group_id: str, entry: dict[str, Any]) -> None:
        now_iso = now_cst_iso()
        with self.core_db.profile_lock, self.core_db.session() as session:
            row = self._resolve_group_profile_row(session, group_id)
            if row is None:
                return
            dyn = _safe_json_dict(row["dynamic_schema_json"])
            prefs = dyn.get("_moderation_prefs")
            if not isinstance(prefs, dict):
                prefs = {"mode": "DISABLED"}
            logs = prefs.get("audit_logs")
            if not isinstance(logs, list):
                logs = []
            logs.insert(0, entry)
            prefs["audit_logs"] = logs[:100]
            dyn["_moderation_prefs"] = prefs
            session.execute(
                text(
                    "UPDATE group_profiles SET dynamic_schema_json = :dyn, updated_at = :ts "
                    "WHERE id = :pid"
                ),
                {"dyn": json.dumps(dyn, ensure_ascii=False), "ts": now_iso, "pid": row["id"]},
            )

    def _next_mod_confirm_code(self, session: Any, *, agent_id: str) -> str:
        existing_codes = session.execute(
            text("SELECT confirm_code FROM group_action_proposals WHERE agent_id = :aid"),
            {"aid": agent_id},
        ).scalars().all()
        max_num = 0
        for code in existing_codes:
            cleaned = str(code or "").strip().lstrip("#")
            if cleaned.upper().startswith("M") and cleaned[1:].isdigit():
                max_num = max(max_num, int(cleaned[1:]))
        return f"#M{max_num + 1:02d}"

    def _match_rule(
        self,
        *,
        event: dict[str, Any],
        group_id: str,
        user_id: str,
        plain_text: str,
        rules: list[dict[str, Any]],
    ) -> tuple[dict[str, Any], ModActionType, str] | None:
        post_type = str(event.get("post_type") or "")
        if post_type == "notice" and event.get("notice_type") == "group_increase":
            for r in rules:
                if r["rule_type"] == "NEW_MEMBER":
                    cfg = r["config"]
                    return r, "WELCOME_MEMBER", f"新成员 {user_id} 入群，建议发送欢迎语：{cfg.get('welcome_text') or '欢迎加入群聊！'}"
            return None

        if post_type == "request" and event.get("request_type") == "group":
            for r in rules:
                if r["rule_type"] == "NEW_MEMBER":
                    return r, "APPROVE_JOIN", f"收到成员 {user_id} 加群申请（验证信息：{str(event.get('comment') or '')[:60]}）"
            return None

        if post_type != "message":
            return None

        for r in rules:
            rtype = r["rule_type"]
            cfg = r["config"]
            if rtype == "BANNED_WORD":
                raw_words = cfg.get("words") or cfg.get("keywords") or []
                words = [str(w).strip() for w in raw_words if str(w).strip()]
                low = plain_text.lower()
                for w in words:
                    if w.lower() in low:
                        action: ModActionType = (
                            cfg.get("mod_action")
                            if cfg.get("mod_action") in _VALID_MOD_ACTIONS
                            else "RECALL_MSG"
                        )
                        return r, action, f"命中违禁词「{w}」"

            elif rtype == "AD_SPAM":
                matched_ad = bool(_DEFAULT_AD_SPAM_RE.search(plain_text))
                if not matched_ad:
                    for pat in cfg.get("patterns") or []:
                        if str(pat).strip() and re.search(str(pat), plain_text, re.IGNORECASE):
                            matched_ad = True
                            break
                if matched_ad:
                    action = (
                        cfg.get("mod_action")
                        if cfg.get("mod_action") in _VALID_MOD_ACTIONS
                        else "RECALL_MSG"
                    )
                    return r, action, "命中疑似广告引流/违规外链特征"

            elif rtype == "FLOOD" and user_id:
                win_sec = max(2, int(cfg.get("window_sec") or 10))
                max_msgs = max(2, int(cfg.get("max_messages") or 5))
                now_m = self._clock()
                dq = self._flood_windows[(group_id, user_id)]
                dq.append(now_m)
                while dq and (now_m - dq[0]) > win_sec:
                    dq.popleft()
                if len(dq) >= max_msgs:
                    action = (
                        cfg.get("mod_action")
                        if cfg.get("mod_action") in _VALID_MOD_ACTIONS
                        else "MUTE_MEMBER"
                    )
                    return r, action, f"连续 {win_sec}s 内发送 {len(dq)} 条消息触发刷屏阈值({max_msgs})"

        return None

    def evaluate_event(self, event: dict[str, Any]) -> dict[str, Any]:
        """0-Token 评估群事件：按群三阶模式返回 NONE / SHADOW_LOGGED / TICKET_CREATED(#Mxx)。"""
        group_id = str(event.get("group_id") or "").strip()
        if not group_id:
            return {"mode": "DISABLED", "triggered": False, "action_taken": "NONE"}

        cfg = self.get_group_moderation_config(group_id)
        mode = cfg["mode"]
        if mode == "DISABLED":
            return {"mode": "DISABLED", "triggered": False, "action_taken": "NONE"}

        user_id = str(event.get("user_id") or "").strip()
        bot_qq = str(
            (self.onebot_adapter.bot_qq_id if self.onebot_adapter else "")
            or (self.settings.bot_qq_account if self.settings else "")
        ).strip()
        master_qq = str(self.settings.master_qq_id if self.settings else "").strip()
        if (bot_qq and user_id == bot_qq) or (master_qq and user_id == master_qq):
            return {"mode": mode, "triggered": False, "action_taken": "NONE", "reason": "exempt_actor"}

        rules = [r for r in self.list_v2_rules(group_id=group_id) if r["is_enabled"]]
        if not rules:
            return {"mode": mode, "triggered": False, "action_taken": "NONE"}

        segments = normalize_onebot_segments(event.get("message"))
        plain = extract_plain_text(segments, str(event.get("raw_message") or ""))
        hit = self._match_rule(
            event=event,
            group_id=group_id,
            user_id=user_id,
            plain_text=plain,
            rules=rules,
        )
        if hit is None:
            return {"mode": mode, "triggered": False, "action_taken": "NONE"}

        rule, mod_action, reason = hit
        now_dt = now_cst()
        now_iso = now_dt.isoformat(timespec="milliseconds")
        msg_id = str(event.get("message_id") or "").strip()
        audit_entry = {
            "id": f"maud_{uuid.uuid4().hex[:12]}",
            "group_id": group_id,
            "user_id": user_id,
            "message_id": msg_id,
            "rule_id": rule["id"],
            "rule_type": rule["rule_type"],
            "risk_level": rule["risk_level"],
            "mode": mode,
            "mod_action": mod_action,
            "reason": reason,
            "excerpt": plain[:100],
            "created_at": now_iso,
        }
        self._append_audit_log(group_id, audit_entry)

        if mode == "SHADOW_AUDIT":
            alert_text = (
                f"🛡️ [影子风控审计] 群 {group_id} 触发规则 {rule['rule_type']}（{rule['risk_level']}）\n"
                f"- 原因：{reason}\n"
                f"- 触发人：{user_id or '未知'} | 建议动作：{mod_action}（仅审计未执法）"
            )
            return {
                "mode": mode,
                "triggered": True,
                "action_taken": "SHADOW_LOGGED",
                "audit_entry": audit_entry,
                "master_alert_text": alert_text,
            }

        # SEMI_AUTO_CONFIRM：严守 26 表零 DDL，复用 group_action_proposals 存 #Mxx 5 分钟审批工单
        expires_iso = (now_dt + timedelta(minutes=_MOD_TICKET_TTL_MINUTES)).isoformat(
            timespec="milliseconds"
        )
        rule_cfg = rule.get("config") or {}
        ban_dur = max(60, min(86400 * 30, int(rule_cfg.get("ban_duration_sec") or 600)))
        fallback_manual = (
            f"请管理员前往 QQ 群 [{group_id}] 手动核查成员 {user_id or '-'}（原因：{reason}），"
            f"按需执行 {mod_action}。"
        )
        payload = {
            "ticket_kind": "MODERATION",
            "mod_action": mod_action,
            "group_id": group_id,
            "target_user_id": user_id,
            "message_id": msg_id,
            "ban_duration_sec": ban_dur,
            "flag": str(event.get("flag") or ""),
            "sub_type": str(event.get("sub_type") or "add"),
            "welcome_text": str(rule_cfg.get("welcome_text") or "欢迎加入交流！请留意群公告与秩序规范。"),
            "rule_id": rule["id"],
            "rule_type": rule["rule_type"],
            "risk_level": rule["risk_level"],
            "reason": reason,
            "excerpt": plain[:100],
            "fallback_manual_text": fallback_manual,
        }
        ticket_id = f"prop_{uuid.uuid4().hex[:16]}"
        with self._db_lock, self.core_db.session() as session:
            prof = self._resolve_group_profile_row(session, group_id)
            pid = str(prof["id"]) if prof else DEFAULT_PROFILE_ID
            aid = str(prof["agent_id"]) if prof else DEFAULT_AGENT_ID
            code = self._next_mod_confirm_code(session, agent_id=aid)
            # action_type 使用合规枚举 'SET_ESSENCE' 占位，真实风控动作由 payload_json.mod_action 与 #Mxx 区分
            session.execute(
                text(
                    """
                    INSERT INTO group_action_proposals (
                        id, agent_id, profile_id, group_id, action_type, confirm_code,
                        payload_json, trigger_source, status, expires_at, created_at
                    ) VALUES (
                        :id, :aid, :pid, :gid, 'SET_ESSENCE', :code,
                        :payload, 'MANUAL', 'PENDING_CONFIRM', :exp, :now
                    )
                    """
                ),
                {
                    "id": ticket_id,
                    "aid": aid,
                    "pid": pid,
                    "gid": group_id,
                    "code": code,
                    "payload": json.dumps(payload, ensure_ascii=False),
                    "exp": expires_iso,
                    "now": now_iso,
                },
            )
            saved = session.execute(
                text("SELECT * FROM group_action_proposals WHERE id = :id"),
                {"id": ticket_id},
            ).mappings().one()

        ticket_out = self._serialize_mod_ticket(saved)
        alert_text = (
            f"🚨 [半自动风控工单 {code}] 群 {group_id} 触发 {rule['rule_type']}（{rule['risk_level']}）\n"
            f"- 原因：{reason}\n"
            f"- 拟执行：{mod_action}（目标：{user_id or msg_id or '-'}）\n"
            f"- 5 分钟内回复 `/确认 {code}` 执行，或回复 `/取消 {code}` 放弃。"
        )
        return {
            "mode": mode,
            "triggered": True,
            "action_taken": "TICKET_CREATED",
            "audit_entry": audit_entry,
            "ticket": ticket_out,
            "master_alert_text": alert_text,
        }

    @staticmethod
    def _serialize_mod_ticket(row: Any) -> dict[str, Any]:
        item = dict(row)
        payload = _safe_json_dict(item.pop("payload_json", "{}"))
        item["payload"] = payload
        item["ticket_kind"] = payload.get("ticket_kind") or "MODERATION"
        item["mod_action"] = payload.get("mod_action") or item["action_type"]
        return item

    def list_moderation_tickets(
        self,
        *,
        group_id: str | None = None,
        status: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        now_iso = now_cst_iso()
        with self._db_lock, self.core_db.session() as session:
            session.execute(
                text(
                    "UPDATE group_action_proposals "
                    "SET status = 'EXPIRED', execution_result = '超过 5 分钟确认有效期已自动失效' "
                    "WHERE status = 'PENDING_CONFIRM' AND confirm_code LIKE '#M%' AND expires_at < :now_iso"
                ),
                {"now_iso": now_iso},
            )
            conds = ["confirm_code LIKE '#M%'"]
            params: dict[str, Any] = {"lim": limit}
            if group_id:
                conds.append("group_id = :gid")
                params["gid"] = group_id.strip()
            if status:
                conds.append("status = :st")
                params["st"] = status
            rows = session.execute(
                text(
                    f"SELECT * FROM group_action_proposals WHERE {' AND '.join(conds)} "
                    "ORDER BY created_at DESC LIMIT :lim"
                ),
                params,
            ).mappings().all()
        return [self._serialize_mod_ticket(r) for r in rows]

    def _find_mod_ticket(self, session: Any, ticket_ref: str) -> Any:
        cleaned = ticket_ref.strip()
        if cleaned.lower().startswith("m") and cleaned[1:].isdigit():
            cleaned = f"#M{cleaned[1:].zfill(2)}"
        elif cleaned.lower().startswith("#m") and cleaned[2:].isdigit():
            cleaned = f"#M{cleaned[2:].zfill(2)}"
        return session.execute(
            text(
                "SELECT * FROM group_action_proposals "
                "WHERE (id = :ref OR confirm_code = :ref) AND confirm_code LIKE '#M%' "
                "ORDER BY created_at DESC LIMIT 1"
            ),
            {"ref": cleaned},
        ).mappings().first()

    def cancel_ticket(self, ticket_ref: str, *, actor_is_master: bool = True) -> dict[str, Any]:
        if not actor_is_master:
            raise PermissionError("⛔ 仅主人可取消 #Mxx 风控工单。")
        now_iso = now_cst_iso()
        with self._db_lock, self.core_db.session() as session:
            row = self._find_mod_ticket(session, ticket_ref)
            if row is None:
                raise LookupError(f"未找到风控工单 {ticket_ref}")
            if row["status"] != "PENDING_CONFIRM":
                return {
                    "changed": False,
                    "message": f"风控工单 {row['confirm_code']} 当前状态为 {row['status']}。",
                    "proposal": self._serialize_mod_ticket(row),
                }
            session.execute(
                text(
                    "UPDATE group_action_proposals SET status = 'CANCELLED', executed_at = :ts, "
                    "execution_result = '主人手动取消风控处置' WHERE id = :id"
                ),
                {"ts": now_iso, "id": row["id"]},
            )
            saved = session.execute(
                text("SELECT * FROM group_action_proposals WHERE id = :id"), {"id": row["id"]}
            ).mappings().one()
        return {
            "changed": True,
            "message": f"已取消风控工单 {saved['confirm_code']}。",
            "proposal": self._serialize_mod_ticket(saved),
        }

    async def confirm_ticket(
        self,
        ticket_ref: str,
        *,
        actor_is_master: bool = True,
        now_dt: datetime | None = None,
    ) -> dict[str, Any]:
        """原子锁确认并执行 #Mxx 风控工单（协议受限自动转 FALLBACK_MANUAL）。"""
        if not actor_is_master:
            raise PermissionError("⛔ 仅主人可确认执行 #Mxx 风控工单。")
        current_dt = now_dt or now_cst()
        now_iso = current_dt.isoformat(timespec="milliseconds")

        with self._db_lock, self.core_db.session() as session:
            session.execute(
                text(
                    "UPDATE group_action_proposals "
                    "SET status = 'EXPIRED', execution_result = '超过 5 分钟确认有效期已自动失效' "
                    "WHERE status = 'PENDING_CONFIRM' AND confirm_code LIKE '#M%' AND expires_at < :now_iso"
                ),
                {"now_iso": now_iso},
            )
            row = self._find_mod_ticket(session, ticket_ref)
            if row is None:
                raise LookupError(f"未找到风控工单 {ticket_ref}")
            ticket_id = str(row["id"])

        async with self._get_ticket_lock(ticket_id):
            if self.account_shield is not None and self.account_shield.get_status().get("outbound_blocked"):
                _, shield_reason = self.account_shield.check_outbound_allowed("moderation", consume=False)
                with self._db_lock, self.core_db.session() as session:
                    cur = session.execute(
                        text("SELECT * FROM group_action_proposals WHERE id = :id"), {"id": ticket_id}
                    ).mappings().first()
                return {
                    "executed": False,
                    "status": str(cur["status"]) if cur else "PENDING_CONFIRM",
                    "message": shield_reason,
                    "proposal": self._serialize_mod_ticket(cur) if cur else None,
                }

            with self._db_lock, self.core_db.session() as session:
                fresh = session.execute(
                    text("SELECT * FROM group_action_proposals WHERE id = :id"), {"id": ticket_id}
                ).mappings().first()
                if fresh is None:
                    raise LookupError(f"未找到风控工单 {ticket_ref}")
                code = str(fresh["confirm_code"])
                if fresh["status"] != "PENDING_CONFIRM":
                    return {
                        "executed": False,
                        "status": str(fresh["status"]),
                        "message": f"ℹ️ 风控工单 {code} 当前状态为 {fresh['status']}，已跳过重复执行。",
                        "proposal": self._serialize_mod_ticket(fresh),
                    }
                claim = session.execute(
                    text(
                        """
                        UPDATE group_action_proposals
                        SET status = 'EXECUTED',
                            executed_at = :now_iso,
                            execution_result = 'EXECUTING_CLAIMED'
                        WHERE id = :id
                          AND status = 'PENDING_CONFIRM'
                          AND expires_at >= :now_iso
                        """
                    ),
                    {"id": ticket_id, "now_iso": now_iso},
                )
                if int(claim.rowcount or 0) == 0:
                    reloaded = session.execute(
                        text("SELECT * FROM group_action_proposals WHERE id = :id"), {"id": ticket_id}
                    ).mappings().one()
                    return {
                        "executed": False,
                        "status": str(reloaded["status"]),
                        "message": f"ℹ️ 风控工单 {code} 已被并发接管或已过期。",
                        "proposal": self._serialize_mod_ticket(reloaded),
                    }
                payload = _safe_json_dict(fresh["payload_json"])
                gid = str(fresh["group_id"])

            final_status: Literal["EXECUTED", "FALLBACK_MANUAL"]
            exec_msg: str
            adapter = self.onebot_adapter
            if adapter is None or not getattr(adapter, "connected", False):
                final_status = "FALLBACK_MANUAL"
                exec_msg = f"⚠️ {code} OneBot 未连接，已转人工处理：{payload.get('fallback_manual_text', '')}"
            else:
                try:
                    mod_act = str(payload.get("mod_action") or "")
                    uid = str(payload.get("target_user_id") or "")
                    mid = str(payload.get("message_id") or "")
                    if mod_act == "RECALL_MSG":
                        if not mid:
                            raise OneBotAPIError("缺少 message_id")
                        await adapter.delete_msg(mid)
                    elif mod_act == "MUTE_MEMBER":
                        if not uid:
                            raise OneBotAPIError("缺少 target_user_id")
                        await adapter.set_group_ban(gid, uid, int(payload.get("ban_duration_sec") or 600))
                    elif mod_act == "KICK_MEMBER":
                        if not uid:
                            raise OneBotAPIError("缺少 target_user_id")
                        await adapter.set_group_kick(gid, uid)
                    elif mod_act == "APPROVE_JOIN":
                        await adapter.set_group_add_request(
                            str(payload.get("flag") or ""), str(payload.get("sub_type") or "add"), approve=True
                        )
                    elif mod_act == "REJECT_JOIN":
                        await adapter.set_group_add_request(
                            str(payload.get("flag") or ""),
                            str(payload.get("sub_type") or "add"),
                            approve=False,
                            reason=str(payload.get("reason") or "未通过入群核验"),
                        )
                    elif mod_act == "WELCOME_MEMBER":
                        await adapter.send_group_msg(gid, str(payload.get("welcome_text") or "欢迎加入！"))
                    else:
                        raise OneBotAPIError(f"未知风控动作 {mod_act}")
                    final_status = "EXECUTED"
                    exec_msg = f"✅ {code} 风控动作 [{mod_act}] 已确认执行成功。"
                except (OneBotAPIError, OSError, RuntimeError, ValueError) as exc:
                    payload["fallback_reason"] = str(exc)
                    final_status = "FALLBACK_MANUAL"
                    exec_msg = f"⚠️ {code} 自动风控执行受限（{exc}），已转人工兜底：\n{payload.get('fallback_manual_text', '')}"

            with self._db_lock, self.core_db.session() as session:
                session.execute(
                    text(
                        "UPDATE group_action_proposals SET status = :st, executed_at = :ts, "
                        "execution_result = :res, payload_json = :payload WHERE id = :id"
                    ),
                    {
                        "st": final_status,
                        "ts": now_cst_iso(),
                        "res": exec_msg,
                        "payload": json.dumps(payload, ensure_ascii=False),
                        "id": ticket_id,
                    },
                )
                saved = session.execute(
                    text("SELECT * FROM group_action_proposals WHERE id = :id"), {"id": ticket_id}
                ).mappings().one()
        return {
            "executed": final_status == "EXECUTED",
            "status": final_status,
            "message": exec_msg,
            "proposal": self._serialize_mod_ticket(saved),
        }
