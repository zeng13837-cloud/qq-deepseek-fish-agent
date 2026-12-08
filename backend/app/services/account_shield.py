"""V2.0 全局主人锚点（GLOBAL_OWNER）兼容层与 QQ 账号安全护盾（0-Token，禁导 LLM/HTTP）。"""

from __future__ import annotations

import json
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db.core import CoreDatabaseManager
from app.db.init_db import DEFAULT_AGENT_ID, DEFAULT_PROFILE_ID
from app.pipeline.text_utils import now_cst_iso

GLOBAL_OWNER_PROFILE_ID = "GLOBAL_OWNER"
_RISK_DISCONNECT_KEYWORDS = (
    "风控",
    "异地",
    "强退",
    "冻结",
    "被踢",
    "kicked",
    "offline",
    "token",
    "401",
    "403",
    "code=1006",
    "code=400",
)


def _safe_json_dict(raw: Any) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(str(raw))
        return parsed if isinstance(parsed, dict) else {}
    except ValueError:
        return {}


def ensure_global_owner_profile(session: Session, *, agent_id: str = DEFAULT_AGENT_ID) -> None:
    """幂等确保 GLOBAL_OWNER 全局锚点行存在（严守 26 表零 DDL，不改动既有列）。"""
    session.execute(
        text(
            """
            INSERT OR IGNORE INTO group_profiles (
                id, agent_id, qq_group_id, group_name, project_id,
                active_phase, scene_template, dynamic_schema_json
            )
            VALUES (
                :pid, :aid, :gid, '全局主人配置锚点', 'proj_default',
                'INCUBATION', 'GLOBAL_OWNER', '{}'
            )
            """
        ),
        {
            "pid": GLOBAL_OWNER_PROFILE_ID,
            "aid": agent_id,
            "gid": GLOBAL_OWNER_PROFILE_ID,
        },
    )


def read_global_pref(
    core_db: CoreDatabaseManager,
    pref_key: str,
    default_factory: Callable[[], dict[str, Any]],
) -> dict[str, Any]:
    """从 GLOBAL_OWNER 读取全局配置键；若缺失则平滑回退兼容 V1 主群行并幂等迁移同步。"""
    prefs = default_factory()
    with core_db.profile_lock, core_db.session() as session:
        global_row = session.execute(
            text("SELECT dynamic_schema_json FROM group_profiles WHERE id = :pid"),
            {"pid": GLOBAL_OWNER_PROFILE_ID},
        ).first()
        global_dyn = _safe_json_dict(global_row[0] if global_row else None)
        val = global_dyn.get(pref_key)
        if isinstance(val, dict):
            prefs.update(val)
            return prefs

        legacy_row = session.execute(
            text("SELECT dynamic_schema_json FROM group_profiles WHERE id = :pid"),
            {"pid": DEFAULT_PROFILE_ID},
        ).first()
        legacy_dyn = _safe_json_dict(legacy_row[0] if legacy_row else None)
        legacy_val = legacy_dyn.get(pref_key)
        if isinstance(legacy_val, dict):
            prefs.update(legacy_val)
            ensure_global_owner_profile(session)
            global_dyn[pref_key] = dict(legacy_val)
            session.execute(
                text(
                    "UPDATE group_profiles SET dynamic_schema_json = :dyn, updated_at = :ts "
                    "WHERE id = :pid"
                ),
                {
                    "dyn": json.dumps(global_dyn, ensure_ascii=False),
                    "ts": now_cst_iso(),
                    "pid": GLOBAL_OWNER_PROFILE_ID,
                },
            )
    return prefs


def write_global_pref(
    core_db: CoreDatabaseManager,
    pref_key: str,
    value: dict[str, Any],
) -> dict[str, Any]:
    """受 profile_lock 并发保护写入 GLOBAL_OWNER 全局配置键。"""
    now_iso = now_cst_iso()
    with core_db.profile_lock, core_db.session() as session:
        ensure_global_owner_profile(session)
        row = session.execute(
            text("SELECT dynamic_schema_json FROM group_profiles WHERE id = :pid"),
            {"pid": GLOBAL_OWNER_PROFILE_ID},
        ).first()
        dyn = _safe_json_dict(row[0] if row else None)
        dyn[pref_key] = value
        session.execute(
            text(
                "UPDATE group_profiles SET dynamic_schema_json = :dyn, updated_at = :ts "
                "WHERE id = :pid"
            ),
            {
                "dyn": json.dumps(dyn, ensure_ascii=False),
                "ts": now_iso,
                "pid": GLOBAL_OWNER_PROFILE_ID,
            },
        )
    return dict(value)


def default_account_shield_prefs() -> dict[str, Any]:
    return {
        "quiet_nursing_mode": False,
        "emergency_global_mute": False,
        "global_send_per_min_limit": 12,
        "global_send_per_hour_limit": 120,
        "disconnect_protection_locked": False,
        "disconnect_lock_reason": "",
        "disconnect_locked_at": None,
        "vpn_risk_status": "UNKNOWN",
        "vpn_risk_summary": "",
        "vpn_checked_at": None,
    }


def is_risk_disconnect_reason(reason: str) -> bool:
    """判断协议掉线原因是否带有风控/异地强退特征。"""
    lower = str(reason or "").lower()
    return any(kw in lower for kw in _RISK_DISCONNECT_KEYWORDS)


class AccountShieldService:
    """0-Token QQ 账号安全护盾：静默养号观察开关、全账号级总阀、掉线停机锁与 VPN 状态镜像。"""

    def __init__(
        self,
        *,
        core_db: CoreDatabaseManager,
        monotonic_clock: Callable[[], float] | None = None,
    ) -> None:
        self.core_db = core_db
        self._clock = monotonic_clock or time.monotonic
        self._rate_lock = threading.RLock()
        self._send_timestamps: deque[float] = deque()

    def _normalize_prefs(self, raw: dict[str, Any]) -> dict[str, Any]:
        prefs = default_account_shield_prefs()
        prefs.update(raw)
        prefs["quiet_nursing_mode"] = bool(prefs.get("quiet_nursing_mode", False))
        prefs["emergency_global_mute"] = bool(prefs.get("emergency_global_mute", False))
        prefs["global_send_per_min_limit"] = max(
            1, min(120, int(prefs.get("global_send_per_min_limit", 12)))
        )
        prefs["global_send_per_hour_limit"] = max(
            1, min(1000, int(prefs.get("global_send_per_hour_limit", 120)))
        )
        prefs["disconnect_protection_locked"] = bool(
            prefs.get("disconnect_protection_locked", False)
        )
        prefs["disconnect_lock_reason"] = str(prefs.get("disconnect_lock_reason") or "")[:300]
        prefs["vpn_risk_status"] = str(prefs.get("vpn_risk_status") or "UNKNOWN")[:32]
        prefs["vpn_risk_summary"] = str(prefs.get("vpn_risk_summary") or "")[:300]
        return prefs

    def get_status(self) -> dict[str, Any]:
        prefs = self._normalize_prefs(
            read_global_pref(self.core_db, "_account_shield_prefs", default_account_shield_prefs)
        )
        now_m = self._clock()
        with self._rate_lock:
            self._prune_expired_locked(now_m)
            used_min = sum(1 for ts in self._send_timestamps if (now_m - ts) < 60.0)
            used_hour = len(self._send_timestamps)
        return {
            **prefs,
            "used_last_minute": used_min,
            "used_last_hour": used_hour,
            "outbound_blocked": bool(
                prefs["quiet_nursing_mode"]
                or prefs["emergency_global_mute"]
                or prefs["disconnect_protection_locked"]
            ),
        }

    def update_prefs(
        self,
        *,
        quiet_nursing_mode: bool | None = None,
        emergency_global_mute: bool | None = None,
        global_send_per_min_limit: int | None = None,
        global_send_per_hour_limit: int | None = None,
        clear_disconnect_lock: bool = False,
    ) -> dict[str, Any]:
        prefs = self._normalize_prefs(
            read_global_pref(self.core_db, "_account_shield_prefs", default_account_shield_prefs)
        )
        if quiet_nursing_mode is not None:
            prefs["quiet_nursing_mode"] = bool(quiet_nursing_mode)
        if emergency_global_mute is not None:
            prefs["emergency_global_mute"] = bool(emergency_global_mute)
        if global_send_per_min_limit is not None:
            prefs["global_send_per_min_limit"] = max(1, min(120, int(global_send_per_min_limit)))
        if global_send_per_hour_limit is not None:
            prefs["global_send_per_hour_limit"] = max(1, min(1000, int(global_send_per_hour_limit)))
        if clear_disconnect_lock:
            prefs["disconnect_protection_locked"] = False
            prefs["disconnect_lock_reason"] = ""
            prefs["disconnect_locked_at"] = None
        write_global_pref(self.core_db, "_account_shield_prefs", prefs)
        return self.get_status()

    def trigger_disconnect_protection(self, reason: str) -> dict[str, Any]:
        """触发风控掉线防二次封号停机保护锁。"""
        prefs = self._normalize_prefs(
            read_global_pref(self.core_db, "_account_shield_prefs", default_account_shield_prefs)
        )
        prefs["disconnect_protection_locked"] = True
        prefs["disconnect_lock_reason"] = str(reason or "协议掉线触发防风控停机保护")[:300]
        prefs["disconnect_locked_at"] = now_cst_iso()
        write_global_pref(self.core_db, "_account_shield_prefs", prefs)
        return self.get_status()

    def record_vpn_status(self, *, status: str, summary: str) -> dict[str, Any]:
        """更新宿主/探针上报的 VPN 风险态镜像。"""
        prefs = self._normalize_prefs(
            read_global_pref(self.core_db, "_account_shield_prefs", default_account_shield_prefs)
        )
        prefs["vpn_risk_status"] = str(status or "UNKNOWN").upper()[:32]
        prefs["vpn_risk_summary"] = str(summary or "")[:300]
        prefs["vpn_checked_at"] = now_cst_iso()
        write_global_pref(self.core_db, "_account_shield_prefs", prefs)
        return self.get_status()

    def _prune_expired_locked(self, now_m: float) -> None:
        while self._send_timestamps and (now_m - self._send_timestamps[0]) >= 3600.0:
            self._send_timestamps.popleft()

    def check_outbound_allowed(
        self,
        channel: str,
        *,
        consume: bool = True,
    ) -> tuple[bool, str]:
        """校验是否允许经 QQ/空间对外发送（0-Token，严格串联养号模式/停机锁/全账号级总阀）。"""
        prefs = self._normalize_prefs(
            read_global_pref(self.core_db, "_account_shield_prefs", default_account_shield_prefs)
        )
        if prefs["quiet_nursing_mode"]:
            return (
                False,
                f"🛡️ 静默养号观察模式已开启（通道 {channel}）：0-Token 采集与 Web 后台正常，已拦截一切对外发送。",
            )
        if prefs["emergency_global_mute"]:
            return (
                False,
                f"🛑 全账号紧急静默总闸已开启（通道 {channel}）：已暂停一切对外群/私聊与空间发送。",
            )
        if prefs["disconnect_protection_locked"]:
            return (
                False,
                f"🔒 账号处于掉线防二次封号停机保护锁（{prefs['disconnect_lock_reason'] or '待核查'}），请先确认网络直连后再解除。",
            )

        now_m = self._clock()
        per_min = int(prefs["global_send_per_min_limit"])
        per_hour = int(prefs["global_send_per_hour_limit"])
        with self._rate_lock:
            self._prune_expired_locked(now_m)
            used_min = sum(1 for ts in self._send_timestamps if (now_m - ts) < 60.0)
            used_hour = len(self._send_timestamps)
            if used_min >= per_min:
                return (
                    False,
                    f"⏱️ 触发全账号级每分钟发送总阀（{used_min}/{per_min}），已自动截断 {channel} 防风控。",
                )
            if used_hour >= per_hour:
                return (
                    False,
                    f"⏱️ 触发全账号级每小时发送总阀（{used_hour}/{per_hour}），已自动截断 {channel} 防风控。",
                )
            if consume:
                self._send_timestamps.append(now_m)
        return True, ""
