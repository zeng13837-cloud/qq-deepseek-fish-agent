"""0-Token 本地正则指令引擎、群双触发防误触与三渠道防死锁解锁（严禁 import LLM）。"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from app.adapters.onebot_v11 import (
    OneBotV11Adapter,
    extract_plain_text,
    normalize_onebot_segments,
)
from app.config import Settings
from app.db.core import CoreDatabaseManager
from app.gateway.budget_repo import (
    ensure_today_budget,
    format_private_budget_receipt,
    get_cst_date_str,
    get_daily_module_breakdown,
    top_up_daily_budget,
)
from app.gateway.sanitizer import sanitize_group_response

_TOP_UP_CNY_RE = re.compile(
    r"(?:追加|充值|加|增加|\+)\s*(?:预算|额度)?\s*(\d+(?:\.\d{1,4})?)\s*元",
    re.IGNORECASE,
)
_TOP_UP_TOKENS_RE = re.compile(
    r"(?:追加|增加|\+)\s*(?:预算|额度)?\s*(\d+)\s*(?:tokens?|token|字)",
    re.IGNORECASE,
)

_PRIVATE_PREFIX_MAP: tuple[tuple[str, str], ...] = (
    ("/记灵感", "FLASH_NOTE"),
    ("/save", "FLASH_NOTE"),
    ("记灵感：", "FLASH_NOTE"),
    ("记灵感:", "FLASH_NOTE"),
    ("/查灵感", "QUERY_KB"),
    ("/查原始", "SEARCH_RAW"),
    ("/纠偏", "CORRECTION"),
    ("/顾问", "TECH_ADVISOR"),
    ("/群管", "GROUP_ADMIN_CMD"),
    ("/预算", "BUDGET_CMD"),
)


@dataclass(frozen=True)
class ParsedGroupCommand:
    """群内双触发规则解析结果。"""

    action: str  # SILENT_IGNORE | GROUP_CHAT_QUERY | BUDGET_CMD | GROUP_ADMIN_CMD | COOLDOWN_SKIPPED | PERMISSION_DENIED
    sender_qq_id: str
    group_id: str
    query_text: str = ""
    budget_op: str | None = None  # STATUS | TOP_UP
    top_up_cny: float = 0.0
    top_up_tokens: int = 0


@dataclass(frozen=True)
class ParsedPrivateCommand:
    """私聊显式前缀防串台路由结果。"""

    action: str  # FLASH_NOTE | QUERY_KB | SEARCH_RAW | CORRECTION | TECH_ADVISOR | GROUP_ADMIN_CMD | BUDGET_CMD | AUTO_INTENT
    prefix: str
    body: str
    budget_op: str | None = None
    top_up_cny: float = 0.0
    top_up_tokens: int = 0


def _parse_budget_args(raw_args: str) -> tuple[str, float, int]:
    """解析 /预算 或 大肥鱼，追加预算 ... 参数，返回 (STATUS|TOP_UP, cny, tokens)。"""
    text = raw_args.strip()
    cny_match = _TOP_UP_CNY_RE.search(text)
    tok_match = _TOP_UP_TOKENS_RE.search(text)
    extra_cny = float(cny_match.group(1)) if cny_match else 0.0
    extra_tokens = int(tok_match.group(1)) if tok_match else 0

    if extra_cny > 0 or extra_tokens > 0:
        return "TOP_UP", extra_cny, extra_tokens
    return "STATUS", 0.0, 0


def _strip_bot_mentions(segments: list[dict[str, Any]], bot_qq_id: str) -> tuple[bool, str]:
    """检测是否明确 @大肥鱼，并返回剥离 @段 后的纯文本。"""
    at_bot = False
    parts: list[str] = []
    for seg in segments:
        seg_type = seg.get("type")
        data = seg.get("data") if isinstance(seg.get("data"), dict) else {}
        if seg_type == "at" and str(data.get("qq", "")).strip() == bot_qq_id:
            at_bot = True
            continue
        if seg_type == "text":
            parts.append(str(data.get("text", "")))
        elif seg_type == "at":
            parts.append(f"@{data.get('qq', '')}")
    return at_bot, "".join(parts).strip()


class CommandParser:
    """严格 0-Token 本地正则指令路由器与防刷冷却器。"""

    def __init__(self, monotonic_clock: Callable[[], float] | None = None) -> None:
        self._clock = monotonic_clock or time.monotonic
        self._at_cooldowns: dict[tuple[str, str], float] = {}

    def parse_group_event(
        self,
        event: dict[str, Any],
        group_profile: dict[str, Any],
        bot_qq_id: str,
        master_qq_id: str,
    ) -> ParsedGroupCommand:
        """执行群内双触发硬规则（@大肥鱼 或 主人显式唤醒/指令），日常讨论一律 SILENT_IGNORE。"""
        group_id = str(event.get("group_id", "")).strip()
        sender_qq = str(event.get("user_id", "")).strip()
        segments = normalize_onebot_segments(event.get("message"))
        plain_text = extract_plain_text(segments, str(event.get("raw_message", ""))).strip()
        is_master = bool(master_qq_id and sender_qq == master_qq_id)

        at_bot, stripped_at_text = _strip_bot_mentions(segments, bot_qq_id)
        if at_bot:
            trigger_mode = str(group_profile.get("at_trigger_mode") or "ALL_COOLDOWN")
            whitelist_raw = group_profile.get("whitelist_qq_ids_json") or "[]"
            whitelist = {str(x) for x in json.loads(whitelist_raw)}

            if trigger_mode == "MASTER_WHITELIST" and not (is_master or sender_qq in whitelist):
                return ParsedGroupCommand(
                    action="PERMISSION_DENIED",
                    sender_qq_id=sender_qq,
                    group_id=group_id,
                )

            if trigger_mode == "ALL_COOLDOWN" and not is_master:
                cooldown_sec = max(0, int(group_profile.get("at_cooldown_sec") or 30))
                key = (group_id, sender_qq)
                now_mono = self._clock()
                last_mono = self._at_cooldowns.get(key)
                if last_mono is not None and (now_mono - last_mono) < cooldown_sec:
                    return ParsedGroupCommand(
                        action="COOLDOWN_SKIPPED",
                        sender_qq_id=sender_qq,
                        group_id=group_id,
                    )

            parsed = self._classify_triggered_text(
                text_body=stripped_at_text,
                sender_qq=sender_qq,
                group_id=group_id,
                is_master=is_master,
                from_at=True,
            )
            if (
                parsed.action == "GROUP_CHAT_QUERY"
                and trigger_mode == "ALL_COOLDOWN"
                and not is_master
            ):
                self._at_cooldowns[(group_id, sender_qq)] = self._clock()
            return parsed

        # 非 @ 场景：仅响应主人显式指令前缀或唤醒词
        if is_master:
            for wake in ("大肥鱼，", "大肥鱼,"):
                if plain_text.startswith(wake):
                    body = plain_text[len(wake) :].strip()
                    return self._classify_triggered_text(
                        text_body=body,
                        sender_qq=sender_qq,
                        group_id=group_id,
                        is_master=True,
                        from_at=False,
                    )
            if plain_text.startswith(("/预算", "/群管")):
                return self._classify_triggered_text(
                    text_body=plain_text,
                    sender_qq=sender_qq,
                    group_id=group_id,
                    is_master=True,
                    from_at=False,
                )

        return ParsedGroupCommand(
            action="SILENT_IGNORE",
            sender_qq_id=sender_qq,
            group_id=group_id,
        )

    @staticmethod
    def _classify_triggered_text(
        text_body: str,
        sender_qq: str,
        group_id: str,
        is_master: bool,
        from_at: bool,
    ) -> ParsedGroupCommand:
        if text_body.startswith(("/预算", "预算", "追加预算", "查预算")) or (
            not from_at
            and ("预算" in text_body or "追加" in text_body)
            and _TOP_UP_CNY_RE.search(text_body)
        ):
            if not is_master:
                return ParsedGroupCommand(
                    action="PERMISSION_DENIED",
                    sender_qq_id=sender_qq,
                    group_id=group_id,
                )
            args = text_body[len("/预算") :].strip() if text_body.startswith("/预算") else text_body
            op, cny, toks = _parse_budget_args(args)
            return ParsedGroupCommand(
                action="BUDGET_CMD",
                sender_qq_id=sender_qq,
                group_id=group_id,
                query_text=text_body,
                budget_op=op,
                top_up_cny=cny,
                top_up_tokens=toks,
            )

        if text_body.startswith("/群管"):
            if not is_master:
                return ParsedGroupCommand(
                    action="PERMISSION_DENIED",
                    sender_qq_id=sender_qq,
                    group_id=group_id,
                )
            return ParsedGroupCommand(
                action="GROUP_ADMIN_CMD",
                sender_qq_id=sender_qq,
                group_id=group_id,
                query_text=text_body[len("/群管") :].strip(),
            )

        return ParsedGroupCommand(
            action="GROUP_CHAT_QUERY",
            sender_qq_id=sender_qq,
            group_id=group_id,
            query_text=text_body,
        )

    @staticmethod
    def parse_private_message(
        sender_qq_id: str,
        raw_text: str,
        master_qq_id: str,
    ) -> ParsedPrivateCommand | None:
        """主人私聊显式前缀防串台路由（0-Token 优先，不识别外部陌生人）。"""
        if not master_qq_id or sender_qq_id.strip() != master_qq_id.strip():
            return None
        text_clean = raw_text.strip()
        for prefix, action in _PRIVATE_PREFIX_MAP:
            if text_clean.startswith(prefix):
                body = text_clean[len(prefix) :].strip()
                if action == "BUDGET_CMD":
                    op, cny, toks = _parse_budget_args(body)
                    return ParsedPrivateCommand(
                        action=action,
                        prefix=prefix,
                        body=body,
                        budget_op=op,
                        top_up_cny=cny,
                        top_up_tokens=toks,
                    )
                return ParsedPrivateCommand(action=action, prefix=prefix, body=body)

        return ParsedPrivateCommand(action="AUTO_INTENT", prefix="", body=text_clean)


class BudgetCommandDispatcher:
    """0-Token 三渠道防死锁预算解锁与隐私回执执行器。"""

    def __init__(
        self,
        core_db: CoreDatabaseManager,
        settings: Settings,
        parser: CommandParser,
        onebot: OneBotV11Adapter | None = None,
        utc_clock: Callable[[], Any] | None = None,
    ) -> None:
        self.core_db = core_db
        self.settings = settings
        self.parser = parser
        self.onebot = onebot
        self._utc_clock = utc_clock

    def _load_group_profile(self, group_id: str) -> dict[str, Any]:
        from sqlalchemy import text

        with self.core_db.session() as session:
            row = session.execute(
                text(
                    "SELECT id, qq_group_id, at_trigger_mode, at_cooldown_sec, whitelist_qq_ids_json "
                    "FROM group_profiles WHERE qq_group_id = :gid OR qq_group_id IS NULL "
                    "ORDER BY CASE WHEN qq_group_id = :gid THEN 0 ELSE 1 END LIMIT 1"
                ),
                {"gid": group_id},
            ).mappings().first()
        return dict(row) if row else {
            "at_trigger_mode": "ALL_COOLDOWN",
            "at_cooldown_sec": 30,
            "whitelist_qq_ids_json": "[]",
        }

    def execute_budget_operation(
        self,
        op: str,
        top_up_cny: float = 0.0,
        top_up_tokens: int = 0,
    ) -> tuple[dict[str, Any], str]:
        """执行 0-Token 预算查询或追加，返回 (结构化预算状态, 私聊明细账单文本)。"""
        if op == "TOP_UP":
            budget = top_up_daily_budget(
                self.core_db,
                self.settings,
                extra_cny=top_up_cny,
                extra_tokens=top_up_tokens,
                clock=self._utc_clock,
            )
            note = "今日临时额度追加已生效"
        else:
            budget = ensure_today_budget(self.core_db, self.settings, clock=self._utc_clock)
            note = "今日预算状态查询"

        breakdown = get_daily_module_breakdown(self.core_db, get_cst_date_str(self._utc_clock))
        receipt = format_private_budget_receipt(budget, breakdown, action_note=note)
        return budget, receipt

    async def dispatch_if_budget_command(self, event: dict[str, Any]) -> dict[str, Any] | None:
        """在 OneBot 事件流中拦截并处理 0-Token 预算指令（熔断时 100% 不死锁）。"""
        if event.get("post_type") != "message":
            return None

        msg_type = str(event.get("message_type", "")).strip()
        master_qq = self.settings.master_qq_id.strip()
        bot_qq = (self.onebot.bot_qq_id if self.onebot and self.onebot.bot_qq_id else self.settings.bot_qq_account).strip()

        if msg_type == "group":
            from sqlalchemy import text

            group_id = str(event.get("group_id", "")).strip()
            allowed_groups = self.settings.resolved_target_group_ids()
            if allowed_groups and group_id not in allowed_groups:
                # 兼容动态从数据库新挂载的群
                with self.core_db.session() as session:
                    found = session.execute(
                        text(
                            "SELECT 1 FROM group_profiles "
                            "WHERE qq_group_id = :gid AND id != 'GLOBAL_OWNER' LIMIT 1"
                        ),
                        {"gid": group_id},
                    ).first()
                if found is None:
                    return None

            profile = self._load_group_profile(group_id)
            parsed = self.parser.parse_group_event(event, profile, bot_qq, master_qq)
            if parsed.action != "BUDGET_CMD":
                return None

            budget, private_receipt = self.execute_budget_operation(
                parsed.budget_op or "STATUS",
                parsed.top_up_cny,
                parsed.top_up_tokens,
            )
            # 代码铁律 #4：群内严禁暴露金额、Token 额度或明细，仅回极简确认，详细账单推送主人私聊
            raw_group_reply = "收到，已恢复就绪" if parsed.budget_op == "TOP_UP" else "收到，明细已私聊汇报"
            sanitized = sanitize_group_response(raw_group_reply)

            if self.onebot and self.onebot.connected:
                await self.onebot.call_api(
                    "send_group_msg",
                    {"group_id": int(group_id), "message": sanitized.safe_text},
                )
                if master_qq:
                    await self.onebot.send_private_msg(master_qq, private_receipt)

            return {
                "channel": "QQ_GROUP",
                "group_reply": sanitized.safe_text,
                "private_receipt": private_receipt,
                "budget": budget,
            }

        if msg_type == "private":
            sender_qq = str(event.get("user_id", "")).strip()
            segments = normalize_onebot_segments(event.get("message"))
            plain_text = extract_plain_text(segments, str(event.get("raw_message", "")))
            parsed_priv = self.parser.parse_private_message(sender_qq, plain_text, master_qq)
            if parsed_priv is None or parsed_priv.action != "BUDGET_CMD":
                return None

            budget, private_receipt = self.execute_budget_operation(
                parsed_priv.budget_op or "STATUS",
                parsed_priv.top_up_cny,
                parsed_priv.top_up_tokens,
            )
            if self.onebot and self.onebot.connected and master_qq:
                await self.onebot.send_private_msg(master_qq, private_receipt)

            return {
                "channel": "QQ_PRIVATE",
                "private_receipt": private_receipt,
                "budget": budget,
            }

        return None
