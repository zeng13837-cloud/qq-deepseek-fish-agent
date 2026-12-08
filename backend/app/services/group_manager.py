"""Phase 5 群管助手服务：6 类标准动作、5 分钟 #Txx 确认工单、人工兜底与待办台账。"""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta
from typing import Any, Literal

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.adapters.onebot_v11 import OneBotAPIError, OneBotV11Adapter
from app.config import Settings
from app.db.core import CoreDatabaseManager
from app.db.init_db import DEFAULT_AGENT_ID, DEFAULT_PROFILE_ID
from app.gateway.finops_breaker import BudgetTrippedError, FinOpsGateway, ProviderUnavailableError
from app.pipeline.text_utils import now_cst, now_cst_iso
from app.services.account_shield import AccountShieldService

ActionType = Literal[
    "SET_ESSENCE",
    "PUBLISH_ANNOUNCEMENT",
    "GROUP_INTRO_DRAFT",
    "EXPORT_CONSENSUS_DOC",
    "ORGANIZE_GROUP_FILES",
    "DELETE_GROUP_FILE",
]
ProposalStatus = Literal[
    "DRAFT",
    "PENDING_CONFIRM",
    "EXECUTED",
    "FALLBACK_MANUAL",
    "EXPIRED",
    "CANCELLED",
]
TriggerSource = Literal["MANUAL", "SCHEDULED_P1", "MASTER_CMD"]
TodoStatus = Literal["DRAFT", "IN_PROGRESS", "DONE", "CANCELLED"]

ALLOWED_ACTIONS: frozenset[str] = frozenset(
    {
        "SET_ESSENCE",
        "PUBLISH_ANNOUNCEMENT",
        "GROUP_INTRO_DRAFT",
        "EXPORT_CONSENSUS_DOC",
        "ORGANIZE_GROUP_FILES",
        "DELETE_GROUP_FILE",
    }
)
TICKET_TTL_MINUTES = 5

ACTION_LABELS: dict[str, str] = {
    "SET_ESSENCE": "设为群精华",
    "PUBLISH_ANNOUNCEMENT": "发布群公告",
    "GROUP_INTRO_DRAFT": "生成群简介/定位草案",
    "EXPORT_CONSENSUS_DOC": "导出阶段共识文档",
    "ORGANIZE_GROUP_FILES": "整理群文件目录",
    "DELETE_GROUP_FILE": "删除群文件",
}


class MasterPermissionError(PermissionError):
    """非主人用户尝试执行群管写操作或工单确认时抛出。"""


class GroupManagerService:
    """管理 6 类群管工单（5 分钟原子锁 + FALLBACK_MANUAL）与群待办全生命周期。"""

    def __init__(
        self,
        *,
        core_db: CoreDatabaseManager,
        settings: Settings,
        onebot_adapter: OneBotV11Adapter | None = None,
        finops_gateway: FinOpsGateway | None = None,
        account_shield: AccountShieldService | None = None,
    ) -> None:
        self.core_db = core_db
        self.settings = settings
        self.onebot_adapter = onebot_adapter
        self.finops_gateway = finops_gateway
        self.account_shield = account_shield
        self._db_lock = threading.RLock()
        self._ticket_async_locks: dict[str, asyncio.Lock] = {}

    def _get_ticket_lock(self, ticket_id: str) -> asyncio.Lock:
        lock = self._ticket_async_locks.get(ticket_id)
        if lock is None:
            lock = asyncio.Lock()
            self._ticket_async_locks[ticket_id] = lock
        return lock

    def is_master_qq(self, qq_id: str) -> bool:
        master = str(self.settings.master_qq_id or "").strip()
        return bool(master and str(qq_id).strip() == master)

    def assert_master(self, *, actor_is_master: bool) -> None:
        if not actor_is_master:
            raise MasterPermissionError("⛔ 权限不足：仅主人本人可执行群管写入或确认 #Txx 工单。")

    def list_known_groups(self) -> list[str]:
        """探测系统内已知活跃群号，用于私聊未指明群号时的多群防误操作澄清（过滤 GLOBAL_OWNER）。"""
        groups: list[str] = []
        for gid in self.settings.resolved_target_group_ids():
            if gid and gid != "GLOBAL_OWNER" and gid not in groups:
                groups.append(gid)
        with self.core_db.session() as session:
            prof_rows = session.execute(
                text(
                    "SELECT qq_group_id FROM group_profiles "
                    "WHERE id != 'GLOBAL_OWNER' AND COALESCE(qq_group_id, '') != 'GLOBAL_OWNER' "
                    "AND qq_group_id IS NOT NULL AND TRIM(qq_group_id) != ''"
                )
            ).scalars().all()
            for gid in prof_rows:
                g = str(gid).strip()
                if g and g not in groups:
                    groups.append(g)
            for tbl in ("raw_messages", "group_action_proposals", "todos"):
                rows = session.execute(
                    text(
                        f"SELECT DISTINCT group_id FROM {tbl} "
                        "WHERE group_id IS NOT NULL AND TRIM(group_id) != '' AND group_id != 'GLOBAL_OWNER'"
                    )
                ).scalars().all()
                for gid in rows:
                    g = str(gid).strip()
                    if g and g not in groups:
                        groups.append(g)
        return groups

    def resolve_target_group(self, requested_group_id: str) -> tuple[str | None, list[str]]:
        """解析目标群号：单群自动命中，多群未指明时返回候选列表请求主人澄清。"""
        explicit = str(requested_group_id or "").strip()
        if explicit:
            return explicit, [explicit]
        known = self.list_known_groups()
        if len(known) == 1:
            return known[0], known
        if not known:
            return None, []
        return None, known

    @staticmethod
    def _build_fallback_manual_text(
        action_type: ActionType,
        group_id: str,
        payload: dict[str, Any],
    ) -> str:
        if action_type == "SET_ESSENCE":
            mid = payload.get("message_id") or "<目标消息ID>"
            return f"请管理员在 QQ 群 [{group_id}] 中找到消息 ID `{mid}`，长按/右键选择「设为精华」。"
        if action_type == "PUBLISH_ANNOUNCEMENT":
            content = str(payload.get("content", "")).strip() or "（公告正文为空）"
            return f"请复制以下正文至 QQ 群 [{group_id}]「群公告」手动发布：\n\n{content}"
        if action_type == "GROUP_INTRO_DRAFT":
            draft = str(payload.get("draft_text", "")).strip() or "（草案暂未生成）"
            return f"请审阅以下群简介草案后，手动粘贴至 QQ 群 [{group_id}]「群介绍」：\n\n{draft}"
        if action_type == "EXPORT_CONSENSUS_DOC":
            return f"请在 Web 后台「待审箱 -> 群管工单流水」复制导出的共识 Markdown 文档（群 {group_id}）。"
        if action_type == "ORGANIZE_GROUP_FILES":
            folder = str(payload.get("folder_name", "阶段共识资料"))
            return f"请在 QQ 群 [{group_id}] 群文件管理中手动创建目录「{folder}」并归档相关文件。"
        file_desc = payload.get("file_name") or payload.get("file_id") or "<目标文件>"
        return f"请在 QQ 群 [{group_id}] 群文件中核实并手动删除目标文件：{file_desc}。"

    def _next_confirm_code(self, session: Any, *, agent_id: str) -> str:
        existing_codes = session.execute(
            text("SELECT confirm_code FROM group_action_proposals WHERE agent_id = :aid"),
            {"aid": agent_id},
        ).scalars().all()
        max_num = 0
        for code in existing_codes:
            raw = str(code or "").strip().lstrip("#")
            if raw.upper().startswith("T") and raw[1:].isdigit():
                max_num = max(max_num, int(raw[1:]))
        return f"#T{max_num + 1:02d}"

    def expire_stale_proposals(
        self,
        *,
        now_dt: datetime | None = None,
        agent_id: str = DEFAULT_AGENT_ID,
    ) -> int:
        """将超过 5 分钟有效期仍处于 PENDING_CONFIRM 的工单自动标为 EXPIRED。"""
        now_iso = (now_dt or now_cst()).isoformat(timespec="milliseconds")
        with self._db_lock, self.core_db.session() as session:
            res = session.execute(
                text(
                    """
                    UPDATE group_action_proposals
                    SET status = 'EXPIRED',
                        execution_result = COALESCE(NULLIF(execution_result, ''), '超过 5 分钟确认有效期已自动失效')
                    WHERE agent_id = :aid
                      AND status = 'PENDING_CONFIRM'
                      AND expires_at < :now_iso
                    """
                ),
                {"aid": agent_id, "now_iso": now_iso},
            )
            return int(res.rowcount or 0)

    def create_proposal(
        self,
        *,
        action_type: ActionType,
        group_id: str,
        payload: dict[str, Any] | None = None,
        trigger_source: TriggerSource = "MASTER_CMD",
        actor_is_master: bool = True,
        ttl_minutes: int = TICKET_TTL_MINUTES,
        now_dt: datetime | None = None,
        agent_id: str = DEFAULT_AGENT_ID,
        profile_id: str = DEFAULT_PROFILE_ID,
    ) -> dict[str, Any]:
        """创建带 5 分钟有效期 #Txx 确认工单（写入 PENDING_CONFIRM）。"""
        self.assert_master(actor_is_master=actor_is_master)
        if action_type not in ALLOWED_ACTIONS:
            raise ValueError(f"不支持的群管动作类型: {action_type}")
        gid = str(group_id).strip()
        if not gid:
            raise ValueError("创建群管工单时必须明确 target group_id")

        current_dt = now_dt or now_cst()
        created_iso = current_dt.isoformat(timespec="milliseconds")
        expires_iso = (current_dt + timedelta(minutes=max(1, int(ttl_minutes)))).isoformat(
            timespec="milliseconds"
        )
        payload_dict = dict(payload or {})
        payload_dict.setdefault(
            "fallback_manual_text",
            self._build_fallback_manual_text(action_type, gid, payload_dict),
        )
        ticket_id = f"prop_{uuid.uuid4().hex[:16]}"

        with self._db_lock, self.core_db.session() as session:
            resolved_pid = profile_id
            if gid != "GLOBAL_OWNER":
                grp_row = session.execute(
                    text(
                        "SELECT id FROM group_profiles "
                        "WHERE qq_group_id = :gid AND id != 'GLOBAL_OWNER' LIMIT 1"
                    ),
                    {"gid": gid},
                ).first()
                if grp_row is not None:
                    resolved_pid = str(grp_row[0])
            code = self._next_confirm_code(session, agent_id=agent_id)
            session.execute(
                text(
                    """
                    INSERT INTO group_action_proposals (
                        id, agent_id, profile_id, group_id, action_type, confirm_code,
                        payload_json, trigger_source, status, expires_at, created_at
                    ) VALUES (
                        :id, :aid, :pid, :gid, :atype, :code,
                        :payload, :tsrc, 'PENDING_CONFIRM', :exp, :now
                    )
                    """
                ),
                {
                    "id": ticket_id,
                    "aid": agent_id,
                    "pid": resolved_pid,
                    "gid": gid,
                    "atype": action_type,
                    "code": code,
                    "payload": json.dumps(payload_dict, ensure_ascii=False),
                    "tsrc": trigger_source,
                    "exp": expires_iso,
                    "now": created_iso,
                },
            )
            row = session.execute(
                text("SELECT * FROM group_action_proposals WHERE id = :id"),
                {"id": ticket_id},
            ).mappings().first()
        return self._serialize_proposal(row)

    @staticmethod
    def _serialize_proposal(row: Any) -> dict[str, Any]:
        item = dict(row)
        try:
            payload = json.loads(item.pop("payload_json") or "{}")
        except ValueError:
            payload = {}
        item["payload"] = payload
        t_kind = str(payload.get("ticket_kind") or "GROUP_OPS")
        item["ticket_kind"] = t_kind
        if t_kind == "MODERATION":
            item["action_label"] = f"硬风控处置:{payload.get('mod_action', 'MOD')}"
        else:
            item["action_label"] = ACTION_LABELS.get(str(item["action_type"]), str(item["action_type"]))
        return item

    def _find_proposal(self, session: Any, ticket_ref: str) -> Any:
        cleaned = ticket_ref.strip()
        if cleaned.lower().startswith("t") and cleaned[1:].isdigit():
            digits = cleaned[1:]
            cleaned = f"#T{digits.zfill(2)}"
        elif cleaned.lower().startswith("#t") and cleaned[2:].isdigit():
            digits = cleaned[2:]
            cleaned = f"#T{digits.zfill(2)}"

        row = session.execute(
            text(
                "SELECT * FROM group_action_proposals "
                "WHERE id = :ref OR confirm_code = :ref "
                "ORDER BY created_at DESC LIMIT 1"
            ),
            {"ref": cleaned},
        ).mappings().first()
        return row

    def list_proposals(
        self,
        *,
        group_id: str | None = None,
        status: ProposalStatus | None = None,
        limit: int = 50,
        offset: int = 0,
        agent_id: str = DEFAULT_AGENT_ID,
    ) -> dict[str, Any]:
        self.expire_stale_proposals(agent_id=agent_id)
        conditions = ["agent_id = :aid"]
        params: dict[str, Any] = {"aid": agent_id, "lim": limit, "off": offset}
        if group_id:
            conditions.append("group_id = :gid")
            params["gid"] = group_id
        if status:
            conditions.append("status = :st")
            params["st"] = status
        where_sql = " AND ".join(conditions)

        with self.core_db.session() as session:
            total = int(
                session.execute(
                    text(f"SELECT COUNT(*) FROM group_action_proposals WHERE {where_sql}"),
                    params,
                ).scalar_one()
                or 0
            )
            rows = session.execute(
                text(
                    f"SELECT * FROM group_action_proposals WHERE {where_sql} "
                    "ORDER BY created_at DESC LIMIT :lim OFFSET :off"
                ),
                params,
            ).mappings().all()
        return {"items": [self._serialize_proposal(r) for r in rows], "total": total}

    def activate_draft_proposal(
        self,
        ticket_ref: str,
        *,
        actor_is_master: bool = True,
        ttl_minutes: int = TICKET_TTL_MINUTES,
        now_dt: datetime | None = None,
    ) -> dict[str, Any]:
        """将定时生成的 DRAFT 群务提案激活为 5 分钟有效期 #Txx 确认工单。"""
        self.assert_master(actor_is_master=actor_is_master)
        current_dt = now_dt or now_cst()
        expires_iso = (current_dt + timedelta(minutes=max(1, int(ttl_minutes)))).isoformat(
            timespec="milliseconds"
        )
        with self._db_lock, self.core_db.session() as session:
            row = session.execute(
                text("SELECT * FROM group_action_proposals WHERE id = :id"),
                {"id": ticket_ref.strip()},
            ).mappings().first()
            if row is None:
                raise LookupError(f"未找到群务提案 {ticket_ref}")
            if str(row["status"]) != "DRAFT":
                raise ValueError(
                    f"提案 {row['id']} 当前状态为 {row['status']}，仅 DRAFT 草案可激活确认工单"
                )
            code = self._next_confirm_code(session, agent_id=str(row["agent_id"]))
            upd = session.execute(
                text(
                    """
                    UPDATE group_action_proposals
                    SET status = 'PENDING_CONFIRM',
                        confirm_code = :code,
                        expires_at = :exp
                    WHERE id = :id AND status = 'DRAFT'
                    """
                ),
                {"code": code, "exp": expires_iso, "id": row["id"]},
            )
            if int(upd.rowcount or 0) == 0:
                raise ValueError("该 DRAFT 草案已被并发修改")
            updated = session.execute(
                text("SELECT * FROM group_action_proposals WHERE id = :id"),
                {"id": row["id"]},
            ).mappings().first()
        return {
            "activated": True,
            "message": f"🎫 已激活确认工单 {code}（5 分钟内有效），请在群/私聊发送 `/确认 {code}` 或点此确认执行。",
            "proposal": self._serialize_proposal(updated),
        }

    def cancel_proposal(
        self,
        ticket_ref: str,
        *,
        actor_is_master: bool = True,
        reason: str = "主人手动取消",
    ) -> dict[str, Any]:
        self.assert_master(actor_is_master=actor_is_master)
        self.expire_stale_proposals()
        now_iso = now_cst_iso()
        with self._db_lock, self.core_db.session() as session:
            row = self._find_proposal(session, ticket_ref)
            if row is None:
                raise LookupError(f"未找到工单 {ticket_ref}")
            if row["status"] not in ("PENDING_CONFIRM", "DRAFT"):
                return {
                    "changed": False,
                    "message": f"工单 {row['confirm_code']} 当前状态为 {row['status']}，无需取消。",
                    "proposal": self._serialize_proposal(row),
                }
            session.execute(
                text(
                    "UPDATE group_action_proposals "
                    "SET status = 'CANCELLED', executed_at = :now, execution_result = :res "
                    "WHERE id = :id AND status IN ('PENDING_CONFIRM', 'DRAFT')"
                ),
                {"now": now_iso, "res": reason, "id": row["id"]},
            )
            updated = session.execute(
                text("SELECT * FROM group_action_proposals WHERE id = :id"),
                {"id": row["id"]},
            ).mappings().first()
        return {
            "changed": True,
            "message": f"已取消工单 {updated['confirm_code']}。",
            "proposal": self._serialize_proposal(updated),
        }

    async def confirm_proposal(
        self,
        ticket_ref: str,
        *,
        actor_is_master: bool = True,
        now_dt: datetime | None = None,
    ) -> dict[str, Any]:
        """以并发安全原子锁确认并执行 #Txx 工单；失败时自动降级为 FALLBACK_MANUAL。"""
        self.assert_master(actor_is_master=actor_is_master)
        current_dt = now_dt or now_cst()
        now_iso = current_dt.isoformat(timespec="milliseconds")
        self.expire_stale_proposals(now_dt=current_dt)

        with self._db_lock, self.core_db.session() as session:
            row = self._find_proposal(session, ticket_ref)
            if row is None:
                raise LookupError(f"未找到工单 {ticket_ref}")
            ticket_id = str(row["id"])

        async with self._get_ticket_lock(ticket_id):
            if self.account_shield is not None:
                shield_st = self.account_shield.get_status()
                if shield_st.get("outbound_blocked"):
                    allowed, shield_reason = self.account_shield.check_outbound_allowed(
                        "group_ops", consume=False
                    )
                    if not allowed:
                        with self._db_lock, self.core_db.session() as session:
                            cur = session.execute(
                                text("SELECT * FROM group_action_proposals WHERE id = :id"),
                                {"id": ticket_id},
                            ).mappings().first()
                        return {
                            "executed": False,
                            "status": str(cur["status"]) if cur else "PENDING_CONFIRM",
                            "message": shield_reason,
                            "proposal": self._serialize_proposal(cur) if cur else None,
                        }
            with self._db_lock, self.core_db.session() as session:
                fresh = session.execute(
                    text("SELECT * FROM group_action_proposals WHERE id = :id"),
                    {"id": ticket_id},
                ).mappings().first()
                if fresh is None:
                    raise LookupError(f"未找到工单 {ticket_ref}")
                cur_status = str(fresh["status"])
                code = str(fresh["confirm_code"])
                if cur_status == "EXPIRED":
                    return {
                        "executed": False,
                        "status": "EXPIRED",
                        "message": f"⏰ 工单 {code} 已超过 5 分钟有效期并失效，请重新生成工单。",
                        "proposal": self._serialize_proposal(fresh),
                    }
                if cur_status != "PENDING_CONFIRM":
                    return {
                        "executed": False,
                        "status": cur_status,
                        "message": f"ℹ️ 工单 {code} 已处理过（当前状态：{cur_status}），已拦截重复执行。",
                        "proposal": self._serialize_proposal(fresh),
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
                        text("SELECT * FROM group_action_proposals WHERE id = :id"),
                        {"id": ticket_id},
                    ).mappings().first()
                    return {
                        "executed": False,
                        "status": str(reloaded["status"]),
                        "message": f"ℹ️ 工单 {code} 已被其他并发请求接管或已过期。",
                        "proposal": self._serialize_proposal(reloaded),
                    }
                claimed_item = self._serialize_proposal(fresh)

            # 在持锁下执行外部/本地动作（此时 DB 状态已防重占用；兜底捕获异常防止工单卡死在 EXECUTING_CLAIMED）
            try:
                final_status, exec_msg, updated_payload = await self._execute_claimed_proposal(
                    claimed_item
                )
            except (
                OneBotAPIError,
                sqlite3.Error,
                SQLAlchemyError,
                OSError,
                RuntimeError,
                ValueError,
                TypeError,
                LookupError,
                KeyError,
            ) as exc:
                fallback_text = str(
                    claimed_item.get("payload", {}).get("fallback_manual_text")
                    or self._build_fallback_manual_text(
                        claimed_item["action_type"],
                        str(claimed_item["group_id"]),
                        dict(claimed_item.get("payload") or {}),
                    )
                )
                updated_payload = dict(claimed_item.get("payload") or {})
                updated_payload["fallback_reason"] = str(exc)
                updated_payload["fallback_manual_text"] = fallback_text
                final_status = "FALLBACK_MANUAL"
                exec_msg = f"⚠️ {code} 执行异常（{exc}），已转人工兜底（FALLBACK_MANUAL）：\n{fallback_text}"
            with self._db_lock, self.core_db.session() as session:
                session.execute(
                    text(
                        """
                        UPDATE group_action_proposals
                        SET status = :st,
                            executed_at = :now_iso,
                            execution_result = :res,
                            payload_json = :payload
                        WHERE id = :id
                        """
                    ),
                    {
                        "st": final_status,
                        "now_iso": now_cst_iso(),
                        "res": exec_msg,
                        "payload": json.dumps(updated_payload, ensure_ascii=False),
                        "id": ticket_id,
                    },
                )
                saved = session.execute(
                    text("SELECT * FROM group_action_proposals WHERE id = :id"),
                    {"id": ticket_id},
                ).mappings().first()
            return {
                "executed": final_status == "EXECUTED",
                "status": final_status,
                "message": exec_msg,
                "proposal": self._serialize_proposal(saved),
            }

    async def _execute_claimed_proposal(
        self, proposal: dict[str, Any]
    ) -> tuple[Literal["EXECUTED", "FALLBACK_MANUAL"], str, dict[str, Any]]:
        atype: ActionType = proposal["action_type"]
        gid = str(proposal["group_id"])
        code = str(proposal["confirm_code"])
        payload = dict(proposal.get("payload") or {})
        fallback_text = str(
            payload.get("fallback_manual_text")
            or self._build_fallback_manual_text(atype, gid, payload)
        )

        if atype in {
            "SET_ESSENCE",
            "PUBLISH_ANNOUNCEMENT",
            "ORGANIZE_GROUP_FILES",
            "DELETE_GROUP_FILE",
        }:
            return await self._execute_onebot_action(
                atype=atype,
                group_id=gid,
                code=code,
                payload=payload,
                fallback_text=fallback_text,
            )

        if atype == "GROUP_INTRO_DRAFT":
            draft_text = await self._generate_group_intro_draft(gid, payload)
            payload["draft_text"] = draft_text
            payload["fallback_manual_text"] = (
                f"请确认并手动更新 QQ 群 [{gid}] 群简介：\n\n{draft_text}"
            )
            return "EXECUTED", f"✅ {code} 已生成群简介草案（未直接改群资料，待人工粘贴或复用）。", payload

        if atype == "EXPORT_CONSENSUS_DOC":
            md_content, export_path = self._export_public_consensus_doc(
                gid, str(payload.get("topic") or "")
            )
            payload["exported_md"] = md_content
            payload["export_path"] = export_path
            payload["fallback_manual_text"] = md_content
            return (
                "EXECUTED",
                f"✅ {code} 已严格基于 PUBLIC_GROUP 知识导出阶段共识文档：{export_path}",
                payload,
            )

        return "FALLBACK_MANUAL", f"⚠️ {code} 未知动作，已转人工处理。", payload

    async def _execute_onebot_action(
        self,
        *,
        atype: ActionType,
        group_id: str,
        code: str,
        payload: dict[str, Any],
        fallback_text: str,
    ) -> tuple[Literal["EXECUTED", "FALLBACK_MANUAL"], str, dict[str, Any]]:
        adapter = self.onebot_adapter
        if adapter is None or not getattr(adapter, "connected", False):
            payload["fallback_reason"] = "OneBot 客户端当前未连接，无法调用群管 RPC"
            payload["fallback_manual_text"] = fallback_text
            return (
                "FALLBACK_MANUAL",
                f"⚠️ {code} OneBot 未连接，已切换为人工兜底（FALLBACK_MANUAL）：{fallback_text}",
                payload,
            )

        try:
            if atype == "SET_ESSENCE":
                mid = str(payload.get("message_id", "")).strip()
                if not mid:
                    raise OneBotAPIError("缺少目标 message_id，无法自动设精华")
                res = await adapter.call_api("set_essence_msg", {"message_id": mid})
            elif atype == "PUBLISH_ANNOUNCEMENT":
                content = str(payload.get("content", "")).strip()
                if not content:
                    raise OneBotAPIError("公告正文为空，无法发布群公告")
                res = await adapter.call_api(
                    "_send_group_notice",
                    {"group_id": group_id, "content": content},
                )
            elif atype == "ORGANIZE_GROUP_FILES":
                folder = str(payload.get("folder_name", "阶段共识资料")).strip() or "阶段共识资料"
                res = await adapter.call_api(
                    "create_group_file_folder",
                    {"group_id": group_id, "name": folder, "parent_id": "/"},
                )
            else:  # DELETE_GROUP_FILE
                fid = str(payload.get("file_id", "")).strip()
                if not fid:
                    raise OneBotAPIError("缺少 file_id，无法自动删除群文件")
                res = await adapter.call_api(
                    "delete_group_file",
                    {
                        "group_id": group_id,
                        "file_id": fid,
                        "busid": int(payload.get("busid") or 102),
                    },
                )

            if isinstance(res, dict) and (
                res.get("status") == "failed" or int(res.get("retcode", 0) or 0) != 0
            ):
                raise OneBotAPIError(
                    str(res.get("wording") or res.get("message") or f"retcode={res.get('retcode')}")
                )
            payload["onebot_response"] = res
            return "EXECUTED", f"✅ {code} [{ACTION_LABELS[atype]}] 已通过 OneBot 执行成功。", payload
        except (OneBotAPIError, OSError, RuntimeError, ValueError) as exc:
            payload["fallback_reason"] = str(exc)
            payload["fallback_manual_text"] = fallback_text
            return (
                "FALLBACK_MANUAL",
                f"⚠️ {code} 自动执行失败（{exc}），已降级为人工兜底（FALLBACK_MANUAL）：\n{fallback_text}",
                payload,
            )

    @staticmethod
    def _load_allowed_phases(session: Any, group_id: str = "") -> list[str]:
        """读取指定群（或默认孵化群）当前活跃时期与只读继承时期列表。"""
        gid = str(group_id or "").strip()
        prof = None
        if gid and gid != "GLOBAL_OWNER":
            prof = session.execute(
                text(
                    "SELECT active_phase, inherited_phases_json "
                    "FROM group_profiles WHERE qq_group_id = :gid AND id != 'GLOBAL_OWNER' LIMIT 1"
                ),
                {"gid": gid},
            ).mappings().first()
        if prof is None:
            prof = session.execute(
                text(
                    "SELECT active_phase, inherited_phases_json "
                    "FROM group_profiles WHERE id = :pid LIMIT 1"
                ),
                {"pid": DEFAULT_PROFILE_ID},
            ).mappings().first()
        cur_phase = str(prof["active_phase"] or "INCUBATION") if prof else "INCUBATION"
        try:
            inh_raw = json.loads(str(prof["inherited_phases_json"] or "[]")) if prof else []
        except ValueError:
            inh_raw = []
        return [cur_phase] + [
            str(p).strip()
            for p in (inh_raw if isinstance(inh_raw, list) else [])
            if str(p).strip() and str(p).strip() != cur_phase
        ]

    async def _generate_group_intro_draft(self, group_id: str, payload: dict[str, Any]) -> str:
        hint = str(payload.get("draft_hint") or "").strip()
        default_gid = str(self.settings.target_group_id or "").strip()
        is_primary_group = not group_id or group_id == default_gid
        with self.core_db.session() as session:
            allowed_phases = self._load_allowed_phases(session, group_id)
            ph_keys = ",".join(f":ph_{i}" for i in range(len(allowed_phases)))
            ph_params = {f"ph_{i}": p for i, p in enumerate(allowed_phases)}
            topics = session.execute(
                text(
                    f"SELECT title FROM v_public_published_docs "
                    f"WHERE (:is_primary = 1 OR group_id = :gid OR COALESCE(group_id, '') = '') "
                    f"AND phase IN ({ph_keys}) "
                    "ORDER BY updated_at DESC LIMIT 5"
                ),
                {"gid": group_id, "is_primary": 1 if is_primary_group else 0, **ph_params},
            ).scalars().all()
        topic_str = "、".join(str(t) for t in topics) if topics else "项目协作与技术沉淀"

        if self.finops_gateway is not None:
            try:
                res = await self.finops_gateway.call_chat(
                    tier="HIGH_IQ_ON_DEMAND",
                    module_name="QA_CREATION",
                    group_id=group_id,
                    messages=[
                        {
                            "role": "system",
                            "content": "你是群运营编辑助手。请撰写不超过120字的专业中文QQ群简介草案，禁止编造未提供的联系方式或承诺。",
                        },
                        {
                            "role": "user",
                            "content": f"群号: {group_id}\n公开重点主题: {topic_str}\n补充定位要求: {hint or '通用协作讨论'}",
                        },
                    ],
                )
                data = res.get("data") or {}
                choices = data.get("choices") or []
                if choices and isinstance(choices[0], dict):
                    content = str(choices[0].get("message", {}).get("content", "")).strip()
                    if content:
                        return content
            except (BudgetTrippedError, ProviderUnavailableError, KeyError, TypeError):
                pass

        extra = f"重点关注：{hint}。" if hint else ""
        return f"【群简介草案 · 群 {group_id}】欢迎加入协作讨论群！当前核心议题涵盖：{topic_str}。{extra}群内发言支持灵感沉淀与公开检索，请保持友善、聚焦主题。"

    def _export_public_consensus_doc(self, group_id: str, topic: str) -> tuple[str, str]:
        """严格仅聚合 v_public_published_docs 公开视图与公开待办生成阶段共识 Markdown（按活跃+继承时期过滤）。"""
        default_gid = str(self.settings.target_group_id or "").strip()
        is_primary_group = not group_id or group_id == default_gid
        with self.core_db.session() as session:
            allowed_phases = self._load_allowed_phases(session, group_id)
            ph_keys = ",".join(f":ph_{i}" for i in range(len(allowed_phases)))
            ph_params = {f"ph_{i}": p for i, p in enumerate(allowed_phases)}
            docs = session.execute(
                text(
                    f"SELECT id, title, topic_name, phase, content_md, updated_at FROM v_public_published_docs "
                    f"WHERE (:is_primary = 1 OR group_id = :gid OR COALESCE(group_id, '') = '') "
                    f"AND phase IN ({ph_keys}) "
                    "ORDER BY updated_at DESC LIMIT 20"
                ),
                {"gid": group_id, "is_primary": 1 if is_primary_group else 0, **ph_params},
            ).mappings().all()
            todos = session.execute(
                text(
                    f"SELECT id, title, status, updated_at FROM todos "
                    f"WHERE visibility_scope = 'PUBLIC_GROUP' "
                    f"AND (:gid = '' OR group_id = :gid) "
                    f"AND phase IN ({ph_keys}) "
                    "ORDER BY updated_at DESC LIMIT 20"
                ),
                {"gid": group_id, **ph_params},
            ).mappings().all()

        lines = [
            f"# 群阶段共识文档（群 {group_id}）",
            "",
            f"- 生成时间：{now_cst_iso()}",
            "- 数据密级：PUBLIC_GROUP（严格排除 PRIVATE_OWNER 私密批注与私密文档）",
            f"- 专题范围：{topic or '全量公开活跃议题'}",
            "",
            "## 一、已沉淀公开共识要点",
        ]
        if docs:
            for idx, doc in enumerate(docs, start=1):
                snippet = str(doc["content_md"] or "").strip().splitlines()[0:3]
                preview = " ".join(snippet)[:160]
                lines.append(f"{idx}. **{doc['title']}**（专题：{doc['topic_name'] or '未分类'}）")
                if preview:
                    lines.append(f"   - 摘要：{preview}")
        else:
            lines.append("- （暂无已发布的 PUBLIC_GROUP 活跃文档）")

        lines.extend(["", "## 二、群待办事项台账"])
        if todos:
            for td in todos:
                lines.append(f"- [{td['status']}] {td['title']} (`{td['id']}`)")
        else:
            lines.append("- （暂无公开待办）")

        md_text = "\n".join(lines) + "\n"
        exports_dir = (self.settings.data_dir / "exports").resolve()
        exports_dir.mkdir(parents=True, exist_ok=True)
        safe_gid = re.sub(r"[^a-zA-Z0-9_-]", "_", group_id).strip("_") or "group"
        fname = f"consensus_{safe_gid}_{now_cst().strftime('%Y%m%d_%H%M%S')}.md"
        out_path = (exports_dir / fname).resolve()
        if not out_path.is_relative_to(exports_dir):
            raise ValueError("非法导出目标路径，已拦截路径穿越")
        out_path.write_text(md_text, encoding="utf-8")
        return md_text, str(out_path)

    # ================= 群待办台账 (todos) CRUD =================

    def create_todo(
        self,
        *,
        title: str,
        group_id: str,
        description: str = "",
        assignee_qq_id: str = "",
        due_at: str = "",
        status: TodoStatus = "DRAFT",
        visibility_scope: Literal["PUBLIC_GROUP", "PRIVATE_OWNER"] = "PUBLIC_GROUP",
        source_raw_msg_id: str | None = None,
        actor_is_master: bool = True,
        agent_id: str = DEFAULT_AGENT_ID,
        profile_id: str = DEFAULT_PROFILE_ID,
    ) -> dict[str, Any]:
        self.assert_master(actor_is_master=actor_is_master)
        cleaned_title = title.strip()
        if not cleaned_title:
            raise ValueError("待办标题不能为空")
        gid = str(group_id).strip() or str(self.settings.target_group_id or "").strip()
        now_iso = now_cst_iso()
        todo_id = f"todo_{uuid.uuid4().hex[:12]}"

        with self._db_lock, self.core_db.session() as session:
            prof = session.execute(
                text(
                    "SELECT agent_id, project_id, active_phase "
                    "FROM group_profiles WHERE id = :pid"
                ),
                {"pid": profile_id},
            ).mappings().first()
            resolved_agent_id = str(prof["agent_id"]) if prof else agent_id
            resolved_project_id = str(prof["project_id"]) if prof else "proj_default"
            resolved_phase = str(prof["active_phase"]) if prof else "INCUBATION"
            session.execute(
                text(
                    """
                    INSERT INTO todos (
                        id, agent_id, profile_id, group_id, project_id, phase,
                        visibility_scope, title, description, assignee_qq_id,
                        status, due_at, source_raw_msg_id, reminded_count,
                        created_at, updated_at
                    ) VALUES (
                        :id, :aid, :pid, :gid, :proj_id, :phase,
                        :scope, :title, :desc, :assignee,
                        :status, :due_at, :src_msg, 0,
                        :now, :now
                    )
                    """
                ),
                {
                    "id": todo_id,
                    "aid": resolved_agent_id,
                    "pid": profile_id,
                    "gid": gid,
                    "proj_id": resolved_project_id,
                    "phase": resolved_phase,
                    "scope": visibility_scope,
                    "title": cleaned_title,
                    "desc": description.strip(),
                    "assignee": assignee_qq_id.strip() or None,
                    "status": status,
                    "due_at": due_at.strip() or None,
                    "src_msg": source_raw_msg_id,
                    "now": now_iso,
                },
            )
            row = session.execute(
                text("SELECT * FROM todos WHERE id = :id"), {"id": todo_id}
            ).mappings().first()
        return dict(row)

    def list_todos(
        self,
        *,
        group_id: str | None = None,
        status: TodoStatus | None = None,
        limit: int = 50,
        offset: int = 0,
        agent_id: str = DEFAULT_AGENT_ID,
    ) -> dict[str, Any]:
        conditions = ["agent_id = :aid"]
        params: dict[str, Any] = {"aid": agent_id, "lim": limit, "off": offset}
        if group_id:
            conditions.append("group_id = :gid")
            params["gid"] = group_id
        if status:
            conditions.append("status = :st")
            params["st"] = status
        where_sql = " AND ".join(conditions)

        with self.core_db.session() as session:
            total = int(
                session.execute(
                    text(f"SELECT COUNT(*) FROM todos WHERE {where_sql}"), params
                ).scalar_one()
                or 0
            )
            rows = session.execute(
                text(
                    f"SELECT * FROM todos WHERE {where_sql} "
                    "ORDER BY created_at DESC LIMIT :lim OFFSET :off"
                ),
                params,
            ).mappings().all()
        return {"items": [dict(r) for r in rows], "total": total}

    def update_todo_status(
        self,
        todo_ref: str,
        *,
        target_status: TodoStatus,
        group_id: str | None = None,
        actor_is_master: bool = True,
    ) -> dict[str, Any]:
        self.assert_master(actor_is_master=actor_is_master)
        ref = todo_ref.strip()
        if not ref:
            raise LookupError("待办 ID 不能为空")
        now_iso = now_cst_iso()
        gid_filter = str(group_id).strip() if group_id else ""

        with self._db_lock, self.core_db.session() as session:
            if gid_filter:
                row = session.execute(
                    text("SELECT * FROM todos WHERE id = :ref AND group_id = :gid"),
                    {"ref": ref, "gid": gid_filter},
                ).mappings().first()
            else:
                row = session.execute(
                    text("SELECT * FROM todos WHERE id = :ref"),
                    {"ref": ref},
                ).mappings().first()

            if row is None:
                if len(ref) < 8:
                    raise LookupError(f"未找到精确匹配的待办 {ref}（前缀匹配至少需要 8 位字符）")
                escaped = ref.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                prefix = f"{escaped}%"
                if gid_filter:
                    matches = session.execute(
                        text(
                            "SELECT * FROM todos WHERE group_id = :gid "
                            "AND id LIKE :prefix ESCAPE '\\' ORDER BY created_at DESC LIMIT 2"
                        ),
                        {"gid": gid_filter, "prefix": prefix},
                    ).mappings().all()
                else:
                    matches = session.execute(
                        text(
                            "SELECT * FROM todos WHERE id LIKE :prefix ESCAPE '\\' "
                            "ORDER BY created_at DESC LIMIT 2"
                        ),
                        {"prefix": prefix},
                    ).mappings().all()
                if not matches:
                    raise LookupError(f"未找到待办 {ref}")
                if len(matches) > 1:
                    raise ValueError(f"待办 ID 前缀 {ref} 命中多条记录，请提供完整 ID")
                row = matches[0]

            session.execute(
                text("UPDATE todos SET status = :st, updated_at = :now WHERE id = :id"),
                {"st": target_status, "now": now_iso, "id": row["id"]},
            )
            updated = session.execute(
                text("SELECT * FROM todos WHERE id = :id"), {"id": row["id"]}
            ).mappings().first()
        return dict(updated)
