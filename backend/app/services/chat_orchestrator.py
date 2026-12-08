"""Phase 5 OneBot 事件回复与群管统一调度编排器。"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from collections.abc import Sequence
from typing import Any, Literal

from sqlalchemy import text

from app.adapters.onebot_v11 import OneBotAPIError, OneBotV11Adapter
from app.config import Settings
from app.db.core import CoreDatabaseManager
from app.gateway.finops_breaker import (
    BudgetTrippedError,
    FinOpsGateway,
    GroupBudgetTrippedError,
    ProviderUnavailableError,
)
from app.gateway.ops_parser import ParsedOpsIntent, parse_group_message, parse_private_message
from app.gateway.sanitizer import sanitize_group_response
from app.memory.core_memory import CoreMemoryService
from app.memory.injector import LayeredPromptInjector
from app.memory.proposals import MemoryProposalService
from app.pipeline.contracts import RetrieverProtocol
from app.pipeline.public_retriever import PublicRetriever
from app.services.account_shield import AccountShieldService
from app.services.arsenal import ArsenalService
from app.services.group_manager import GroupManagerService, MasterPermissionError
from app.services.ingest import IngestService
from app.services.moderation_guard import ModerationGuard
from app.services.multi_group import (
    MultiGroupService,
    default_group_runtime,
    get_effective_public_sensitive_words,
)
from app.services.qzone_publisher import QZoneError, QZonePermissionError, QZoneService
from app.services.tech_advisor import TechAdvisorService

logger = logging.getLogger(__name__)

_CORRECTION_BOUNDARY_REPLY = (
    "📌 当前系统处于 Phase 5：`/纠偏` 提案箱与自动规则沉淀将于 Phase 6 启用。"
    "如需立即调整人格或规则，请前往 Web 后台「L0/L1 核心记忆」直接编辑并支持一键回滚。"
)
_ADVISOR_GROUP_BOUNDARY_REPLY = (
    "⛔ 群聊禁呼 `/顾问` 架构师模式（防系统结构、运行指标与内部配置外泄）："
    "请前往主人 QQ 私聊发送 `/顾问 <问题>` 或登录 Web 后台「系统架构顾问」页。"
)
_BACKFLOW_GROUP_BOUNDARY_REPLY = (
    "⛔ `/回流` 仅支持在主人 QQ 私聊或 Web 灵感看板执行，请勿在公开群直接回流私聊成果。"
)
_QZONE_GROUP_BOUNDARY_REPLY = (
    "⛔ QQ 空间说说发布仅限主人在 QQ 私聊（`/发说说 ...`）或 Web 后台触发，群聊默认静默拦截。"
)
_SCHEDULE_GROUP_BOUNDARY_REPLY = (
    "⛔ 定时事务提醒与预约主动私聊（`/提醒` / `/约聊`）仅限主人 QQ 私聊或 Web 驾驶舱使用，群聊物理隔离。"
)


class ChatOrchestrator:
    """串联 0-Token 意图路由、冻结风控、分层注入、LLM 调度、出站脱敏与 5 分钟工单闭环。"""

    def __init__(
        self,
        *,
        settings: Settings,
        core_db: CoreDatabaseManager,
        core_memory: CoreMemoryService,
        injector: LayeredPromptInjector,
        public_retriever: PublicRetriever,
        private_retriever: RetrieverProtocol,
        finops_gateway: FinOpsGateway,
        group_manager: GroupManagerService,
        moderation_guard: ModerationGuard,
        onebot_adapter: OneBotV11Adapter,
        memory_proposals: MemoryProposalService | None = None,
        tech_advisor: TechAdvisorService | None = None,
        ingest_service: IngestService | None = None,
        qzone_service: QZoneService | None = None,
        account_shield: AccountShieldService | None = None,
        arsenal_service: ArsenalService | None = None,
        multi_group: MultiGroupService | None = None,
        weekly_insight: Any | None = None,
        owner_scheduler: Any | None = None,
    ) -> None:
        self.settings = settings
        self.core_db = core_db
        self.core_memory = core_memory
        self.injector = injector
        self.public_retriever = public_retriever
        self.private_retriever = private_retriever
        self.finops_gateway = finops_gateway
        self.group_manager = group_manager
        self.moderation_guard = moderation_guard
        self.onebot_adapter = onebot_adapter
        self.memory_proposals = memory_proposals
        self.tech_advisor = tech_advisor
        self.ingest_service = ingest_service
        self.qzone_service = qzone_service
        self.account_shield = account_shield
        self.arsenal_service = arsenal_service
        self.multi_group = multi_group
        self.weekly_insight = weekly_insight
        self.owner_scheduler = owner_scheduler
        self._qa_cooldown_ts: dict[tuple[str, str], float] = {}
        self._last_retrieval_ctx: dict[str, list[dict[str, Any]]] = {}

    def _is_group_allowed(self, group_id: str) -> bool:
        if self.multi_group is not None:
            return self.multi_group.is_group_allowed(group_id)
        allowed = self.settings.resolved_target_group_ids()
        if not allowed:
            return True
        return group_id in allowed

    def _get_group_runtime(self, group_id: str) -> dict[str, Any]:
        if self.multi_group is not None:
            grp = self.multi_group.get_group_by_qq_id(group_id)
            if grp and isinstance(grp.get("runtime"), dict):
                return grp["runtime"]
        return default_group_runtime("INCUBATION")

    async def _notify_master_moderation(self, mod_res: dict[str, Any]) -> None:
        alert_txt = str(mod_res.get("master_alert_text") or "").strip()
        master_qq = str(self.settings.master_qq_id or "").strip()
        if alert_txt and master_qq:
            await self._send_private_reply(master_qq, alert_txt)

    async def handle_event(
        self,
        event: dict[str, Any],
        *,
        ingest_res: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """在 IngestService 与 BudgetCommandDispatcher 之后调度回复、群管与三阶风控逻辑。"""
        post_type = str(event.get("post_type") or "")
        if post_type == "notice" and event.get("notice_type") == "group_increase":
            gid = str(event.get("group_id") or "").strip()
            if not self._is_group_allowed(gid):
                return {"handled": False, "reason": "non_target_group"}
            mod_res = self.moderation_guard.evaluate_event(event)
            if mod_res.get("triggered"):
                await self._notify_master_moderation(mod_res)
            return {"handled": bool(mod_res.get("triggered")), "moderation": mod_res}

        if post_type == "request" and event.get("request_type") == "group":
            gid = str(event.get("group_id") or "").strip()
            if not self._is_group_allowed(gid):
                return {"handled": False, "reason": "non_target_group"}
            mod_res = self.moderation_guard.evaluate_event(event)
            if mod_res.get("triggered"):
                await self._notify_master_moderation(mod_res)
            return {"handled": bool(mod_res.get("triggered")), "moderation": mod_res}

        if post_type != "message":
            return {"handled": False, "reason": "non_message_event"}

        msg_type = str(event.get("message_type") or "").strip()
        bot_qq = str(self.onebot_adapter.bot_qq_id or self.settings.bot_qq_account or "").strip()
        master_qq = str(self.settings.master_qq_id or "").strip()

        if msg_type == "group":
            # 保留 V1 只读探针兼容接口 + 执行 V2 三阶 0-Token 硬风控（默认 DISABLED 不影响 V1）
            self.moderation_guard.check_event_frozen(event)
            gid = str(event.get("group_id") or "").strip()
            mod_res: dict[str, Any] | None = None
            if self._is_group_allowed(gid):
                mod_res = self.moderation_guard.evaluate_event(event)
                if mod_res.get("triggered"):
                    await self._notify_master_moderation(mod_res)
            parsed = parse_group_message(event, bot_qq_id=bot_qq, master_qq_id=master_qq)
            return await self._dispatch_group(
                event, parsed, ingest_res=ingest_res, mod_res=mod_res
            )

        if msg_type == "private":
            parsed = parse_private_message(event, bot_qq_id=bot_qq, master_qq_id=master_qq)
            return await self._dispatch_private(event, parsed, ingest_res=ingest_res)

        return {"handled": False, "reason": f"unsupported_message_type:{msg_type}"}

    def _is_message_recalled(self, group_id: str, onebot_msg_id: str) -> bool:
        if not group_id or not onebot_msg_id:
            return False
        with self.core_db.session() as session:
            row = session.execute(
                text(
                    "SELECT is_recalled FROM raw_messages "
                    "WHERE group_id = :gid AND onebot_message_id = :mid "
                    "ORDER BY created_at DESC LIMIT 1"
                ),
                {"gid": group_id, "mid": onebot_msg_id},
            ).scalar_one_or_none()
        return bool(row)

    def _collect_forbidden_private_snippets(self) -> list[str]:
        """收集私密核心记忆标题与敏感片段，供群聊出站脱敏器最后一道物理兜底校验。"""
        items = self.core_memory.list_memories(visibility_scope="PRIVATE_OWNER", is_enabled=True)[
            "items"
        ]
        snippets: list[str] = []
        for item in items:
            if item.get("category") == "PRIVACY_RULE":
                continue
            content = str(item.get("content", "")).strip()
            if len(content) >= 6:
                snippets.append(content[:80])
        return snippets

    async def _send_group_reply(
        self,
        group_id: str,
        text_msg: str,
        *,
        allowed_public_snippets: Sequence[str] = (),
        sensitive_words: Sequence[str] = (),
        silent_on_sensitive: bool = False,
    ) -> dict[str, Any]:
        """所有群聊主动回复前强制经过 sanitize_group_response 出站硬过滤。"""
        sanitized = sanitize_group_response(
            text_msg,
            forbidden_snippets=self._collect_forbidden_private_snippets(),
            allowed_public_snippets=allowed_public_snippets,
            sensitive_words=sensitive_words,
        )
        if silent_on_sensitive and sanitized.was_blocked and "SENSITIVE_WORD_LEAK" in sanitized.violations:
            return {
                "sent": False,
                "safe_text": "",
                "sanitized_blocked": True,
                "silent_dropped": True,
                "violations": sanitized.violations,
            }
        safe_text = sanitized.safe_text
        sent = False
        shield_blocked = False
        shield_reason = ""
        if self.account_shield is not None:
            allowed, shield_reason = self.account_shield.check_outbound_allowed("group_reply", consume=True)
            if not allowed:
                shield_blocked = True
                logger.info("账号安全护盾已拦截群聊出站 group=%s: %s", group_id, shield_reason)
                return {
                    "sent": False,
                    "safe_text": safe_text,
                    "sanitized_blocked": sanitized.was_blocked,
                    "shield_blocked": True,
                    "shield_reason": shield_reason,
                }
        if getattr(self.onebot_adapter, "connected", False):
            try:
                await self.onebot_adapter.call_api(
                    "send_group_msg",
                    {"group_id": group_id, "message": safe_text},
                )
                sent = True
            except (OneBotAPIError, OSError, RuntimeError) as exc:
                logger.warning("发送群聊回复失败 group=%s: %s", group_id, exc)
        return {
            "sent": sent,
            "safe_text": safe_text,
            "sanitized_blocked": sanitized.was_blocked,
            "shield_blocked": shield_blocked,
        }

    async def _send_private_reply(self, user_id: str, text_msg: str) -> dict[str, Any]:
        sent = False
        if self.account_shield is not None:
            allowed, shield_reason = self.account_shield.check_outbound_allowed("private_reply", consume=True)
            if not allowed:
                logger.info("账号安全护盾已拦截私聊出站 user=%s: %s", user_id, shield_reason)
                return {
                    "sent": False,
                    "reply_text": text_msg,
                    "shield_blocked": True,
                    "shield_reason": shield_reason,
                }
        if getattr(self.onebot_adapter, "connected", False):
            try:
                await self.onebot_adapter.send_private_msg(user_id, text_msg)
                sent = True
            except (OneBotAPIError, OSError, RuntimeError) as exc:
                logger.warning("发送私聊回复失败 user=%s: %s", user_id, exc)
        return {"sent": sent, "reply_text": text_msg, "shield_blocked": False}

    @staticmethod
    def _extract_chat_text(res: dict[str, Any]) -> str:
        data = res.get("data") or {}
        choices = data.get("choices") or []
        if choices and isinstance(choices[0], dict):
            msg = choices[0].get("message") or {}
            content = str(msg.get("content", "")).strip()
            if content:
                return content
        return str(data.get("content", "")).strip()

    def _check_group_qa_gate(self, group_id: str, sender_qq_id: str, is_master: bool) -> str | None:
        """检查多群白名单边界、白名单触发模式与成员 @ 冷却时间（主人豁免）。"""
        if not self._is_group_allowed(group_id):
            return "non_target_group"
        if is_master:
            return None

        with self.core_db.session() as session:
            prof = session.execute(
                text(
                    "SELECT at_trigger_mode, at_cooldown_sec, whitelist_qq_ids_json "
                    "FROM group_profiles WHERE qq_group_id = :gid "
                    "ORDER BY updated_at DESC LIMIT 1"
                ),
                {"gid": group_id},
            ).mappings().first()

        if prof is not None:
            mode = str(prof["at_trigger_mode"] or "ALL_COOLDOWN")
            if mode == "MASTER_WHITELIST":
                try:
                    wl = {str(x).strip() for x in json.loads(prof["whitelist_qq_ids_json"] or "[]")}
                except ValueError:
                    wl = set()
                if sender_qq_id not in wl:
                    return "whitelist_blocked"
            cooldown_sec = max(0, int(prof["at_cooldown_sec"] or 0))
            if cooldown_sec > 0:
                key = (group_id, sender_qq_id)
                now_m = time.monotonic()
                last_m = self._qa_cooldown_ts.get(key)
                if last_m is not None and (now_m - last_m) < cooldown_sec:
                    return "cooldown_active"
                self._qa_cooldown_ts[key] = now_m
        return None

    @staticmethod
    def _clamp_reply_chars(text_msg: str, max_chars: int) -> str:
        if max_chars <= 0 or len(text_msg) <= max_chars:
            return text_msg
        cut = text_msg[: max(20, max_chars - 1)].rstrip()
        return f"{cut}…"

    @staticmethod
    def _hits_sensitive_word(text_val: str, words: Sequence[str]) -> bool:
        low = text_val.lower()
        return any(w.strip().lower() in low for w in words if w.strip())

    async def _dispatch_group(
        self,
        event: dict[str, Any],
        parsed: ParsedOpsIntent,
        *,
        ingest_res: dict[str, Any] | None = None,
        mod_res: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        gid = parsed.group_id
        msg_id = str(event.get("message_id") or "").strip()

        if parsed.intent in {"IGNORE", "BUDGET"}:
            return {"handled": False, "intent": parsed.intent, "moderation": mod_res}
        if not self._is_group_allowed(gid):
            return {"handled": False, "intent": parsed.intent, "reason": "non_target_group"}

        runtime = self._get_group_runtime(gid)
        group_type = str(runtime.get("group_type") or "INCUBATION")
        is_public_op = group_type == "PUBLIC_OPERATION"

        # 防线 ⑥：0-Token 单群或全账号紧急静默总闸（非主人及普通群答复一律静默跳过，不停本地录制）
        if runtime.get("emergency_mute") and not (
            parsed.is_master
            and parsed.intent in {"CONFIRM_TICKET", "CANCEL_TICKET", "CONFIRM_MOD", "CANCEL_MOD"}
        ):
            return {
                "handled": False,
                "intent": parsed.intent,
                "silent_dropped": True,
                "reason": "group_emergency_mute",
                "moderation": mod_res,
            }

        # 防线 ②：百人公众群 0-Token 入站双向防诱导敏感词拦截（默认静默丢弃、零群内回执）
        sens_words = get_effective_public_sensitive_words(runtime)
        if is_public_op and not parsed.is_master and self._hits_sensitive_word(
            f"{parsed.raw_text}\n{parsed.query_text}", sens_words
        ):
            return {
                "handled": False,
                "intent": parsed.intent,
                "silent_dropped": True,
                "reason": "public_sensitive_word_blocked",
                "moderation": mod_res,
            }

        if parsed.intent == "BOUNDARY_CORRECTION":
            if is_public_op and not parsed.is_master:
                return {"handled": False, "intent": parsed.intent, "silent_dropped": True}
            reply_text = self._handle_correction_command(parsed, session_type="QQ_GROUP")
            out = await self._send_group_reply(gid, reply_text)
            return {"handled": True, "intent": parsed.intent, **out}

        if parsed.intent == "BOUNDARY_ADVISOR":
            if is_public_op and not parsed.is_master:
                return {"handled": False, "intent": parsed.intent, "silent_dropped": True}
            out = await self._send_group_reply(gid, _ADVISOR_GROUP_BOUNDARY_REPLY)
            return {"handled": True, "intent": parsed.intent, **out}

        if parsed.intent == "BOUNDARY_BACKFLOW":
            if is_public_op and not parsed.is_master:
                return {"handled": False, "intent": parsed.intent, "silent_dropped": True}
            out = await self._send_group_reply(gid, _BACKFLOW_GROUP_BOUNDARY_REPLY)
            return {"handled": True, "intent": parsed.intent, **out}

        if parsed.intent == "BOUNDARY_QZONE":
            if is_public_op and not parsed.is_master:
                return {"handled": False, "intent": parsed.intent, "silent_dropped": True}
            out = await self._send_group_reply(gid, _QZONE_GROUP_BOUNDARY_REPLY)
            return {"handled": True, "intent": parsed.intent, **out}

        if parsed.intent == "BOUNDARY_SCHEDULE":
            if is_public_op and not parsed.is_master:
                return {"handled": False, "intent": parsed.intent, "silent_dropped": True}
            out = await self._send_group_reply(gid, _SCHEDULE_GROUP_BOUNDARY_REPLY)
            return {"handled": True, "intent": parsed.intent, **out}

        if parsed.intent == "GITHUB_ARSENAL":
            if not parsed.is_master:
                if is_public_op:
                    return {"handled": False, "intent": parsed.intent, "silent_dropped": True}
                out = await self._send_group_reply(gid, "⛔ 仅主人可使用 `/开源` 创建开源兵器库导入任务。")
                return {"handled": True, "intent": parsed.intent, "denied": True, **out}
            reply_text = self._handle_github_arsenal_cmd(
                parsed, default_scope="PUBLIC_GROUP", ingest_res=ingest_res
            )
            out = await self._send_group_reply(gid, reply_text)
            return {"handled": True, "intent": parsed.intent, **out}

        if parsed.intent in {"CONFIRM_MOD", "CANCEL_MOD"}:
            if not parsed.is_master:
                if is_public_op:
                    return {"handled": False, "intent": parsed.intent, "silent_dropped": True}
                out = await self._send_group_reply(gid, "⛔ 仅主人可审批或取消 `#Mxx` 风控工单。")
                return {"handled": True, "intent": parsed.intent, "denied": True, **out}
            try:
                if parsed.intent == "CONFIRM_MOD":
                    res = await self.moderation_guard.confirm_ticket(
                        parsed.ticket_code, actor_is_master=True
                    )
                else:
                    res = self.moderation_guard.cancel_ticket(
                        parsed.ticket_code, actor_is_master=True
                    )
                reply_text = str(res["message"])
            except (LookupError, PermissionError, ValueError) as exc:
                reply_text = str(exc)
            out = await self._send_group_reply(gid, reply_text)
            return {"handled": True, "intent": parsed.intent, **out}

        if parsed.intent in {"CONFIRM_TICKET", "CANCEL_TICKET", "GROUP_MANAGE", "TODO_CMD"}:
            if is_public_op and not parsed.is_master:
                return {"handled": False, "intent": parsed.intent, "silent_dropped": True}
            reply_text = await self._handle_ops_command(parsed, source_raw_msg_id=None)
            out = await self._send_group_reply(gid, reply_text)
            return {"handled": True, "intent": parsed.intent, **out}

        if parsed.intent == "SEARCH_PUBLIC":
            if not parsed.query_text:
                out = await self._send_group_reply(gid, "请在 `/查灵感` 后输入检索关键词。")
                return {"handled": True, "intent": parsed.intent, **out}
            try:
                ret = await self.public_retriever.retrieve(parsed.query_text, top_k=3, group_id=gid)
            except (BudgetTrippedError, ProviderUnavailableError) as exc:
                logger.warning("群公开检索触发预算或模型降级 group=%s: %s", gid, exc)
                if is_public_op or isinstance(exc, GroupBudgetTrippedError):
                    return {
                        "handled": False,
                        "intent": parsed.intent,
                        "silent_dropped": True,
                        "reason": "group_budget_or_provider_silent_drop",
                    }
                out = await self._send_group_reply(gid, "💤 当前检索额度受限或服务暂不可用，请稍后再试。")
                return {"handled": True, "intent": parsed.intent, **out}
            if not ret.hits:
                out = await self._send_group_reply(
                    gid, f"🔍 在本群公开知识库中未找到与「{parsed.query_text}」相关的记录。"
                )
                return {"handled": True, "intent": parsed.intent, **out}
            lines = [f"🔍 本群公开知识库检索结果（共 {len(ret.hits)} 条）："]
            for i, h in enumerate(ret.hits, start=1):
                lines.append(f"{i}. [库内记录｜出处: {h.title}]（{h.fused_score:.2f}）{h.content[:100]}")
            out = await self._send_group_reply(
                gid,
                "\n".join(lines),
                allowed_public_snippets=[h.content for h in ret.hits],
                sensitive_words=sens_words,
                silent_on_sensitive=is_public_op,
            )
            return {"handled": not out.get("silent_dropped", False), "intent": parsed.intent, **out}

        # GROUP_QA：若静默养号观察或全账号紧急停机已开启，0-Token 直接跳过模型与群聊发送
        if self.account_shield is not None and self.account_shield.get_status().get("outbound_blocked"):
            return {
                "handled": False,
                "intent": parsed.intent,
                "shield_blocked": True,
                "reason": "account_shield_outbound_blocked",
            }
        # GROUP_QA：先校群权限/白名单/冷却，再将检索注入与 LLM 统一纳入预算异常降级防护
        gate_block = self._check_group_qa_gate(gid, parsed.sender_qq_id, parsed.is_master)
        if gate_block is not None:
            return {
                "handled": False,
                "intent": parsed.intent,
                "silent_dropped": is_public_op,
                "reason": gate_block,
            }

        max_reply_chars = int(runtime.get("max_reply_chars") or 0)
        try:
            bundle = await self.injector.build_group_prompt(
                group_id=gid,
                query=parsed.query_text,
                sender_name=parsed.sender_name,
                exclude_onebot_msg_id=msg_id,
                group_type=group_type,
                max_reply_chars=max_reply_chars,
            )
            self._last_retrieval_ctx[bundle.session_key] = list(bundle.l2_hits[:5])
            llm_res = await self.finops_gateway.call_chat(
                tier="ECONOMY_FREE",
                module_name="QA_CREATION",
                messages=bundle.messages,
                group_id=gid,
            )
            raw_reply = self._extract_chat_text(llm_res)
            if not raw_reply:
                raw_reply = "现有群内公开记录与知识库中暂无明确结论。"
        except (BudgetTrippedError, ProviderUnavailableError) as exc:
            logger.warning("群聊问答触发预算或模型降级 group=%s: %s", gid, exc)
            # 防线 ④：公众群触发单群预算硬墙或降级时默认完全静默丢弃（零群内回执）
            if is_public_op or isinstance(exc, GroupBudgetTrippedError):
                return {
                    "handled": False,
                    "intent": parsed.intent,
                    "degraded": True,
                    "silent_dropped": True,
                    "reason": "group_budget_tripped_silent"
                    if isinstance(exc, GroupBudgetTrippedError)
                    else "public_group_silent_drop",
                }
            out = await self._send_group_reply(
                gid, "💤 今日对话额度已达上限或模型暂不可用，请主人通过私聊或 Web 后台调整。"
            )
            return {"handled": True, "intent": parsed.intent, "degraded": True, **out}

        # 防线 ⑤：拟人化轻量异步延迟与克制字数上限
        d_min = int(runtime.get("humanize_delay_ms_min") or 0)
        d_max = int(runtime.get("humanize_delay_ms_max") or 0)
        if is_public_op and d_max > 0 and d_max >= d_min:
            delay_ms = random.randint(d_min, d_max)
            if delay_ms > 0:
                await asyncio.sleep(delay_ms / 1000.0)

        raw_reply = self._clamp_reply_chars(raw_reply, max_reply_chars)

        # 撤回竞态防御 1：若等待模型期间原消息已被撤回，立即中止群聊回复并不落盘短时窗口
        if self._is_message_recalled(gid, msg_id):
            return {
                "handled": False,
                "intent": parsed.intent,
                "aborted_due_to_recall": True,
            }

        pub_snippets = [str(h.get("snippet") or "") for h in bundle.l2_hits]
        out = await self._send_group_reply(
            gid,
            raw_reply,
            allowed_public_snippets=pub_snippets,
            sensitive_words=sens_words,
            silent_on_sensitive=is_public_op,
        )
        if out.get("silent_dropped"):
            return {
                "handled": False,
                "intent": parsed.intent,
                "silent_dropped": True,
                "reason": "public_outbound_sensitive_blocked",
            }
        # 撤回竞态防御 2：若发送让出事件循环期间原消息被撤回，禁止再写入 short_term_sessions
        if self._is_message_recalled(gid, msg_id):
            return {
                "handled": False,
                "intent": parsed.intent,
                "aborted_due_to_recall": True,
            }
        self.injector.window_store.append_turn_pair(
            session_type="QQ_GROUP",
            target_id=gid,
            user_content=parsed.query_text,
            assistant_content=out["safe_text"],
            sender_id=parsed.sender_qq_id,
            sender_name=parsed.sender_name,
            onebot_message_id=msg_id or None,
        )
        return {"handled": True, "intent": parsed.intent, "bundle_tokens": bundle.token_breakdown, **out}

    async def _dispatch_private(
        self,
        event: dict[str, Any],
        parsed: ParsedOpsIntent,
        *,
        ingest_res: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        uid = parsed.sender_qq_id
        msg_id = str(event.get("message_id") or "").strip()

        if parsed.intent in {"IGNORE", "BUDGET"}:
            return {"handled": False, "intent": parsed.intent}

        if parsed.intent == "FORBIDDEN_NON_MASTER":
            out = await self._send_private_reply(
                uid, "⛔ 仅系统主人可使用私聊高密级助手与指令。"
            )
            return {"handled": True, "intent": parsed.intent, "denied": True, **out}

        if parsed.intent == "CAPTURE_NOTE":
            # IngestService 已在 0-Token 阶段落库，这里仅做轻量确认（不调用 LLM）
            out = await self._send_private_reply(
                uid, "✅ 已 0-Token 记录你的私密闪念到待审资产流，可在 Web「待审箱」进一步沉淀。"
            )
            return {"handled": True, "intent": parsed.intent, **out}

        if parsed.intent == "GITHUB_ARSENAL":
            reply_text = self._handle_github_arsenal_cmd(
                parsed, default_scope="PRIVATE_OWNER", ingest_res=ingest_res
            )
            out = await self._send_private_reply(uid, reply_text)
            return {"handled": True, "intent": parsed.intent, **out}

        if parsed.intent == "BOUNDARY_CORRECTION":
            reply_text = self._handle_correction_command(parsed, session_type="QQ_PRIVATE")
            out = await self._send_private_reply(uid, reply_text)
            return {"handled": True, "intent": parsed.intent, **out}

        if parsed.intent == "BOUNDARY_ADVISOR":
            if self.tech_advisor is None:
                out = await self._send_private_reply(uid, _ADVISOR_GROUP_BOUNDARY_REPLY)
                return {"handled": True, "intent": parsed.intent, **out}
            res = await self.tech_advisor.ask_architect(
                question=parsed.query_text or "请基于实时指标简评当前系统架构与下一步优化重点。",
                session_type="QQ_PRIVATE",
                target_id=uid,
                include_metrics=True,
            )
            out = await self._send_private_reply(uid, res["answer_md"])
            return {
                "handled": True,
                "intent": parsed.intent,
                "degraded": res["degraded"],
                "token_budget": res["token_budget"],
                **out,
            }

        if parsed.intent == "BACKFLOW_NOTE":
            reply_text = await self._handle_private_backflow(uid=uid, parsed=parsed, msg_id=msg_id)
            out = await self._send_private_reply(uid, reply_text)
            return {"handled": True, "intent": parsed.intent, **out}

        if parsed.intent == "MUTE_PANIC":
            if self.multi_group is None:
                out = await self._send_private_reply(uid, "多群服务暂未装配。")
                return {"handled": True, "intent": parsed.intent, **out}
            muted = parsed.sub_action == "MUTE"
            target = None if parsed.target_group_id in ("", "ALL") else parsed.target_group_id
            try:
                res = self.multi_group.set_emergency_mute(group_id=target, muted=muted)
                reply_text = str(res["message"])
            except (LookupError, RuntimeError, ValueError) as exc:
                reply_text = f"⚠️ {exc}"
            out = await self._send_private_reply(uid, reply_text)
            return {"handled": True, "intent": parsed.intent, **out}

        if parsed.intent in {"CONFIRM_MOD", "CANCEL_MOD"}:
            try:
                if parsed.intent == "CONFIRM_MOD":
                    res = await self.moderation_guard.confirm_ticket(
                        parsed.ticket_code, actor_is_master=True
                    )
                else:
                    res = self.moderation_guard.cancel_ticket(
                        parsed.ticket_code, actor_is_master=True
                    )
                reply_text = str(res["message"])
            except (LookupError, PermissionError, ValueError) as exc:
                reply_text = str(exc)
            out = await self._send_private_reply(uid, reply_text)
            return {"handled": True, "intent": parsed.intent, **out}

        if parsed.intent in {"CONFIRM_TICKET", "CANCEL_TICKET", "GROUP_MANAGE", "TODO_CMD"}:
            reply_text = await self._handle_ops_command(parsed, source_raw_msg_id=None)
            out = await self._send_private_reply(uid, reply_text)
            return {"handled": True, "intent": parsed.intent, **out}

        if parsed.intent in {"PUBLISH_QZONE", "CONFIRM_QZONE", "CANCEL_QZONE"}:
            reply_text = await self._handle_private_qzone(event=event, parsed=parsed)
            out = await self._send_private_reply(uid, reply_text)
            return {"handled": True, "intent": parsed.intent, **out}

        if parsed.intent == "WEEKLY_INSIGHT":
            reply_text = await self._handle_private_weekly_insight(parsed=parsed)
            out = await self._send_private_reply(uid, reply_text)
            return {"handled": True, "intent": parsed.intent, **out}

        if parsed.intent == "OWNER_SCHEDULE":
            if self.owner_scheduler is None:
                reply_text = "定时提醒与预约约聊服务暂未装配。"
            else:
                reply_text = self.owner_scheduler.handle_private_command(parsed.query_text)
            out = await self._send_private_reply(uid, reply_text)
            return {"handled": True, "intent": parsed.intent, **out}

        if parsed.intent == "SEARCH_DUAL":
            if not parsed.query_text:
                out = await self._send_private_reply(uid, "请在 `/查灵感` 后输入要查询的关键词。")
                return {"handled": True, "intent": parsed.intent, **out}
            try:
                ret = await self.private_retriever.retrieve(
                    parsed.query_text, top_k=5, search_scope="ALL"
                )
            except (BudgetTrippedError, ProviderUnavailableError) as exc:
                out = await self._send_private_reply(uid, f"💤 双轨检索暂不可用：{exc}")
                return {"handled": True, "intent": parsed.intent, **out}
            if not ret.hits:
                out = await self._send_private_reply(
                    uid, f"🔍 双轨知识库暂未命中与「{parsed.query_text}」相关的记录。"
                )
                return {"handled": True, "intent": parsed.intent, **out}
            lines = [f"🔍 双轨知识库检索结果（共 {len(ret.hits)} 条）："]
            for i, h in enumerate(ret.hits, start=1):
                tag = "[公开]" if h.visibility_scope == "PUBLIC_GROUP" else "[私密]"
                lines.append(f"{i}. {tag} {h.title}（{h.fused_score:.2f}）{h.content[:100]}")
            out = await self._send_private_reply(uid, "\n".join(lines))
            return {"handled": True, "intent": parsed.intent, **out}

        # PRIVATE_QA：将双轨检索注入与 HIGH_IQ_ON_DEMAND 统一纳入预算异常降级防护
        try:
            bundle = await self.injector.build_private_prompt(
                user_id=uid,
                query=parsed.query_text,
                exclude_onebot_msg_id=msg_id,
            )
            self._last_retrieval_ctx[bundle.session_key] = list(bundle.l2_hits[:5])
            llm_res = await self.finops_gateway.call_chat(
                tier="HIGH_IQ_ON_DEMAND",
                module_name="QA_CREATION",
                messages=bundle.messages,
                group_id="",
            )
            reply_text = self._extract_chat_text(llm_res) or "双轨知识库暂未命中直接证据，请补充背景。"
        except (BudgetTrippedError, ProviderUnavailableError) as exc:
            out = await self._send_private_reply(uid, f"💤 预算熔断或模型暂不可用：{exc}")
            return {"handled": True, "intent": parsed.intent, "degraded": True, **out}

        self.injector.window_store.append_turn_pair(
            session_type="QQ_PRIVATE",
            target_id=uid,
            user_content=parsed.query_text,
            assistant_content=reply_text,
            sender_id=uid,
            sender_name=parsed.sender_name or "主人",
            onebot_message_id=msg_id or None,
        )
        out = await self._send_private_reply(uid, reply_text)
        return {"handled": True, "intent": parsed.intent, "bundle_tokens": bundle.token_breakdown, **out}

    async def _handle_private_weekly_insight(self, *, parsed: ParsedOpsIntent) -> str:
        """处理主人私聊 `/洞察` 指令：读取最新周报、触发生成或提交自然语言调权提案。"""
        if self.weekly_insight is None:
            return "每周商情洞察引擎暂未装配。"
        body = parsed.query_text.strip()
        if not body or body in {"查看", "周报", "最新"}:
            reports = self.weekly_insight.list_reports(limit=1)
            if not reports:
                return "📊 暂未生成每周商情洞察。请发送 `/洞察 生成` 立即运行，或前往 Web「每周商情洞察」页配置定时开关。"
            return str(reports[0].get("private_digest_text") or reports[0]["title"])
        if body.startswith(("生成", "运行", "刷新", "跑")):
            rep = await self.weekly_insight.generate_weekly_report(force=True)
            if rep.get("skipped"):
                return f"⏭️ {rep.get('message') or '本周池为空，0-Token 跳过'}"
            return str(rep.get("private_digest_text") or f"已生成最新周报：{rep['title']}")
        try:
            prop = self.weekly_insight.propose_nl_weight_adjustment(
                instruction=body,
                source="QQ_PRIVATE",
                auto_apply=False,
            )
            return (
                f"🎯 已生成雷达权重调整提案（`{prop['proposal_id']}`）：\n"
                f"- {prop['summary']}\n"
                f"- 请前往 Web「每周商情洞察 -> 自然语言调权」确认应用或一键回滚。"
            )
        except (PermissionError, ValueError) as exc:
            return f"⛔ {exc}"

    def _handle_github_arsenal_cmd(
        self,
        parsed: ParsedOpsIntent,
        *,
        default_scope: Literal["PUBLIC_GROUP", "PRIVATE_OWNER"],
        ingest_res: dict[str, Any] | None = None,
    ) -> str:
        """0-Token 处理 /开源 投喂命令：自动执行双层交叉计数并建档任务，返回核对指引。"""
        if self.arsenal_service is None:
            return "开源项目兵器库服务暂未装配。"
        raw_msg_id = (ingest_res or {}).get("raw_message_id")
        body = parsed.query_text.strip()
        if body:
            try:
                job = self.arsenal_service.create_import_job(
                    md_text=body,
                    default_visibility_scope=default_scope,
                    source_channel="QQ_PRIVATE" if default_scope == "PRIVATE_OWNER" else "QQ_GROUP",
                    source_raw_msg_id=raw_msg_id,
                )
                return (
                    f"🧰 已 0-Token 创建 GitHub 开源清单导入任务（{job['job_id']}）：\n"
                    f"- 双层交叉计数：结构条目 {job['structural_count']} / URL {job['url_count']} / "
                    f"候选项目 {job['expected_count']} 项（待补链 {job['missing_url_count']} 项）\n"
                    f"- 默认密级：{job['default_visibility_scope']}，请前往 Web「开源兵器库核对页」确认并分批入库。"
                )
            except ValueError:
                pass
        return (
            "🧰 已收到 `/开源` 指令。请直接附带 `.md` 清单正文/GitHub 链接，或在发送 `.md` 群文件/私聊文件后"
            "前往 Web「开源项目兵器库」一键启用零遗漏双层计数核对。"
        )

    def _handle_correction_command(
        self,
        parsed: ParsedOpsIntent,
        *,
        session_type: Literal["QQ_GROUP", "QQ_PRIVATE"],
    ) -> str:
        """Phase 6 /纠偏 记忆提案入箱：严格校验主人权限，绑定最近一轮上下文并护卫群聊隐私。"""
        if not parsed.is_master:
            return "⛔ 权限不足：仅系统主人可执行 `/纠偏` 记忆提案入箱。"
        if self.memory_proposals is None:
            return _CORRECTION_BOUNDARY_REPLY

        target_id = parsed.group_id if session_type == "QQ_GROUP" else parsed.sender_qq_id
        skey = self.injector.window_store.build_session_key(session_type, target_id)
        turns = self.injector.window_store.load_history(
            session_type=session_type, target_id=target_id
        )
        orig_q = ""
        orig_a = ""
        for idx in range(len(turns) - 1, -1, -1):
            t = turns[idx]
            if not orig_a and t.get("role") == "assistant":
                orig_a = str(t.get("content", ""))
                if idx > 0 and turns[idx - 1].get("role") == "user":
                    orig_q = str(turns[idx - 1].get("content", ""))
                break
        if not orig_q and turns:
            for t in reversed(turns):
                if t.get("role") == "user":
                    orig_q = str(t.get("content", ""))
                    break

        corr_text = parsed.query_text.strip()
        if not corr_text and not orig_a:
            return "请在 `/纠偏` 后填写需要修正的规则或原因，例如：`/纠偏 以后回答先给结论`。"

        title_seed = (corr_text or orig_q or orig_a)[:28]
        prop = self.memory_proposals.create_proposal(
            proposal_source="CHAT_CORRECTION",
            proposed_title=f"对话纠偏：{title_seed}",
            proposed_content=corr_text or f"针对历史回答「{orig_a[:200]}」触发纠偏复盘",
            proposed_layer="L1_SOP",
            proposed_category="SOP_RULE",
            group_id=parsed.group_id,
            original_query=orig_q,
            original_answer=orig_a,
            retrieved_context=self._last_retrieval_ctx.get(skey, []),
        )
        # 群聊严禁泄露冲突 PRIVATE_OWNER 记忆标题或正文，私聊可明确提醒冲突详情
        if session_type == "QQ_GROUP":
            return (
                f"✅ 已将本轮对话现场与纠偏意见送入提案箱（编号：{prop['id']}），"
                "请主人前往 Web 后台「核心记忆 -> 纠偏提案箱」审定。"
            )
        if prop.get("has_conflict") and isinstance(prop.get("conflict_detail"), dict):
            ctitle = str(prop["conflict_detail"].get("existing_title") or "")
            return (
                f"⚠️ 已收入纠偏提案箱（编号：{prop['id']}），检测到与现有规则「{ctitle}」存在冲突标红，"
                "请前往 Web「核心记忆 -> 纠偏提案箱」对比裁决。"
            )
        return f"✅ 已收入纠偏提案箱（编号：{prop['id']}），可在 Web「核心记忆 -> 纠偏提案箱」一键审定。"

    async def _handle_ops_command(
        self, parsed: ParsedOpsIntent, *, source_raw_msg_id: str | None
    ) -> str:
        """统一执行群管、待办与 #Txx 工单指令（硬性门禁 is_master）。"""
        if not parsed.is_master:
            return "⛔ 权限不足：仅主人可执行 `/群管`、`/待办`、`/确认` 或 `/取消` 指令。"

        try:
            if parsed.intent == "CONFIRM_TICKET":
                if not parsed.ticket_code:
                    return "请指定要确认的工单编号，例如：`/确认 #T01`。"
                res = await self.group_manager.confirm_proposal(
                    parsed.ticket_code, actor_is_master=True
                )
                return str(res["message"])

            if parsed.intent == "CANCEL_TICKET":
                if not parsed.ticket_code:
                    return "请指定要取消的工单编号，例如：`/取消 #T01`。"
                res = self.group_manager.cancel_proposal(
                    parsed.ticket_code, actor_is_master=True
                )
                return str(res["message"])

            # 私聊或群聊群管/待办：解析目标群号（多群未指明时请求澄清）
            target_gid, candidates = self.group_manager.resolve_target_group(
                parsed.target_group_id or parsed.group_id
            )
            if target_gid is None:
                if not candidates:
                    return "当前未绑定目标群号，请在指令中附带 `group=群号`。"
                return (
                    "检测到多个已知群聊，请在指令中指定目标群号（例如 `group="
                    f"{candidates[0]}`）：\n候选群号：{', '.join(candidates)}"
                )

            params = dict(parsed.params or {})
            sub = parsed.sub_action

            if sub == "TODO_LIST":
                res = self.group_manager.list_todos(group_id=target_gid, limit=10)
                if not res["items"]:
                    return f"📋 群 {target_gid} 暂无待办事项。"
                lines = [f"📋 群 {target_gid} 待办台账（共 {res['total']} 条）："]
                for item in res["items"]:
                    lines.append(f"- `{item['id']}` [{item['status']}] {item['title']}")
                return "\n".join(lines)

            if sub == "TODO_CREATE":
                title = str(params.get("title", "")).strip()
                if not title:
                    return "请在 `/待办 新增` 后填写待办标题。"
                todo = self.group_manager.create_todo(
                    title=title,
                    group_id=target_gid,
                    source_raw_msg_id=source_raw_msg_id,
                    actor_is_master=True,
                )
                return f"✅ 已记录群 {target_gid} 待办 `{todo['id']}`：{todo['title']}（状态：{todo['status']}）"

            if sub == "TODO_DONE":
                todo = self.group_manager.update_todo_status(
                    str(params.get("todo_id", "")),
                    target_status="DONE",
                    group_id=target_gid,
                    actor_is_master=True,
                )
                return f"✅ 待办 `{todo['id']}` 已标记完成：{todo['title']}"

            if sub == "TODO_CANCEL":
                todo = self.group_manager.update_todo_status(
                    str(params.get("todo_id", "")),
                    target_status="CANCELLED",
                    group_id=target_gid,
                    actor_is_master=True,
                )
                return f"🗑️ 待办 `{todo['id']}` 已取消：{todo['title']}"

            if sub == "HELP":
                return (
                    "可用群管指令（默认生成 5 分钟 `#Txx` 二次确认工单）：\n"
                    "- `/群管 设精华 msg=消息ID`\n"
                    "- `/群管 发公告 公告正文`\n"
                    "- `/群管 群简介草案 [方向描述]`\n"
                    "- `/群管 导出共识文档 [专题名]`\n"
                    "- `/群管 整理群文件 目录名`\n"
                    "- `/群管 删群文件 file=文件ID busid=102`\n"
                    "- `/待办 新增 标题` | `/待办 列表` | `/待办 完成 ID`"
                )

            # 创建 6 类标准群管 5 分钟确认工单
            proposal = self.group_manager.create_proposal(
                action_type=sub,  # type: ignore[arg-type]
                group_id=target_gid,
                payload=params,
                trigger_source="MASTER_CMD",
                actor_is_master=True,
            )
            return (
                f"🎫 已生成群管确认工单 **{proposal['confirm_code']}**（5 分钟内有效）\n"
                f"- 目标群：{target_gid}\n"
                f"- 动作：{proposal['action_label']}\n"
                f"- 确认执行：发送 `/确认 {proposal['confirm_code']}`\n"
                f"- 放弃取消：发送 `/取消 {proposal['confirm_code']}`"
            )
        except (MasterPermissionError, ValueError, LookupError) as exc:
            return str(exc)

    async def _handle_private_backflow(
        self,
        *,
        uid: str,
        parsed: ParsedOpsIntent,
        msg_id: str,
    ) -> str:
        """Phase 7 私聊 `/回流` 0-Token 捕获最近回复或引用消息入私密待审箱。"""
        if not parsed.is_master or self.ingest_service is None:
            return "⛔ 当前无法执行私聊 `/回流`，请确认主人权限与收录服务状态。"

        params = parsed.params or {}
        reply_mid = str(params.get("reply_msg_id") or "").strip()
        target_content = ""
        source_origin = "QQ_PRIVATE_BACKFLOW"

        history = self.injector.window_store.load_history(
            session_type="QQ_PRIVATE",
            target_id=uid,
            exclude_onebot_msg_id=msg_id,
        )
        if reply_mid:
            for turn in reversed(history):
                if str(turn.get("onebot_message_id") or "").strip() == reply_mid:
                    target_content = str(turn.get("content") or "").strip()
                    break
            if not target_content and getattr(self.onebot_adapter, "connected", False):
                try:
                    msg_res = await self.onebot_adapter.call_api("get_msg", {"message_id": reply_mid})
                    data = msg_res.get("data") if isinstance(msg_res.get("data"), dict) else {}
                    target_content = str(data.get("raw_message") or "").strip()
                except (OneBotAPIError, OSError, ValueError):
                    target_content = ""

        if not target_content:
            for turn in reversed(history):
                if turn.get("role") == "assistant" and str(turn.get("content") or "").strip():
                    target_content = str(turn.get("content") or "").strip()
                    break

        note_hint = parsed.query_text.strip()
        if not target_content:
            if len(note_hint) >= 10:
                target_content = note_hint
                note_hint = ""
            else:
                return "ℹ️ 暂无可回流的近期助手回复，请引用目标消息回复 `/回流` 或附带至少 10 字正文。"

        title = note_hint or "私聊创作回流待审条目"
        saved = self.ingest_service.create_backflow_note(
            title=title[:120],
            content=target_content,
            visibility_scope="PRIVATE_OWNER",
            source_type="QQ_PRIVATE",
            sender_qq_id=uid,
            sender_card_snapshot=parsed.sender_name or "主人",
            onebot_message_id=msg_id or None,
            reply_to_msg_id=reply_mid or None,
            suggestion_meta={
                "origin": source_origin,
                "reply_to_msg_id": reply_mid or None,
                "suggested_tags": ["私聊创作回流"],
            },
        )
        if saved.get("duplicate"):
            return "ℹ️ 该条 `/回流` 请求已记录过，无需重复入箱。"
        return (
            f"✅ 已 **0-Token** 将内容回流至私密待审箱（ID: `{saved['raw_message_id']}`，"
            "作用域：`PRIVATE_OWNER`，状态：`UNPROCESSED`），可前往 Web「待审箱」清洗入库。"
        )

    async def _handle_private_qzone(
        self, *, event: dict[str, Any], parsed: ParsedOpsIntent
    ) -> str:
        """响应主人私聊 /发说说、/确认 #Qxx、/取消 #Qxx 指令。"""
        if not parsed.is_master:
            return "⛔ 仅系统主人可指令大肥鱼发布 QQ 空间说说。"
        if self.qzone_service is None:
            return "⛔ QQ 空间发布服务未装配。"

        try:
            if parsed.intent == "CONFIRM_QZONE":
                res = await self.qzone_service.confirm_post(parsed.ticket_code)
                if res["status"] == "PUBLISHED":
                    return (
                        f"✅ 说说已成功发布至 QQ 空间！（确认码 `{res['confirm_code']}`，"
                        f"TID: `{res['qzone_tid']}`，配图 {len(res['media_paths'])} 张，"
                        f"可见性：{'仅自己可见' if res['visibility_mode'] == 'SELF_ONLY' else '好友可见'}）"
                    )
                return (
                    f"⚠️ 空间自动发送未完成（{res.get('error_message') or '协议受限'}），"
                    f"已转人工兜底（ID: `{res['id']}`），可在 Web「QQ空间说说助手」一键复制图文重发。"
                )

            if parsed.intent == "CANCEL_QZONE":
                res = self.qzone_service.cancel_post(parsed.ticket_code)
                return f"🗑️ 已取消说说草稿 {res['confirm_code']}。"

            params = dict(parsed.params or {})
            post = await self.qzone_service.create_post(
                source_channel="QQ_PRIVATE",
                source_prompt=parsed.query_text,
                private_event=event,
                use_ai_rewrite=bool(params.get("ai_rewrite")),
                visibility_mode=params.get("visibility_mode"),
                request_direct_publish=bool(params.get("direct_publish")),
            )
            vis_label = "仅自己可见" if post["visibility_mode"] == "SELF_ONLY" else "全部好友可见"
            img_cnt = len(post.get("media_paths") or [])
            if post["status"] == "PUBLISHED":
                return (
                    f"✅ 已按主人直发授权发布 QQ 空间说说！（TID: `{post['qzone_tid']}`，"
                    f"可见性：{vis_label}，配图 {img_cnt} 张）\n"
                    f"正文：{post['content_text']}"
                )
            if post["status"] == "FALLBACK_MANUAL":
                return (
                    f"⚠️ 本次未能自动直发（{post.get('error_message') or '未连 NapCat'}），"
                    f"已保留草稿与 {img_cnt} 张配图于 Web 后台 `{post['id']}` 供重试或复制手发。"
                )
            downgrade = str(post.get("auto_downgrade_reason") or "").strip()
            prefix_note = f"（{downgrade}）\n" if downgrade else ""
            return (
                f"📝 已生成 QQ 空间说说确认预览 **{post['confirm_code']}**（5 分钟内有效）\n"
                f"{prefix_note}"
                f"- 可见范围：{vis_label} | 配图：{img_cnt} 张"
                f"{' | 已AI润色' if post.get('ai_rewritten') else ''}\n"
                f"- 预览正文：\n{post['content_text'] or '（纯图说说）'}\n"
                f"- 确认发布：回复 `/确认 {post['confirm_code']}`\n"
                f"- 放弃取消：回复 `/取消 {post['confirm_code']}`"
            )
        except (QZonePermissionError, QZoneError, ValueError, LookupError) as exc:
            return f"⛔ {exc}"
