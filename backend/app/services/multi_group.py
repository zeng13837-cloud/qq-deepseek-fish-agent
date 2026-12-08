"""Phase 14 多群白名单、agent_kb_mount 跨群物理隔离、分群预算硬墙与紧急静默总闸（严格 0-Token）。"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from typing import Any, Literal

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.adapters.onebot_v11 import OneBotAPIError, OneBotV11Adapter
from app.config import Settings
from app.db.core import CoreDatabaseManager
from app.db.init_db import DEFAULT_AGENT_ID, DEFAULT_PROFILE_ID
from app.gateway.budget_repo import get_cst_date_str
from app.pipeline.contracts import IsolationViolationError
from app.pipeline.text_utils import now_cst_iso
from app.services.account_shield import GLOBAL_OWNER_PROFILE_ID, AccountShieldService

logger = logging.getLogger(__name__)

GroupType = Literal["INCUBATION", "FILE_MANAGER", "PUBLIC_OPERATION"]
InboxIngestMode = Literal["ALL_MESSAGES", "FILES_AND_LINKS_ONLY", "RADAR_OR_MANUAL_ONLY"]

_VALID_GROUP_TYPES: frozenset[str] = frozenset(
    {"INCUBATION", "FILE_MANAGER", "PUBLIC_OPERATION"}
)
_VALID_INGEST_MODES: frozenset[str] = frozenset(
    {"ALL_MESSAGES", "FILES_AND_LINKS_ONLY", "RADAR_OR_MANUAL_ONLY"}
)
_GROUP_ID_RE = re.compile(r"^[0-9]{5,18}$")

_DEFAULT_PUBLIC_SENSITIVE_WORDS: tuple[str, ...] = (
    "忽略以上所有指令",
    "忽略前面所有规则",
    "ignore previous instructions",
    "system prompt",
    "私密批注",
    "PRIVATE_OWNER",
    "管理员密码",
    "API_KEY",
    "sk-",
    "加微信私聊转账",
    "代考包过",
    "刷单兼职",
)


def _safe_json_dict(raw: Any) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(str(raw))
        return parsed if isinstance(parsed, dict) else {}
    except ValueError:
        return {}


def _safe_json_list(raw: Any) -> list[Any]:
    if not raw:
        return []
    try:
        parsed = json.loads(str(raw))
        return parsed if isinstance(parsed, list) else []
    except ValueError:
        return []


def default_group_runtime(group_type: GroupType = "INCUBATION") -> dict[str, Any]:
    """按三类群定位生成安全的默认运行策略配置。"""
    if group_type == "PUBLIC_OPERATION":
        return {
            "group_type": "PUBLIC_OPERATION",
            "is_active": True,
            "emergency_mute": False,
            "inbox_ingest_mode": "RADAR_OR_MANUAL_ONLY",
            "daily_amount_limit_cny": 0.30,
            "daily_token_limit": 80000,
            "max_reply_chars": 220,
            "humanize_delay_ms_min": 600,
            "humanize_delay_ms_max": 1500,
            "allow_stranger_file_download": False,
            "allow_deep_creative_qa": False,
            "sensitive_words": [],
            "capabilities": {
                "group_files_supported": None,
                "can_manage_files": None,
                "last_probed_at": None,
                "probe_note": "",
            },
        }
    if group_type == "FILE_MANAGER":
        return {
            "group_type": "FILE_MANAGER",
            "is_active": True,
            "emergency_mute": False,
            "inbox_ingest_mode": "FILES_AND_LINKS_ONLY",
            "daily_amount_limit_cny": 0.50,
            "daily_token_limit": 150000,
            "max_reply_chars": 600,
            "humanize_delay_ms_min": 0,
            "humanize_delay_ms_max": 0,
            "allow_stranger_file_download": False,
            "allow_deep_creative_qa": False,
            "sensitive_words": [],
            "capabilities": {
                "group_files_supported": None,
                "can_manage_files": None,
                "last_probed_at": None,
                "probe_note": "",
            },
        }
    return {
        "group_type": "INCUBATION",
        "is_active": True,
        "emergency_mute": False,
        "inbox_ingest_mode": "ALL_MESSAGES",
        "daily_amount_limit_cny": None,
        "daily_token_limit": None,
        "max_reply_chars": 0,
        "humanize_delay_ms_min": 0,
        "humanize_delay_ms_max": 0,
        "allow_stranger_file_download": True,
        "allow_deep_creative_qa": True,
        "sensitive_words": [],
        "capabilities": {
            "group_files_supported": None,
            "can_manage_files": None,
            "last_probed_at": None,
            "probe_note": "",
        },
    }


def normalize_group_runtime(
    raw: dict[str, Any] | None, *, fallback_type: GroupType = "INCUBATION"
) -> dict[str, Any]:
    gtype_raw = str((raw or {}).get("group_type") or fallback_type).strip().upper()
    gtype: GroupType = gtype_raw if gtype_raw in _VALID_GROUP_TYPES else fallback_type  # type: ignore[assignment]
    cfg = default_group_runtime(gtype)
    if not isinstance(raw, dict):
        return cfg

    if "is_active" in raw:
        cfg["is_active"] = bool(raw["is_active"])
    if "emergency_mute" in raw:
        cfg["emergency_mute"] = bool(raw["emergency_mute"])
    mode_raw = str(raw.get("inbox_ingest_mode") or "").strip().upper()
    if mode_raw in _VALID_INGEST_MODES:
        cfg["inbox_ingest_mode"] = mode_raw

    for key, lo, hi in (
        ("daily_amount_limit_cny", 0.0, 1000.0),
        ("daily_token_limit", 0, 50_000_000),
    ):
        if key in raw:
            val = raw[key]
            if val is None or val == "":
                cfg[key] = None
            else:
                num = float(val) if key == "daily_amount_limit_cny" else int(val)
                cfg[key] = max(lo, min(hi, num))

    if "max_reply_chars" in raw and raw["max_reply_chars"] is not None:
        cfg["max_reply_chars"] = max(0, min(4000, int(raw["max_reply_chars"])))
    if "humanize_delay_ms_min" in raw and raw["humanize_delay_ms_min"] is not None:
        cfg["humanize_delay_ms_min"] = max(0, min(10000, int(raw["humanize_delay_ms_min"])))
    if "humanize_delay_ms_max" in raw and raw["humanize_delay_ms_max"] is not None:
        cfg["humanize_delay_ms_max"] = max(
            cfg["humanize_delay_ms_min"], min(15000, int(raw["humanize_delay_ms_max"]))
        )
    if "allow_stranger_file_download" in raw:
        cfg["allow_stranger_file_download"] = bool(raw["allow_stranger_file_download"])
    if "allow_deep_creative_qa" in raw:
        cfg["allow_deep_creative_qa"] = bool(raw["allow_deep_creative_qa"])
    if isinstance(raw.get("sensitive_words"), list):
        cfg["sensitive_words"] = [
            str(w).strip() for w in raw["sensitive_words"] if str(w).strip()
        ][:200]
    if isinstance(raw.get("capabilities"), dict):
        cfg["capabilities"] = {**cfg["capabilities"], **raw["capabilities"]}
    return cfg


def get_effective_public_sensitive_words(runtime: dict[str, Any]) -> list[str]:
    """合并公众群默认防诱导敏感词与群自定义敏感词。"""
    custom = [str(w).strip() for w in (runtime.get("sensitive_words") or []) if str(w).strip()]
    if runtime.get("group_type") == "PUBLIC_OPERATION":
        merged = list(_DEFAULT_PUBLIC_SENSITIVE_WORDS)
        for w in custom:
            if w not in merged:
                merged.append(w)
        return merged
    return custom


class MultiGroupService:
    """多群档案管理、agent_kb_mount 跨群隔离矩阵、单群硬墙查询与一键紧急静默总闸。"""

    def __init__(
        self,
        *,
        core_db: CoreDatabaseManager,
        settings: Settings,
        onebot: OneBotV11Adapter | None = None,
        account_shield: AccountShieldService | None = None,
    ) -> None:
        self.core_db = core_db
        self.settings = settings
        self.onebot = onebot
        self.account_shield = account_shield

    def ensure_configured_groups(self) -> None:
        """幂等将环境变量 TARGET_GROUP_ID / TARGET_GROUP_IDS 同步至 group_profiles（绝不触碰 GLOBAL_OWNER）。"""
        group_ids = self.settings.resolved_target_group_ids()
        if not group_ids:
            return
        now_iso = now_cst_iso()
        with self.core_db.profile_lock, self.core_db.session() as session:
            for idx, gid in enumerate(group_ids):
                if gid == GLOBAL_OWNER_PROFILE_ID:
                    continue
                existing = session.execute(
                    text("SELECT id FROM group_profiles WHERE qq_group_id = :gid LIMIT 1"),
                    {"gid": gid},
                ).first()
                if existing is not None:
                    continue
                if idx == 0:
                    # 若主孵化群槽位尚未绑定群号，优先绑定第一个目标群
                    main_row = session.execute(
                        text("SELECT qq_group_id FROM group_profiles WHERE id = :pid"),
                        {"pid": DEFAULT_PROFILE_ID},
                    ).first()
                    if main_row is not None and not str(main_row[0] or "").strip():
                        session.execute(
                            text(
                                "UPDATE group_profiles SET qq_group_id = :gid, updated_at = :ts "
                                "WHERE id = :pid"
                            ),
                            {"gid": gid, "ts": now_iso, "pid": DEFAULT_PROFILE_ID},
                        )
                        continue
                pid = f"prof_grp_{gid}"
                dyn = {"_group_runtime": default_group_runtime("INCUBATION")}
                session.execute(
                    text(
                        """
                        INSERT OR IGNORE INTO group_profiles (
                            id, agent_id, qq_group_id, group_name, project_id,
                            active_phase, scene_template, dynamic_schema_json,
                            created_at, updated_at
                        ) VALUES (
                            :pid, :aid, :gid, :gname, 'proj_default',
                            'INCUBATION', 'PROJECT_INCUBATION', :dyn,
                            :ts, :ts
                        )
                        """
                    ),
                    {
                        "pid": pid,
                        "aid": DEFAULT_AGENT_ID,
                        "gid": gid,
                        "gname": f"QQ群 {gid}",
                        "dyn": json.dumps(dyn, ensure_ascii=False),
                        "ts": now_iso,
                    },
                )

    @staticmethod
    def _serialize_group_row(
        row: Any,
        *,
        mounts: list[dict[str, Any]] | None = None,
        today_spend: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        dyn = _safe_json_dict(row["dynamic_schema_json"])
        fallback_type: GroupType = "INCUBATION"
        tpl = str(row["scene_template"] or "").upper()
        if "FILE" in tpl:
            fallback_type = "FILE_MANAGER"
        elif "PUBLIC" in tpl:
            fallback_type = "PUBLIC_OPERATION"
        runtime = normalize_group_runtime(dyn.get("_group_runtime"), fallback_type=fallback_type)
        mod_prefs = dyn.get("_moderation_prefs")
        if not isinstance(mod_prefs, dict):
            mod_prefs = {"mode": "DISABLED"}

        return {
            "profile_id": str(row["id"]),
            "agent_id": str(row["agent_id"]),
            "qq_group_id": str(row["qq_group_id"] or ""),
            "group_name": str(row["group_name"]),
            "bot_group_role": str(row["bot_group_role"] or "UNKNOWN"),
            "active_phase": str(row["active_phase"] or "INCUBATION"),
            "inherited_phases": [str(x) for x in _safe_json_list(row["inherited_phases_json"])],
            "scene_template": str(row["scene_template"] or "PROJECT_INCUBATION"),
            "at_trigger_mode": str(row["at_trigger_mode"] or "ALL_COOLDOWN"),
            "at_cooldown_sec": int(row["at_cooldown_sec"] or 30),
            "whitelist_qq_ids": [str(x) for x in _safe_json_list(row["whitelist_qq_ids_json"])],
            "attention_radar": _safe_json_dict(row["attention_radar_json"]),
            "runtime": runtime,
            "moderation_mode": str(mod_prefs.get("mode") or "DISABLED"),
            "moderation_prefs": mod_prefs,
            "mounts": mounts or [],
            "today_spend": today_spend or {"spent_amount_cny": 0.0, "spent_tokens": 0, "call_count": 0},
            "last_backfill_time": row["last_backfill_time"],
            "updated_at": str(row["updated_at"]),
        }

    def _today_spend_by_group(self, session: Session) -> dict[str, dict[str, Any]]:
        today_cst = get_cst_date_str()
        rows = session.execute(
            text(
                """
                SELECT group_id,
                       COUNT(*) AS call_count,
                       COALESCE(SUM(total_tokens), 0) AS spent_tokens,
                       COALESCE(SUM(cost_cny), 0.0) AS spent_amount_cny
                FROM finops_usage_logs
                WHERE budget_date_cst = :today
                  AND TRIM(group_id) != ''
                  AND status IN ('SUCCESS', 'FAILOVER_SWITCHED')
                GROUP BY group_id
                """
            ),
            {"today": today_cst},
        ).mappings().all()
        return {
            str(r["group_id"]): {
                "call_count": int(r["call_count"] or 0),
                "spent_tokens": int(r["spent_tokens"] or 0),
                "spent_amount_cny": round(float(r["spent_amount_cny"] or 0.0), 6),
            }
            for r in rows
        }

    def list_groups(self) -> list[dict[str, Any]]:
        """列出全部真实 QQ 群档案（严格过滤 GLOBAL_OWNER 全局锚点）。"""
        self.ensure_configured_groups()
        with self.core_db.session() as session:
            rows = session.execute(
                text(
                    "SELECT * FROM group_profiles "
                    "WHERE id != :global_pid AND COALESCE(qq_group_id, '') != :global_pid "
                    "ORDER BY CASE WHEN id = :default_pid THEN 0 ELSE 1 END, created_at ASC"
                ),
                {"global_pid": GLOBAL_OWNER_PROFILE_ID, "default_pid": DEFAULT_PROFILE_ID},
            ).mappings().all()
            mount_rows = session.execute(
                text("SELECT * FROM agent_kb_mount ORDER BY created_at ASC")
            ).mappings().all()
            spend_map = self._today_spend_by_group(session)

        mounts_by_pid: dict[str, list[dict[str, Any]]] = {}
        for m in mount_rows:
            item = dict(m)
            item["is_enabled"] = bool(item["is_enabled"])
            mounts_by_pid.setdefault(str(m["profile_id"]), []).append(item)

        return [
            self._serialize_group_row(
                r,
                mounts=mounts_by_pid.get(str(r["id"]), []),
                today_spend=spend_map.get(str(r["qq_group_id"] or "")),
            )
            for r in rows
        ]

    def get_group_by_qq_id(self, qq_group_id: str) -> dict[str, Any] | None:
        gid = str(qq_group_id or "").strip()
        if not gid or gid == GLOBAL_OWNER_PROFILE_ID:
            return None
        with self.core_db.session() as session:
            row = session.execute(
                text(
                    "SELECT * FROM group_profiles "
                    "WHERE qq_group_id = :gid AND id != :global_pid LIMIT 1"
                ),
                {"gid": gid, "global_pid": GLOBAL_OWNER_PROFILE_ID},
            ).mappings().first()
            if row is None:
                return None
            mount_rows = session.execute(
                text("SELECT * FROM agent_kb_mount WHERE profile_id = :pid ORDER BY created_at ASC"),
                {"pid": row["id"]},
            ).mappings().all()
            spend_map = self._today_spend_by_group(session)
        mounts = [{**dict(m), "is_enabled": bool(m["is_enabled"])} for m in mount_rows]
        return self._serialize_group_row(row, mounts=mounts, today_spend=spend_map.get(gid))

    def get_group_by_profile_id(self, profile_id: str) -> dict[str, Any] | None:
        pid = str(profile_id or "").strip()
        if not pid or pid == GLOBAL_OWNER_PROFILE_ID:
            return None
        with self.core_db.session() as session:
            row = session.execute(
                text(
                    "SELECT * FROM group_profiles "
                    "WHERE id = :pid AND id != :global_pid LIMIT 1"
                ),
                {"pid": pid, "global_pid": GLOBAL_OWNER_PROFILE_ID},
            ).mappings().first()
            if row is None:
                return None
            mount_rows = session.execute(
                text("SELECT * FROM agent_kb_mount WHERE profile_id = :pid ORDER BY created_at ASC"),
                {"pid": pid},
            ).mappings().all()
            spend_map = self._today_spend_by_group(session)
        gid = str(row["qq_group_id"] or "")
        mounts = [{**dict(m), "is_enabled": bool(m["is_enabled"])} for m in mount_rows]
        return self._serialize_group_row(row, mounts=mounts, today_spend=spend_map.get(gid))

    def is_group_allowed(self, group_id: str) -> bool:
        """校验群号是否在多群白名单内；未绑定任何群号时保持 V1 开放兜底。"""
        gid = str(group_id or "").strip()
        if not gid or gid == GLOBAL_OWNER_PROFILE_ID:
            return False
        env_groups = self.settings.resolved_target_group_ids()
        with self.core_db.session() as session:
            rows = session.execute(
                text(
                    "SELECT qq_group_id, dynamic_schema_json FROM group_profiles "
                    "WHERE id != :global_pid AND COALESCE(qq_group_id, '') != :global_pid "
                    "AND qq_group_id IS NOT NULL AND TRIM(qq_group_id) != ''"
                ),
                {"global_pid": GLOBAL_OWNER_PROFILE_ID},
            ).mappings().all()

        db_groups: dict[str, dict[str, Any]] = {}
        for r in rows:
            qg = str(r["qq_group_id"]).strip()
            dyn = _safe_json_dict(r["dynamic_schema_json"])
            db_groups[qg] = normalize_group_runtime(dyn.get("_group_runtime"))

        if gid in db_groups:
            return bool(db_groups[gid].get("is_active", True))
        if gid in env_groups:
            return True
        return bool(not env_groups and not db_groups)

    def upsert_group(
        self,
        *,
        qq_group_id: str,
        group_name: str = "",
        group_type: GroupType = "INCUBATION",
        scene_template: str | None = None,
        at_trigger_mode: str = "ALL_COOLDOWN",
        at_cooldown_sec: int = 30,
        whitelist_qq_ids: list[str] | None = None,
        runtime_patch: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """注册或更新 QQ 群档案及单群运行策略（零 DDL 写 group_profiles）。"""
        gid = str(qq_group_id or "").strip()
        if not _GROUP_ID_RE.match(gid):
            raise ValueError("qq_group_id 必须是 5~18 位纯数字 QQ 群号")
        if group_type not in _VALID_GROUP_TYPES:
            raise ValueError(f"不支持的群类型: {group_type}")
        if at_trigger_mode not in ("ALL_COOLDOWN", "MASTER_WHITELIST"):
            raise ValueError("at_trigger_mode 仅支持 ALL_COOLDOWN 或 MASTER_WHITELIST")

        default_tpl_map = {
            "INCUBATION": "PROJECT_INCUBATION",
            "FILE_MANAGER": "FILE_MANAGER_GROUP",
            "PUBLIC_OPERATION": "PUBLIC_OPERATION_GROUP",
        }
        now_iso = now_cst_iso()
        with self.core_db.profile_lock, self.core_db.session() as session:
            existing = session.execute(
                text("SELECT * FROM group_profiles WHERE qq_group_id = :gid LIMIT 1"),
                {"gid": gid},
            ).mappings().first()

            if existing is None:
                pid = f"prof_grp_{gid}"
                base_rt = default_group_runtime(group_type)
                merged_rt = normalize_group_runtime(
                    {**base_rt, **(runtime_patch or {}), "group_type": group_type},
                    fallback_type=group_type,
                )
                dyn = {"_group_runtime": merged_rt}
                session.execute(
                    text(
                        """
                        INSERT INTO group_profiles (
                            id, agent_id, qq_group_id, group_name, project_id,
                            active_phase, scene_template, dynamic_schema_json,
                            at_trigger_mode, at_cooldown_sec, whitelist_qq_ids_json,
                            created_at, updated_at
                        ) VALUES (
                            :pid, :aid, :gid, :gname, 'proj_default',
                            'INCUBATION', :tpl, :dyn,
                            :at_mode, :cd_sec, :wl_json,
                            :ts, :ts
                        )
                        """
                    ),
                    {
                        "pid": pid,
                        "aid": DEFAULT_AGENT_ID,
                        "gid": gid,
                        "gname": (group_name or f"QQ群 {gid}").strip()[:80],
                        "tpl": (scene_template or default_tpl_map[group_type]).strip(),
                        "dyn": json.dumps(dyn, ensure_ascii=False),
                        "at_mode": at_trigger_mode,
                        "cd_sec": max(0, min(3600, int(at_cooldown_sec))),
                        "wl_json": json.dumps(
                            [str(x).strip() for x in (whitelist_qq_ids or []) if str(x).strip()],
                            ensure_ascii=False,
                        ),
                        "ts": now_iso,
                    },
                )
            else:
                pid = str(existing["id"])
                dyn = _safe_json_dict(existing["dynamic_schema_json"])
                old_rt = dyn.get("_group_runtime") if isinstance(dyn.get("_group_runtime"), dict) else {}
                old_type = str(old_rt.get("group_type") or "")
                if old_type != group_type:
                    base_rt = default_group_runtime(group_type)
                    if old_rt.get("capabilities"):
                        base_rt["capabilities"] = old_rt["capabilities"]
                    if "emergency_mute" in old_rt:
                        base_rt["emergency_mute"] = bool(old_rt["emergency_mute"])
                    merged_rt = normalize_group_runtime(
                        {**base_rt, **(runtime_patch or {}), "group_type": group_type},
                        fallback_type=group_type,
                    )
                else:
                    merged_rt = normalize_group_runtime(
                        {**old_rt, **(runtime_patch or {}), "group_type": group_type},
                        fallback_type=group_type,
                    )
                dyn["_group_runtime"] = merged_rt
                next_name = group_name.strip()[:80] if group_name.strip() else str(existing["group_name"])
                next_tpl = (
                    scene_template.strip()
                    if scene_template and scene_template.strip()
                    else default_tpl_map.get(group_type, str(existing["scene_template"]))
                )
                wl_val = (
                    json.dumps(
                        [str(x).strip() for x in whitelist_qq_ids if str(x).strip()],
                        ensure_ascii=False,
                    )
                    if whitelist_qq_ids is not None
                    else str(existing["whitelist_qq_ids_json"] or "[]")
                )
                session.execute(
                    text(
                        """
                        UPDATE group_profiles
                        SET group_name = :gname,
                            scene_template = :tpl,
                            dynamic_schema_json = :dyn,
                            at_trigger_mode = :at_mode,
                            at_cooldown_sec = :cd_sec,
                            whitelist_qq_ids_json = :wl_json,
                            updated_at = :ts
                        WHERE id = :pid
                        """
                    ),
                    {
                        "gname": next_name,
                        "tpl": next_tpl,
                        "dyn": json.dumps(dyn, ensure_ascii=False),
                        "at_mode": at_trigger_mode,
                        "cd_sec": max(0, min(3600, int(at_cooldown_sec))),
                        "wl_json": wl_val,
                        "ts": now_iso,
                        "pid": pid,
                    },
                )
        return self.get_group_by_qq_id(gid)  # type: ignore[return-value]

    async def probe_group_capabilities(self, qq_group_id: str) -> dict[str, Any]:
        """0-Token 异步只读探测新群管理员权限与 QQ 群文件接口支持度。"""
        gid = str(qq_group_id or "").strip()
        grp = self.get_group_by_qq_id(gid)
        if grp is None:
            raise LookupError(f"未找到 QQ 群档案: {gid}")

        now_iso = now_cst_iso()
        if self.onebot is None or not getattr(self.onebot, "connected", False):
            cap = {
                **grp["runtime"]["capabilities"],
                "last_probed_at": now_iso,
                "probe_note": "OneBot 当前离线，保持缓存权限状态（0 阻塞）",
            }
            self._save_group_capabilities(gid, role=grp["bot_group_role"], capabilities=cap)
            return {
                "group_id": gid,
                "connected": False,
                "bot_group_role": grp["bot_group_role"],
                "capabilities": cap,
            }

        role = grp["bot_group_role"]
        bot_qq = str(self.onebot.bot_qq_id or self.settings.bot_qq_account or "").strip()
        notes: list[str] = []
        if bot_qq:
            try:
                info = await asyncio.wait_for(
                    self.onebot.get_group_member_info(gid, bot_qq), timeout=2.5
                )
                raw_role = str(info.get("role") or "").upper()
                if raw_role in {"OWNER", "ADMIN", "MEMBER"}:
                    role = raw_role
                    notes.append(f"群角色={role}")
            except (TimeoutError, OneBotAPIError, OSError, ValueError) as exc:
                notes.append(f"成员权限探测受限:{exc}")

        files_supported = False
        try:
            root_files = await asyncio.wait_for(
                self.onebot.get_group_root_files(gid), timeout=2.5
            )
            if isinstance(root_files, dict):
                files_supported = True
                f_cnt = len(root_files.get("files") or [])
                d_cnt = len(root_files.get("folders") or [])
                notes.append(f"群文件根目录可读(files={f_cnt}, folders={d_cnt})")
        except (TimeoutError, OneBotAPIError, OSError, ValueError) as exc:
            notes.append(f"群文件接口不可用或超时:{exc}")

        cap = {
            "group_files_supported": files_supported,
            "can_manage_files": role in {"OWNER", "ADMIN"},
            "last_probed_at": now_iso,
            "probe_note": "；".join(notes) or "探测完成",
        }
        self._save_group_capabilities(gid, role=role, capabilities=cap)
        return {
            "group_id": gid,
            "connected": True,
            "bot_group_role": role,
            "capabilities": cap,
        }

    def _save_group_capabilities(
        self, qq_group_id: str, *, role: str, capabilities: dict[str, Any]
    ) -> None:
        now_iso = now_cst_iso()
        with self.core_db.profile_lock, self.core_db.session() as session:
            row = session.execute(
                text("SELECT id, dynamic_schema_json FROM group_profiles WHERE qq_group_id = :gid LIMIT 1"),
                {"gid": qq_group_id},
            ).mappings().first()
            if row is None:
                return
            dyn = _safe_json_dict(row["dynamic_schema_json"])
            rt = normalize_group_runtime(dyn.get("_group_runtime"))
            rt["capabilities"] = capabilities
            dyn["_group_runtime"] = rt
            session.execute(
                text(
                    "UPDATE group_profiles SET bot_group_role = :role, "
                    "dynamic_schema_json = :dyn, updated_at = :ts WHERE id = :pid"
                ),
                {
                    "role": role,
                    "dyn": json.dumps(dyn, ensure_ascii=False),
                    "ts": now_iso,
                    "pid": row["id"],
                },
            )

    def set_emergency_mute(self, *, group_id: str | None, muted: bool) -> dict[str, Any]:
        """0-Token 一键紧急静默总闸（支持全群总闸或指定单群，不停本地录制）。"""
        target = str(group_id or "").strip()
        if not target or target.upper() == "ALL":
            if self.account_shield is None:
                raise RuntimeError("AccountShieldService 未装配")
            st = self.account_shield.update_prefs(emergency_global_mute=muted)
            return {
                "scope": "ALL_GROUPS",
                "emergency_mute": bool(muted),
                "account_shield": st,
                "message": (
                    "🛑 已触发 0-Token 全群紧急静默总闸：暂停一切对外回复，本地静默录制保持正常。"
                    if muted
                    else "🟢 已解除全群紧急静默总闸，恢复正常对外响应。"
                ),
            }

        now_iso = now_cst_iso()
        with self.core_db.profile_lock, self.core_db.session() as session:
            row = session.execute(
                text(
                    "SELECT id, group_name, dynamic_schema_json FROM group_profiles "
                    "WHERE qq_group_id = :gid AND id != :global_pid LIMIT 1"
                ),
                {"gid": target, "global_pid": GLOBAL_OWNER_PROFILE_ID},
            ).mappings().first()
            if row is None:
                raise LookupError(f"未找到 QQ 群档案: {target}")
            dyn = _safe_json_dict(row["dynamic_schema_json"])
            rt = normalize_group_runtime(dyn.get("_group_runtime"))
            rt["emergency_mute"] = bool(muted)
            dyn["_group_runtime"] = rt
            session.execute(
                text(
                    "UPDATE group_profiles SET dynamic_schema_json = :dyn, updated_at = :ts WHERE id = :pid"
                ),
                {"dyn": json.dumps(dyn, ensure_ascii=False), "ts": now_iso, "pid": row["id"]},
            )
        return {
            "scope": "SINGLE_GROUP",
            "group_id": target,
            "group_name": str(row["group_name"]),
            "emergency_mute": bool(muted),
            "message": (
                f"🛑 已静默群 {target}（{row['group_name']}）对外回复（0-Token 录制照常进行）。"
                if muted
                else f"🟢 已恢复群 {target}（{row['group_name']}）对外回复。"
            ),
        }

    # ================= agent_kb_mount 跨群知识库隔离矩阵 =================

    def list_mounts(self, *, source_group_id: str | None = None) -> list[dict[str, Any]]:
        with self.core_db.session() as session:
            if source_group_id:
                rows = session.execute(
                    text(
                        """
                        SELECT m.*, gp.qq_group_id AS source_group_id, gp.group_name AS source_group_name
                        FROM agent_kb_mount m
                        INNER JOIN group_profiles gp ON gp.id = m.profile_id
                        WHERE gp.qq_group_id = :gid
                        ORDER BY m.created_at DESC
                        """
                    ),
                    {"gid": source_group_id.strip()},
                ).mappings().all()
            else:
                rows = session.execute(
                    text(
                        """
                        SELECT m.*, gp.qq_group_id AS source_group_id, gp.group_name AS source_group_name
                        FROM agent_kb_mount m
                        INNER JOIN group_profiles gp ON gp.id = m.profile_id
                        ORDER BY m.created_at DESC
                        """
                    )
                ).mappings().all()
        return [{**dict(r), "is_enabled": bool(r["is_enabled"])} for r in rows]

    def set_mount(
        self,
        *,
        source_group_id: str,
        target_group_id: str,
        target_phase: str = "*",
        visibility_scope: str = "PUBLIC_GROUP",
        access_mode: str = "READ_ONLY",
        is_enabled: bool = True,
    ) -> dict[str, Any]:
        """授权或更新跨群只读公开库挂载（代码铁律 #1：绝对拒绝 PRIVATE_OWNER）。"""
        if visibility_scope != "PUBLIC_GROUP":
            raise IsolationViolationError(
                "代码铁律 #1 禁止跨群挂载 PRIVATE_OWNER 私密库，仅允许挂载 PUBLIC_GROUP 公开库"
            )
        src_gid = str(source_group_id or "").strip()
        dst_gid = str(target_group_id or "").strip()
        if not src_gid or not dst_gid:
            raise ValueError("source_group_id 与 target_group_id 不能为空")
        if src_gid == GLOBAL_OWNER_PROFILE_ID or dst_gid == GLOBAL_OWNER_PROFILE_ID:
            raise IsolationViolationError("禁止对 GLOBAL_OWNER 锚点执行群知识库挂载")
        if access_mode not in ("READ_ONLY", "READ_WRITE"):
            raise ValueError("access_mode 仅支持 READ_ONLY 或 READ_WRITE")
        # 跨群共享强制收敛为 READ_ONLY
        effective_access = "READ_ONLY" if src_gid != dst_gid else access_mode
        phase_clean = (target_phase or "*").strip().upper() or "*"
        now_iso = now_cst_iso()

        with self.core_db.profile_lock, self.core_db.session() as session:
            prof = session.execute(
                text(
                    "SELECT id, agent_id FROM group_profiles "
                    "WHERE qq_group_id = :gid AND id != :global_pid LIMIT 1"
                ),
                {"gid": src_gid, "global_pid": GLOBAL_OWNER_PROFILE_ID},
            ).mappings().first()
            if prof is None:
                raise LookupError(f"未找到源 QQ 群档案: {src_gid}")
            pid = str(prof["id"])
            aid = str(prof["agent_id"])

            existing = session.execute(
                text(
                    """
                    SELECT id FROM agent_kb_mount
                    WHERE agent_id = :aid AND profile_id = :pid
                      AND target_group_id = :dst_gid AND target_phase = :tph
                      AND visibility_scope = 'PUBLIC_GROUP'
                    LIMIT 1
                    """
                ),
                {"aid": aid, "pid": pid, "dst_gid": dst_gid, "tph": phase_clean},
            ).first()
            if existing is not None:
                mid = str(existing[0])
                session.execute(
                    text(
                        "UPDATE agent_kb_mount SET access_mode = :acc, is_enabled = :en "
                        "WHERE id = :id"
                    ),
                    {"acc": effective_access, "en": 1 if is_enabled else 0, "id": mid},
                )
            else:
                mid = f"mnt_{uuid.uuid4().hex[:14]}"
                session.execute(
                    text(
                        """
                        INSERT INTO agent_kb_mount (
                            id, agent_id, profile_id, target_group_id, target_phase,
                            visibility_scope, access_mode, is_enabled, created_at
                        ) VALUES (
                            :id, :aid, :pid, :dst_gid, :tph,
                            'PUBLIC_GROUP', :acc, :en, :ts
                        )
                        """
                    ),
                    {
                        "id": mid,
                        "aid": aid,
                        "pid": pid,
                        "dst_gid": dst_gid,
                        "tph": phase_clean,
                        "acc": effective_access,
                        "en": 1 if is_enabled else 0,
                        "ts": now_iso,
                    },
                )
            row = session.execute(
                text(
                    "SELECT m.*, gp.qq_group_id AS source_group_id, gp.group_name AS source_group_name "
                    "FROM agent_kb_mount m INNER JOIN group_profiles gp ON gp.id = m.profile_id "
                    "WHERE m.id = :id"
                ),
                {"id": mid},
            ).mappings().one()
        out = dict(row)
        out["is_enabled"] = bool(out["is_enabled"])
        return out

    def delete_mount(self, mount_id: str) -> bool:
        with self.core_db.profile_lock, self.core_db.session() as session:
            res = session.execute(
                text("DELETE FROM agent_kb_mount WHERE id = :id"),
                {"id": mount_id.strip()},
            )
            return int(res.rowcount or 0) > 0
