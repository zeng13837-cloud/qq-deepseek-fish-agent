"""0-Token 本地指令标记与正则降噪过滤器（原文永不删除，仅打标防污染）。"""

from __future__ import annotations

import re
from typing import Any

_SYSTEM_COMMAND_PREFIXES = (
    "/预算",
    "/群管",
    "/确认",
    "/取消",
    "/待办",
    "/记灵感",
    "/查灵感",
    "/查原始",
    "/纠偏",
    "/顾问",
    "/回流",
    "回流：",
    "回流:",
    "/发说说",
    "发说说：",
    "发说说:",
    "/开源",
    "开源：",
    "开源:",
    "/静默",
    "/恢复静默",
    "/解除静默",
    "大肥鱼，",
    "大肥鱼,",
    "大肥鱼 ",
    "大肥鱼：",
    "大肥鱼:",
    "@大肥鱼",
)

_MEANINGFUL_SEGMENT_TYPES = frozenset(
    {"image", "file", "json", "xml", "forward", "record", "video"}
)

_TRIVIAL_NOISE_RE = re.compile(
    r"^(?:\+1|1+|收到|好的|好哒|行|ok+|okk+|确实|牛+|赞+|谢谢|感谢|哈哈+|呵呵+|嘿嘿+|嗯+|哦+|草|6+|[\W_]+)$",
    re.IGNORECASE,
)


def is_system_command_text(plain_text: str) -> bool:
    """判断文本是否为系统指令/唤醒命令，用于从灵感资产流中隔离。"""
    stripped = plain_text.strip()
    if not stripped:
        return False
    return any(stripped.startswith(prefix) for prefix in _SYSTEM_COMMAND_PREFIXES)


def is_private_capture_command(plain_text: str) -> bool:
    """判断主人私聊消息是否带有明确的闪念记录指令前缀。"""
    stripped = plain_text.strip()
    return stripped.startswith(("/记灵感", "/save", "记灵感：", "记灵感:"))


def strip_private_capture_prefix(plain_text: str) -> str:
    """移除私聊 /记灵感 前缀，保留实际闪念正文。"""
    stripped = plain_text.strip()
    for prefix in ("/记灵感", "/save", "记灵感：", "记灵感:"):
        if stripped.startswith(prefix):
            return stripped[len(prefix) :].strip()
    return stripped


def is_github_arsenal_command(plain_text: str) -> bool:
    """判断消息是否带有显式 GitHub 开源兵器库投喂前缀。"""
    stripped = plain_text.strip()
    return stripped.startswith(("/开源", "开源：", "开源:"))


def strip_github_arsenal_prefix(plain_text: str) -> str:
    """移除 /开源 前缀，保留附带的 Markdown 或仓库链接正文。"""
    stripped = plain_text.strip()
    for prefix in ("/开源", "开源：", "开源:"):
        if stripped.startswith(prefix):
            return stripped[len(prefix) :].strip()
    return stripped


def is_local_noise_segments(plain_text: str, segments: list[dict[str, Any]]) -> bool:
    """保守判断是否为纯表情/水话/无意义复读；包含媒体、文件或卡片时一律保留。"""
    for seg in segments:
        if seg.get("type") in _MEANINGFUL_SEGMENT_TYPES:
            return False

    cleaned = re.sub(r"\s+", "", plain_text)
    if not cleaned:
        return True
    return bool(_TRIVIAL_NOISE_RE.match(cleaned))
