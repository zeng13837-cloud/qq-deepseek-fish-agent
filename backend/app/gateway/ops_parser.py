"""Phase 5 0-Token 群聊唤醒与主人指令解析器（严格禁止 import LLM / HTTP）。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal

from app.adapters.onebot_v11 import extract_plain_text, normalize_onebot_segments
from app.pipeline.noise_filter import (
    is_github_arsenal_command,
    is_private_capture_command,
    strip_github_arsenal_prefix,
)

GroupIntentKind = Literal[
    "IGNORE",
    "BUDGET",
    "CONFIRM_TICKET",
    "CANCEL_TICKET",
    "CONFIRM_MOD",
    "CANCEL_MOD",
    "GROUP_MANAGE",
    "TODO_CMD",
    "SEARCH_PUBLIC",
    "GITHUB_ARSENAL",
    "BOUNDARY_CORRECTION",
    "BOUNDARY_ADVISOR",
    "BOUNDARY_BACKFLOW",
    "BOUNDARY_QZONE",
    "BOUNDARY_SCHEDULE",
    "GROUP_QA",
]

PrivateIntentKind = Literal[
    "IGNORE",
    "FORBIDDEN_NON_MASTER",
    "BUDGET",
    "CAPTURE_NOTE",
    "GITHUB_ARSENAL",
    "BACKFLOW_NOTE",
    "CONFIRM_TICKET",
    "CANCEL_TICKET",
    "CONFIRM_MOD",
    "CANCEL_MOD",
    "MUTE_PANIC",
    "PUBLISH_QZONE",
    "CONFIRM_QZONE",
    "CANCEL_QZONE",
    "WEEKLY_INSIGHT",
    "OWNER_SCHEDULE",
    "GROUP_MANAGE",
    "TODO_CMD",
    "SEARCH_DUAL",
    "BOUNDARY_CORRECTION",
    "BOUNDARY_ADVISOR",
    "PRIVATE_QA",
]

_WAKE_PREFIX_RE = re.compile(r"^(?:大肥鱼\s*[，,:：\s]+|@大肥鱼(?:\s+|$))")
_TICKET_CODE_RE = re.compile(r"#?([Tt]\d{1,4})\b")
_MOD_CODE_RE = re.compile(r"#?([Mm]\d{1,4})\b")
_QZONE_CODE_RE = re.compile(r"#?([Qq]\d{1,4})\b")
_GROUP_KV_RE = re.compile(r"(?:group|群号|gid)\s*[=:：]\s*(\d{5,15})", re.IGNORECASE)
_KV_MSG_ID_RE = re.compile(r"(?:msg|msg_id|message_id|消息)\s*[=:：]\s*([a-zA-Z0-9_-]+)", re.IGNORECASE)
_KV_FILE_ID_RE = re.compile(r"(?:file|file_id)\s*[=:：]\s*([^\s]+)", re.IGNORECASE)
_KV_BUSID_RE = re.compile(r"(?:busid)\s*[=:：]\s*(\d+)", re.IGNORECASE)
_BUDGET_PREFIXES = ("/预算",)
_CORRECTION_PREFIXES = ("/纠偏",)
_ADVISOR_PREFIXES = ("/顾问",)
_BACKFLOW_PREFIXES = ("/回流", "回流：", "回流:")
_SEARCH_PREFIXES = ("/查灵感", "/查原始")
_QZONE_PREFIXES = ("/发说说", "/说说", "发说说：", "发说说:")
_INSIGHT_PREFIXES = ("/洞察", "洞察：", "洞察:")
_SCHEDULE_PREFIXES = ("/提醒", "/约聊", "提醒：", "提醒:")
_NATURAL_SCHEDULE_RE = re.compile(
    r"(?:(?:今[早晚]|明天|明[早晚]|后天|每周[一二三四五六日天]|(?:这|本)?周[一二三四五六日天]|每[天日]|\d{1,2}\s*[:：点时]).*(?:提醒我|主动来找我|陪我聊|约好.*聊|问我进度))|(?:^(?:取消|删除|查看|列出)提醒\b)"
)


def normalize_mod_code(raw: str) -> str:
    """将用户输入风控确认码规整为标准大写格式 `#M01`。"""
    cleaned = raw.strip()
    m = _MOD_CODE_RE.search(cleaned)
    if not m:
        return ""
    body = m.group(1).upper()
    digits = body[1:]
    if len(digits) == 1:
        digits = f"0{digits}"
    return f"#M{digits}"


def normalize_qzone_code(raw: str) -> str:
    """将用户输入说说确认码规整为标准大写格式 `#Q01`。"""
    cleaned = raw.strip()
    m = _QZONE_CODE_RE.search(cleaned)
    if not m:
        return ""
    body = m.group(1).upper()
    digits = body[1:]
    if len(digits) == 1:
        digits = f"0{digits}"
    return f"#Q{digits}"


def _parse_qzone_args(body: str) -> tuple[str, dict[str, Any]]:
    """0-Token 提取 /发说说 附带的可选选项（直发 / AI润色 / 仅自己 / 好友可见）。"""
    left = body.strip()
    opts: dict[str, Any] = {
        "direct_publish": False,
        "ai_rewrite": False,
        "visibility_mode": None,
    }
    flag_patterns: list[tuple[str, str, Any]] = [
        (r"(?:^|\s)(?:直发|直接发(?:送|布)?)(?=\s|$)", "direct_publish", True),
        (r"(?:^|\s)(?:ai润色|AI润色|润色|代写)(?=\s|$)", "ai_rewrite", True),
        (r"(?:^|\s)(?:仅自己(?:可见)?|私密说说)(?=\s|$)", "visibility_mode", "SELF_ONLY"),
        (r"(?:^|\s)(?:好友可见|公开说说)(?=\s|$)", "visibility_mode", "FRIENDS_ALL"),
    ]
    for pat, key, val in flag_patterns:
        new_left, n = re.subn(pat, " ", left, flags=re.IGNORECASE)
        if n > 0:
            opts[key] = val
            left = new_left.strip()
    return left.strip(" ：:"), opts


@dataclass(frozen=True)
class ParsedOpsIntent:
    """0-Token 消息路由解析结果 DTO。"""

    channel: Literal["GROUP", "PRIVATE"]
    intent: GroupIntentKind | PrivateIntentKind
    sender_qq_id: str
    sender_name: str
    group_id: str
    is_master: bool
    raw_text: str
    query_text: str
    ticket_code: str = ""
    sub_action: str = ""
    target_group_id: str = ""
    params: dict[str, Any] | None = None


def normalize_ticket_code(raw: str) -> str:
    """将用户输入工单编号规整为标准大写格式 `#T01`。"""
    cleaned = raw.strip()
    m = _TICKET_CODE_RE.search(cleaned)
    if not m:
        return ""
    body = m.group(1).upper()
    digits = body[1:]
    if len(digits) == 1:
        digits = f"0{digits}"
    return f"#T{digits}"


def _extract_reply_message_id(segments: list[dict[str, Any]]) -> str:
    for seg in segments:
        if seg.get("type") == "reply":
            data = seg.get("data") if isinstance(seg.get("data"), dict) else {}
            rid = str(data.get("id", "")).strip()
            if rid:
                return rid
    return ""


def _strip_bot_at_and_wake(
    segments: list[dict[str, Any]],
    plain_text: str,
    bot_qq_id: str,
) -> tuple[bool, str]:
    """检测是否明确 @bot 或以大肥鱼口令唤醒（忽略 @全体成员），并返回剥离前缀后的正文。"""
    at_bot = False
    rebuilt: list[str] = []
    target_bot = str(bot_qq_id).strip()

    for seg in segments:
        seg_type = seg.get("type")
        data = seg.get("data") if isinstance(seg.get("data"), dict) else {}
        if seg_type == "at":
            qq = str(data.get("qq", "")).strip()
            if qq == "all":
                rebuilt.append("@全体成员")
            elif target_bot and qq == target_bot:
                at_bot = True
            else:
                rebuilt.append(f"@{qq}")
        elif seg_type == "text":
            rebuilt.append(str(data.get("text", "")))

    text_no_at = "".join(rebuilt).strip() if rebuilt else plain_text.strip()
    if at_bot:
        # 若同时附带了“大肥鱼，”前缀，一并平滑剥离
        cleaned = _WAKE_PREFIX_RE.sub("", text_no_at, count=1).strip()
        return True, cleaned

    if _WAKE_PREFIX_RE.match(plain_text.strip()):
        cleaned = _WAKE_PREFIX_RE.sub("", plain_text.strip(), count=1).strip()
        return True, cleaned

    return False, plain_text.strip()


def _parse_group_manage_args(
    body: str,
    *,
    default_group_id: str,
    reply_msg_id: str,
) -> tuple[str, str, dict[str, Any]]:
    """解析 /群管 子动作与参数（纯正则，0-Token）。"""
    text_left = body.strip()
    target_group = default_group_id
    m_grp = _GROUP_KV_RE.search(text_left)
    if m_grp:
        target_group = m_grp.group(1)
        text_left = (text_left[: m_grp.start()] + text_left[m_grp.end() :]).strip()

    params: dict[str, Any] = {}
    if reply_msg_id:
        params["message_id"] = reply_msg_id
    m_msg = _KV_MSG_ID_RE.search(text_left)
    if m_msg:
        params["message_id"] = m_msg.group(1)
        text_left = (text_left[: m_msg.start()] + text_left[m_msg.end() :]).strip()
    m_file = _KV_FILE_ID_RE.search(text_left)
    if m_file:
        params["file_id"] = m_file.group(1)
        text_left = (text_left[: m_file.start()] + text_left[m_file.end() :]).strip()
    m_bus = _KV_BUSID_RE.search(text_left)
    if m_bus:
        params["busid"] = int(m_bus.group(1))
        text_left = (text_left[: m_bus.start()] + text_left[m_bus.end() :]).strip()

    # 匹配 6 类标准动作 + 待办动作
    if text_left.startswith(("设精华", "精华")):
        rest = re.sub(r"^(?:设精华|精华)\s*", "", text_left).strip()
        if rest and "message_id" not in params:
            params["message_id"] = rest
        return "SET_ESSENCE", target_group, params

    if text_left.startswith(("发公告", "群公告", "公告")):
        rest = re.sub(r"^(?:发公告|群公告|公告)\s*", "", text_left).strip()
        params["content"] = rest
        return "PUBLISH_ANNOUNCEMENT", target_group, params

    if text_left.startswith(("群简介草案", "群简介", "简介草案")):
        rest = re.sub(r"^(?:群简介草案|群简介|简介草案)\s*", "", text_left).strip()
        params["draft_hint"] = rest
        return "GROUP_INTRO_DRAFT", target_group, params

    if text_left.startswith(("导出共识文档", "导出共识", "共识文档")):
        rest = re.sub(r"^(?:导出共识文档|导出共识|共识文档)\s*", "", text_left).strip()
        params["topic"] = rest
        return "EXPORT_CONSENSUS_DOC", target_group, params

    if text_left.startswith(("整理群文件", "建文件夹", "群文件整理")):
        rest = re.sub(r"^(?:整理群文件|建文件夹|群文件整理)\s*", "", text_left).strip()
        params["folder_name"] = rest or "阶段共识资料"
        return "ORGANIZE_GROUP_FILES", target_group, params

    if text_left.startswith(("删群文件", "删除群文件", "删除文件")):
        rest = re.sub(r"^(?:删群文件|删除群文件|删除文件)\s*", "", text_left).strip()
        if rest and "file_id" not in params:
            params["file_name"] = rest
        return "DELETE_GROUP_FILE", target_group, params

    if text_left.startswith(("加待办", "新增待办", "待办")):
        rest = re.sub(r"^(?:加待办|新增待办|待办)\s*", "", text_left).strip()
        params["title"] = rest
        return "TODO_CREATE", target_group, params

    return "HELP", target_group, {"raw_body": text_left}


def _parse_todo_cmd(body: str, *, default_group_id: str) -> tuple[str, str, dict[str, Any]]:
    text_left = body.strip()
    target_group = default_group_id
    m_grp = _GROUP_KV_RE.search(text_left)
    if m_grp:
        target_group = m_grp.group(1)
        text_left = (text_left[: m_grp.start()] + text_left[m_grp.end() :]).strip()

    if not text_left or text_left in {"列表", "list", "查看"}:
        return "TODO_LIST", target_group, {}
    if text_left.startswith(("完成", "done")):
        target_id = re.sub(r"^(?:完成|done)\s*", "", text_left, flags=re.IGNORECASE).strip()
        return "TODO_DONE", target_group, {"todo_id": target_id}
    if text_left.startswith(("取消", "cancel")):
        target_id = re.sub(r"^(?:取消|cancel)\s*", "", text_left, flags=re.IGNORECASE).strip()
        return "TODO_CANCEL", target_group, {"todo_id": target_id}
    if text_left.startswith(("新增", "添加", "add")):
        title = re.sub(r"^(?:新增|添加|add)\s*", "", text_left, flags=re.IGNORECASE).strip()
        return "TODO_CREATE", target_group, {"title": title}
    return "TODO_CREATE", target_group, {"title": text_left}


def _sender_identity(event: dict[str, Any]) -> tuple[str, str]:
    sender = event.get("sender") if isinstance(event.get("sender"), dict) else {}
    qq = str(event.get("user_id") or sender.get("user_id") or "").strip()
    nick = str(sender.get("card") or sender.get("nickname") or qq).strip()
    return qq, nick


def parse_group_message(
    event: dict[str, Any],
    *,
    bot_qq_id: str,
    master_qq_id: str,
) -> ParsedOpsIntent:
    """解析 OneBot 群聊消息事件，返回严格的 0-Token 路由意图。"""
    qq, nick = _sender_identity(event)
    group_id = str(event.get("group_id", "")).strip()
    is_master = bool(master_qq_id and qq == str(master_qq_id).strip())
    segments = normalize_onebot_segments(event.get("message"))
    plain = extract_plain_text(segments, str(event.get("raw_message", "")))
    reply_msg_id = _extract_reply_message_id(segments)

    if not plain or (bot_qq_id and qq == str(bot_qq_id).strip()):
        return ParsedOpsIntent(
            channel="GROUP",
            intent="IGNORE",
            sender_qq_id=qq,
            sender_name=nick,
            group_id=group_id,
            is_master=is_master,
            raw_text=plain,
            query_text="",
        )

    is_woken, cleaned = _strip_bot_at_and_wake(segments, plain, bot_qq_id)
    stripped = cleaned.strip()

    if stripped.startswith(_BUDGET_PREFIXES):
        return ParsedOpsIntent(
            channel="GROUP",
            intent="BUDGET",
            sender_qq_id=qq,
            sender_name=nick,
            group_id=group_id,
            is_master=is_master,
            raw_text=plain,
            query_text=stripped,
        )

    if stripped.startswith("/确认"):
        arg = stripped[len("/确认") :]
        code = normalize_ticket_code(arg)
        if not code:
            mcode = normalize_mod_code(arg)
            if mcode:
                return ParsedOpsIntent(
                    channel="GROUP",
                    intent="CONFIRM_MOD",
                    sender_qq_id=qq,
                    sender_name=nick,
                    group_id=group_id,
                    is_master=is_master,
                    raw_text=plain,
                    query_text=stripped,
                    ticket_code=mcode,
                    target_group_id=group_id,
                )
        return ParsedOpsIntent(
            channel="GROUP",
            intent="CONFIRM_TICKET",
            sender_qq_id=qq,
            sender_name=nick,
            group_id=group_id,
            is_master=is_master,
            raw_text=plain,
            query_text=stripped,
            ticket_code=code,
            target_group_id=group_id,
        )

    if stripped.startswith("/取消"):
        arg = stripped[len("/取消") :]
        code = normalize_ticket_code(arg)
        if not code:
            mcode = normalize_mod_code(arg)
            if mcode:
                return ParsedOpsIntent(
                    channel="GROUP",
                    intent="CANCEL_MOD",
                    sender_qq_id=qq,
                    sender_name=nick,
                    group_id=group_id,
                    is_master=is_master,
                    raw_text=plain,
                    query_text=stripped,
                    ticket_code=mcode,
                    target_group_id=group_id,
                )
        return ParsedOpsIntent(
            channel="GROUP",
            intent="CANCEL_TICKET",
            sender_qq_id=qq,
            sender_name=nick,
            group_id=group_id,
            is_master=is_master,
            raw_text=plain,
            query_text=stripped,
            ticket_code=code,
            target_group_id=group_id,
        )

    if stripped.startswith("/群管"):
        sub_action, target_grp, params = _parse_group_manage_args(
            stripped[len("/群管") :],
            default_group_id=group_id,
            reply_msg_id=reply_msg_id,
        )
        return ParsedOpsIntent(
            channel="GROUP",
            intent="GROUP_MANAGE",
            sender_qq_id=qq,
            sender_name=nick,
            group_id=group_id,
            is_master=is_master,
            raw_text=plain,
            query_text=stripped,
            sub_action=sub_action,
            target_group_id=target_grp,
            params=params,
        )

    if stripped.startswith("/待办"):
        sub_action, target_grp, params = _parse_todo_cmd(
            stripped[len("/待办") :],
            default_group_id=group_id,
        )
        return ParsedOpsIntent(
            channel="GROUP",
            intent="TODO_CMD",
            sender_qq_id=qq,
            sender_name=nick,
            group_id=group_id,
            is_master=is_master,
            raw_text=plain,
            query_text=stripped,
            sub_action=sub_action,
            target_group_id=target_grp,
            params=params,
        )

    if stripped.startswith(_CORRECTION_PREFIXES):
        corr_body = stripped[len("/纠偏") :].strip()
        return ParsedOpsIntent(
            channel="GROUP",
            intent="BOUNDARY_CORRECTION",
            sender_qq_id=qq,
            sender_name=nick,
            group_id=group_id,
            is_master=is_master,
            raw_text=plain,
            query_text=corr_body,
        )

    if stripped.startswith(_ADVISOR_PREFIXES):
        return ParsedOpsIntent(
            channel="GROUP",
            intent="BOUNDARY_ADVISOR",
            sender_qq_id=qq,
            sender_name=nick,
            group_id=group_id,
            is_master=is_master,
            raw_text=plain,
            query_text=stripped[len("/顾问") :].strip(),
        )

    for q_pfx in _QZONE_PREFIXES:
        if stripped.startswith(q_pfx):
            return ParsedOpsIntent(
                channel="GROUP",
                intent="BOUNDARY_QZONE",
                sender_qq_id=qq,
                sender_name=nick,
                group_id=group_id,
                is_master=is_master,
                raw_text=plain,
                query_text=stripped,
            )

    for s_pfx in _SCHEDULE_PREFIXES:
        if stripped.startswith(s_pfx):
            return ParsedOpsIntent(
                channel="GROUP",
                intent="BOUNDARY_SCHEDULE",
                sender_qq_id=qq,
                sender_name=nick,
                group_id=group_id,
                is_master=is_master,
                raw_text=plain,
                query_text=stripped,
            )

    for i_pfx in _INSIGHT_PREFIXES:
        if stripped.startswith(i_pfx):
            return ParsedOpsIntent(
                channel="PRIVATE",
                intent="WEEKLY_INSIGHT",
                sender_qq_id=qq,
                sender_name=nick,
                group_id="",
                is_master=True,
                raw_text=plain,
                query_text=stripped[len(i_pfx) :].strip(),
            )

    for s_pfx in _SCHEDULE_PREFIXES:
        if stripped.startswith(s_pfx):
            return ParsedOpsIntent(
                channel="PRIVATE",
                intent="OWNER_SCHEDULE",
                sender_qq_id=qq,
                sender_name=nick,
                group_id="",
                is_master=True,
                raw_text=plain,
                query_text=stripped[len(s_pfx) :].strip(),
            )

    if _NATURAL_SCHEDULE_RE.search(stripped):
        return ParsedOpsIntent(
            channel="PRIVATE",
            intent="OWNER_SCHEDULE",
            sender_qq_id=qq,
            sender_name=nick,
            group_id="",
            is_master=True,
            raw_text=plain,
            query_text=stripped,
        )

    for b_pfx in _BACKFLOW_PREFIXES:
        if stripped.startswith(b_pfx):
            return ParsedOpsIntent(
                channel="GROUP",
                intent="BOUNDARY_BACKFLOW",
                sender_qq_id=qq,
                sender_name=nick,
                group_id=group_id,
                is_master=is_master,
                raw_text=plain,
                query_text=stripped[len(b_pfx) :].strip(),
            )

    for pfx in _SEARCH_PREFIXES:
        if stripped.startswith(pfx):
            q = stripped[len(pfx) :].strip()
            return ParsedOpsIntent(
                channel="GROUP",
                intent="SEARCH_PUBLIC",
                sender_qq_id=qq,
                sender_name=nick,
                group_id=group_id,
                is_master=is_master,
                raw_text=plain,
                query_text=q,
            )

    if is_github_arsenal_command(stripped):
        return ParsedOpsIntent(
            channel="GROUP",
            intent="GITHUB_ARSENAL",
            sender_qq_id=qq,
            sender_name=nick,
            group_id=group_id,
            is_master=is_master,
            raw_text=plain,
            query_text=strip_github_arsenal_prefix(stripped),
        )

    if is_woken and stripped:
        return ParsedOpsIntent(
            channel="GROUP",
            intent="GROUP_QA",
            sender_qq_id=qq,
            sender_name=nick,
            group_id=group_id,
            is_master=is_master,
            raw_text=plain,
            query_text=stripped,
        )

    return ParsedOpsIntent(
        channel="GROUP",
        intent="IGNORE",
        sender_qq_id=qq,
        sender_name=nick,
        group_id=group_id,
        is_master=is_master,
        raw_text=plain,
        query_text="",
    )


def parse_private_message(
    event: dict[str, Any],
    *,
    bot_qq_id: str,
    master_qq_id: str,
) -> ParsedOpsIntent:
    """解析 OneBot 私聊消息事件：严禁非主人用户触达私密上下文或指令执行。"""
    qq, nick = _sender_identity(event)
    is_master = bool(master_qq_id and qq == str(master_qq_id).strip())
    segments = normalize_onebot_segments(event.get("message"))
    plain = extract_plain_text(segments, str(event.get("raw_message", "")))
    reply_msg_id = _extract_reply_message_id(segments)

    has_image_seg = any(str(s.get("type") or "").strip() == "image" for s in segments)
    if (not plain and not has_image_seg) or (bot_qq_id and qq == str(bot_qq_id).strip()):
        return ParsedOpsIntent(
            channel="PRIVATE",
            intent="IGNORE",
            sender_qq_id=qq,
            sender_name=nick,
            group_id="",
            is_master=is_master,
            raw_text=plain,
            query_text="",
        )

    if not is_master:
        return ParsedOpsIntent(
            channel="PRIVATE",
            intent="FORBIDDEN_NON_MASTER",
            sender_qq_id=qq,
            sender_name=nick,
            group_id="",
            is_master=False,
            raw_text=plain,
            query_text="",
        )

    stripped = plain.strip()
    for q_pfx in _QZONE_PREFIXES:
        if stripped.startswith(q_pfx):
            q_body, q_opts = _parse_qzone_args(stripped[len(q_pfx) :])
            return ParsedOpsIntent(
                channel="PRIVATE",
                intent="PUBLISH_QZONE",
                sender_qq_id=qq,
                sender_name=nick,
                group_id="",
                is_master=True,
                raw_text=plain,
                query_text=q_body,
                params=q_opts,
            )
    if stripped.startswith(_BUDGET_PREFIXES):
        return ParsedOpsIntent(
            channel="PRIVATE",
            intent="BUDGET",
            sender_qq_id=qq,
            sender_name=nick,
            group_id="",
            is_master=True,
            raw_text=plain,
            query_text=stripped,
        )

    if is_private_capture_command(stripped):
        return ParsedOpsIntent(
            channel="PRIVATE",
            intent="CAPTURE_NOTE",
            sender_qq_id=qq,
            sender_name=nick,
            group_id="",
            is_master=True,
            raw_text=plain,
            query_text=stripped,
        )

    if is_github_arsenal_command(stripped):
        return ParsedOpsIntent(
            channel="PRIVATE",
            intent="GITHUB_ARSENAL",
            sender_qq_id=qq,
            sender_name=nick,
            group_id="",
            is_master=True,
            raw_text=plain,
            query_text=strip_github_arsenal_prefix(stripped),
        )

    if stripped.startswith("/静默"):
        rest = stripped[len("/静默") :].strip()
        m_grp = re.search(r"(\d{5,18})", rest)
        return ParsedOpsIntent(
            channel="PRIVATE",
            intent="MUTE_PANIC",
            sender_qq_id=qq,
            sender_name=nick,
            group_id="",
            is_master=True,
            raw_text=plain,
            query_text=rest,
            sub_action="MUTE",
            target_group_id=m_grp.group(1) if m_grp else "ALL",
        )

    for unmute_pfx in ("/恢复静默", "/解除静默"):
        if stripped.startswith(unmute_pfx):
            rest = stripped[len(unmute_pfx) :].strip()
            m_grp = re.search(r"(\d{5,18})", rest)
            return ParsedOpsIntent(
                channel="PRIVATE",
                intent="MUTE_PANIC",
                sender_qq_id=qq,
                sender_name=nick,
                group_id="",
                is_master=True,
                raw_text=plain,
                query_text=rest,
                sub_action="UNMUTE",
                target_group_id=m_grp.group(1) if m_grp else "ALL",
            )

    if stripped.startswith("/确认"):
        arg = stripped[len("/确认") :]
        code = normalize_ticket_code(arg)
        if not code:
            mcode = normalize_mod_code(arg)
            if mcode:
                return ParsedOpsIntent(
                    channel="PRIVATE",
                    intent="CONFIRM_MOD",
                    sender_qq_id=qq,
                    sender_name=nick,
                    group_id="",
                    is_master=True,
                    raw_text=plain,
                    query_text=stripped,
                    ticket_code=mcode,
                )
            qcode = normalize_qzone_code(arg)
            if qcode:
                return ParsedOpsIntent(
                    channel="PRIVATE",
                    intent="CONFIRM_QZONE",
                    sender_qq_id=qq,
                    sender_name=nick,
                    group_id="",
                    is_master=True,
                    raw_text=plain,
                    query_text=stripped,
                    ticket_code=qcode,
                )
        return ParsedOpsIntent(
            channel="PRIVATE",
            intent="CONFIRM_TICKET",
            sender_qq_id=qq,
            sender_name=nick,
            group_id="",
            is_master=True,
            raw_text=plain,
            query_text=stripped,
            ticket_code=code,
        )

    if stripped.startswith("/取消"):
        arg = stripped[len("/取消") :]
        code = normalize_ticket_code(arg)
        if not code:
            mcode = normalize_mod_code(arg)
            if mcode:
                return ParsedOpsIntent(
                    channel="PRIVATE",
                    intent="CANCEL_MOD",
                    sender_qq_id=qq,
                    sender_name=nick,
                    group_id="",
                    is_master=True,
                    raw_text=plain,
                    query_text=stripped,
                    ticket_code=mcode,
                )
            qcode = normalize_qzone_code(arg)
            if qcode:
                return ParsedOpsIntent(
                    channel="PRIVATE",
                    intent="CANCEL_QZONE",
                    sender_qq_id=qq,
                    sender_name=nick,
                    group_id="",
                    is_master=True,
                    raw_text=plain,
                    query_text=stripped,
                    ticket_code=qcode,
                )
        return ParsedOpsIntent(
            channel="PRIVATE",
            intent="CANCEL_TICKET",
            sender_qq_id=qq,
            sender_name=nick,
            group_id="",
            is_master=True,
            raw_text=plain,
            query_text=stripped,
            ticket_code=code,
        )

    if stripped.startswith("/群管"):
        sub_action, target_grp, params = _parse_group_manage_args(
            stripped[len("/群管") :],
            default_group_id="",
            reply_msg_id=reply_msg_id,
        )
        return ParsedOpsIntent(
            channel="PRIVATE",
            intent="GROUP_MANAGE",
            sender_qq_id=qq,
            sender_name=nick,
            group_id="",
            is_master=True,
            raw_text=plain,
            query_text=stripped,
            sub_action=sub_action,
            target_group_id=target_grp,
            params=params,
        )

    if stripped.startswith("/待办"):
        sub_action, target_grp, params = _parse_todo_cmd(
            stripped[len("/待办") :],
            default_group_id="",
        )
        return ParsedOpsIntent(
            channel="PRIVATE",
            intent="TODO_CMD",
            sender_qq_id=qq,
            sender_name=nick,
            group_id="",
            is_master=True,
            raw_text=plain,
            query_text=stripped,
            sub_action=sub_action,
            target_group_id=target_grp,
            params=params,
        )

    if stripped.startswith(_CORRECTION_PREFIXES):
        corr_body = stripped[len("/纠偏") :].strip()
        return ParsedOpsIntent(
            channel="PRIVATE",
            intent="BOUNDARY_CORRECTION",
            sender_qq_id=qq,
            sender_name=nick,
            group_id="",
            is_master=True,
            raw_text=plain,
            query_text=corr_body,
        )

    for i_pfx in _INSIGHT_PREFIXES:
        if stripped.startswith(i_pfx):
            return ParsedOpsIntent(
                channel="PRIVATE",
                intent="WEEKLY_INSIGHT",
                sender_qq_id=qq,
                sender_name=nick,
                group_id="",
                is_master=True,
                raw_text=plain,
                query_text=stripped[len(i_pfx) :].strip(),
            )

    for s_pfx in _SCHEDULE_PREFIXES:
        if stripped.startswith(s_pfx):
            return ParsedOpsIntent(
                channel="PRIVATE",
                intent="OWNER_SCHEDULE",
                sender_qq_id=qq,
                sender_name=nick,
                group_id="",
                is_master=True,
                raw_text=plain,
                query_text=stripped[len(s_pfx) :].strip(),
            )

    if _NATURAL_SCHEDULE_RE.search(stripped):
        return ParsedOpsIntent(
            channel="PRIVATE",
            intent="OWNER_SCHEDULE",
            sender_qq_id=qq,
            sender_name=nick,
            group_id="",
            is_master=True,
            raw_text=plain,
            query_text=stripped,
        )

    for b_pfx in _BACKFLOW_PREFIXES:
        if stripped.startswith(b_pfx):
            return ParsedOpsIntent(
                channel="PRIVATE",
                intent="BACKFLOW_NOTE",
                sender_qq_id=qq,
                sender_name=nick,
                group_id="",
                is_master=True,
                raw_text=plain,
                query_text=stripped[len(b_pfx) :].strip(),
                params={"reply_msg_id": reply_msg_id} if reply_msg_id else {},
            )

    if stripped.startswith(_ADVISOR_PREFIXES):
        return ParsedOpsIntent(
            channel="PRIVATE",
            intent="BOUNDARY_ADVISOR",
            sender_qq_id=qq,
            sender_name=nick,
            group_id="",
            is_master=True,
            raw_text=plain,
            query_text=stripped[len("/顾问") :].strip(),
        )

    for pfx in _SEARCH_PREFIXES:
        if stripped.startswith(pfx):
            q = stripped[len(pfx) :].strip()
            return ParsedOpsIntent(
                channel="PRIVATE",
                intent="SEARCH_DUAL",
                sender_qq_id=qq,
                sender_name=nick,
                group_id="",
                is_master=True,
                raw_text=plain,
                query_text=q,
            )

    return ParsedOpsIntent(
        channel="PRIVATE",
        intent="PRIVATE_QA",
        sender_qq_id=qq,
        sender_name=nick,
        group_id="",
        is_master=True,
        raw_text=plain,
        query_text=stripped,
    )
