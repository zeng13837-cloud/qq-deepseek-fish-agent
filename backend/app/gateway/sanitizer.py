"""QQ 群聊出口隐私防泄密哨兵（遵守代码铁律 #4：严禁暴露系统预算或私密批注，精准放行公开商业案例数字）。"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

# 1. 系统自身 FinOps 预算/余额/Token 限额强拦截（无论是否含金额数字均拦截）
_SYSTEM_BUDGET_CONTEXT_RE = re.compile(
    r"(?:日预算|日额度|剩余额度|余额|Token\s*上限|已用\s*Token|BUDGET_BLOCKED|finops|今日(?:已)?消费|今日花费|额度不足)",
    re.IGNORECASE,
)
# 2. 疑似系统消费金额表达式（含 ¥ 符号或 "今日/日均 X 元" 且未落在已入库公开商业案例片段中）
_CURRENCY_YUAN_RE = re.compile(r"(?:¥\s*\d+(?:\.\d+)?|\d+(?:\.\d+)?\s*元(?:\b|/|天))", re.IGNORECASE)
_BIZ_CASE_SAFE_RE = re.compile(
    r"(?:万元|万/|降本|增效|营收|创收|客单价|回本周期|ROI|毛利|年省|初期投入|采购投入|商业案例|企业落地)",
    re.IGNORECASE,
)
_PRIVATE_MARKER_RE = re.compile(
    r"(?:\[私密\]|【私密】|PRIVATE_OWNER|private_note_md)",
    re.IGNORECASE,
)
_QQ_NUMBER_RE = re.compile(r"(?<![\d.\-:/a-zA-Z])[1-9]\d{5,10}(?![\d.\-a-zA-Z])")

_FALLBACK_BLOCKED_REPLY = "（内容触发隐私或预算安检拦截，请主人前往私聊或 Web 后台查看）"


@dataclass(frozen=True)
class SanitizeResult:
    """群出口消毒结果。"""

    safe_text: str
    was_blocked: bool
    redacted_qq_count: int
    violations: list[str]


def _has_system_budget_leak(
    text: str,
    allowed_public_snippets: Sequence[str],
) -> bool:
    if _SYSTEM_BUDGET_CONTEXT_RE.search(text):
        return True
    if not _CURRENCY_YUAN_RE.search(text):
        return False

    # 从已检索命中的公开商业案例提取白名单金额表达式，兼容 LLM 改写表述后的正常复用
    allowed_currency_tokens = {
        re.sub(r"\s+", "", tok)
        for pub in allowed_public_snippets
        for tok in _CURRENCY_YUAN_RE.findall(str(pub or ""))
    }
    residual = text
    for pub in allowed_public_snippets:
        cleaned = pub.strip()
        if cleaned and cleaned in residual:
            residual = residual.replace(cleaned, " ")

    # 剥离已授权的公开金额表达式后再次扫描未授权金额
    def _strip_allowed(m: re.Match[str]) -> str:
        norm = re.sub(r"\s+", "", m.group(0))
        return " " if norm in allowed_currency_tokens else m.group(0)

    residual = _CURRENCY_YUAN_RE.sub(_strip_allowed, residual)
    if not _CURRENCY_YUAN_RE.search(residual):
        return False
    # 存在未经白名单授权的 "¥" 直接拦截；若是 "X元/万元" 且处于明确商业案例语境则放行
    if "¥" in residual:
        return not (
            re.search(r"¥\s*\d+(?:\.\d+)?\s*万", residual)
            and _BIZ_CASE_SAFE_RE.search(residual)
        )
    return not _BIZ_CASE_SAFE_RE.search(residual)


def sanitize_group_response(
    text: str,
    forbidden_snippets: Sequence[str] = (),
    *,
    allowed_public_snippets: Sequence[str] = (),
    sensitive_words: Sequence[str] = (),
) -> SanitizeResult:
    """对即将发往 QQ 群的文本进行最后一道安检消毒（0-Token，精准区分系统预算与公开商业数字）。"""
    violations: list[str] = []

    if _has_system_budget_leak(text, allowed_public_snippets):
        violations.append("BUDGET_OR_CURRENCY_LEAK")
    if _PRIVATE_MARKER_RE.search(text):
        violations.append("PRIVATE_MARKER_LEAK")
    for snippet in forbidden_snippets:
        cleaned = snippet.strip()
        if cleaned and cleaned in text:
            violations.append("FORBIDDEN_PRIVATE_SNIPPET")
            break
    low_text = text.lower()
    for word in sensitive_words:
        w = word.strip().lower()
        if w and w in low_text:
            violations.append("SENSITIVE_WORD_LEAK")
            break

    if violations:
        return SanitizeResult(
            safe_text=_FALLBACK_BLOCKED_REPLY,
            was_blocked=True,
            redacted_qq_count=0,
            violations=violations,
        )

    redacted_count = 0

    def _replace_qq(match: re.Match[str]) -> str:
        nonlocal redacted_count
        redacted_count += 1
        return "[QQ已脱敏]"

    safe_text = _QQ_NUMBER_RE.sub(_replace_qq, text)
    return SanitizeResult(
        safe_text=safe_text,
        was_blocked=False,
        redacted_qq_count=redacted_count,
        violations=[],
    )
