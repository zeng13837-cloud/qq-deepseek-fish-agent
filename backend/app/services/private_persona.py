"""Phase 16 主人私聊专属精细化性格管理服务（<= 250 Tokens 独立精简配额，严守群聊物理零泄露）。"""

from __future__ import annotations

import copy
import threading
from typing import Any, Literal

from app.db.core import CoreDatabaseManager
from app.pipeline.text_utils import TokenEstimator, now_cst_iso
from app.services.account_shield import read_global_pref, write_global_pref

PRIVATE_PERSONA_PREF_KEY = "_private_persona_prefs"
PRIVATE_PERSONA_TOKEN_LIMIT = 250
_MAX_PERSONA_HISTORY = 10

PersonaIntensity = Literal["ADVISOR_ONLY", "BALANCED", "GENTLE_COMPANION"]

_INTENSITY_DESCRIPTIONS: dict[str, str] = {
    "ADVISOR_ONLY": "纯私人幕僚模式：保持高度条理、干练精准、直接切中重点的风险剖析与决策建议，少用寒暄修饰。",
    "BALANCED": "默契均衡模式：探讨工作与架构时保持敏锐条理的私人幕僚感；遇到闲聊、倾诉或深夜时段，自然过渡为温柔有分寸的轻陪伴语气。",
    "GENTLE_COMPANION": "温和轻陪伴模式：在坚持事实溯源铁律前提下，给予温柔细腻、懂分寸的关心陪伴与正向情绪承接，避免说教与机械感。",
}


def default_private_persona_prefs() -> dict[str, Any]:
    """返回私聊专属性格默认结构（严格零 DDL 落于 GLOBAL_OWNER）。"""
    return {
        "enabled": True,
        "style_intensity": "BALANCED",
        "owner_nickname": "主人",
        "schedule_habits": "",
        "emotional_taboos": "",
        "companion_tone_notes": "",
        "version": 1,
        "updated_at": now_cst_iso(),
        "history": [],
    }


def compile_private_persona_prompt(prefs: dict[str, Any]) -> str:
    """将私聊精细性格字段压缩合成为结构化提示词文本（供 <= 250T 配额核算与注入）。"""
    if not prefs.get("enabled", True):
        return ""
    intensity = str(prefs.get("style_intensity") or "BALANCED").upper()
    if intensity not in _INTENSITY_DESCRIPTIONS:
        intensity = "BALANCED"

    lines = [f"- 互动浓度：{_INTENSITY_DESCRIPTIONS[intensity]}"]
    nick = str(prefs.get("owner_nickname") or "").strip()
    if nick:
        lines.append(f"- 专属称呼：{nick}")
    habits = str(prefs.get("schedule_habits") or "").strip()
    if habits:
        lines.append(f"- 作息与协作习惯：{habits}")
    taboos = str(prefs.get("emotional_taboos") or "").strip()
    if taboos:
        lines.append(f"- 绝对情绪雷区：{taboos}")
    tone = str(prefs.get("companion_tone_notes") or "").strip()
    if tone:
        lines.append(f"- 语气分寸补充：{tone}")
    return "\n".join(lines).strip()


def clamp_persona_prompt(
    compiled: str,
    estimator: TokenEstimator,
    *,
    limit: int = PRIVATE_PERSONA_TOKEN_LIMIT,
) -> tuple[str, int, bool]:
    """运行期二次兜底钳位，确保任何情况下绝不挤占 L0 800T 与知识库窗口。"""
    cleaned = compiled.strip()
    if not cleaned:
        return "", 0, False
    tokens = estimator.count_text(cleaned)
    if tokens <= limit:
        return cleaned, tokens, False

    kept_lines: list[str] = []
    for line in cleaned.splitlines():
        candidate = "\n".join([*kept_lines, line]).strip()
        if estimator.count_text(candidate) <= limit:
            kept_lines.append(line)
        else:
            break
    if kept_lines:
        clamped = "\n".join(kept_lines).strip()
        return clamped, estimator.count_text(clamped), True

    # 极端长单行截断保底
    approx_chars = max(24, int(limit * 0.6))
    clamped = f"{cleaned[:approx_chars].rstrip()}…"
    return clamped, estimator.count_text(clamped), True


class PrivatePersonaService:
    """管理主人私聊专属精细性格、<=250 Tokens 配额门禁与历史版本回滚。"""

    def __init__(
        self,
        *,
        core_db: CoreDatabaseManager,
        estimator: TokenEstimator | None = None,
    ) -> None:
        self.core_db = core_db
        self.estimator = estimator or TokenEstimator()
        self._lock = threading.RLock()

    def _normalize(self, raw: dict[str, Any]) -> dict[str, Any]:
        prefs = default_private_persona_prefs()
        prefs.update(raw or {})
        prefs["enabled"] = bool(prefs.get("enabled", True))
        intensity = str(prefs.get("style_intensity") or "BALANCED").upper()
        if intensity not in _INTENSITY_DESCRIPTIONS:
            intensity = "BALANCED"
        prefs["style_intensity"] = intensity
        prefs["owner_nickname"] = str(prefs.get("owner_nickname") or "主人").strip()[:32]
        prefs["schedule_habits"] = str(prefs.get("schedule_habits") or "").strip()[:300]
        prefs["emotional_taboos"] = str(prefs.get("emotional_taboos") or "").strip()[:300]
        prefs["companion_tone_notes"] = str(prefs.get("companion_tone_notes") or "").strip()[:300]
        prefs["version"] = max(1, int(prefs.get("version") or 1))
        hist = prefs.get("history")
        prefs["history"] = hist[-_MAX_PERSONA_HISTORY:] if isinstance(hist, list) else []
        return prefs

    def _to_response(self, prefs: dict[str, Any]) -> dict[str, Any]:
        compiled = compile_private_persona_prompt(prefs)
        token_count = self.estimator.count_text(compiled) if compiled else 0
        history_view = []
        for snap in reversed(prefs.get("history") or []):
            if isinstance(snap, dict):
                history_view.append(
                    {
                        "version": int(snap.get("version") or 1),
                        "style_intensity": str(snap.get("style_intensity") or "BALANCED"),
                        "owner_nickname": str(snap.get("owner_nickname") or ""),
                        "updated_at": snap.get("updated_at"),
                        "reason": str(snap.get("reason") or ""),
                    }
                )
        return {
            "enabled": bool(prefs["enabled"]),
            "style_intensity": prefs["style_intensity"],
            "owner_nickname": prefs["owner_nickname"],
            "schedule_habits": prefs["schedule_habits"],
            "emotional_taboos": prefs["emotional_taboos"],
            "companion_tone_notes": prefs["companion_tone_notes"],
            "version": int(prefs["version"]),
            "updated_at": prefs.get("updated_at"),
            "compiled_prompt": compiled,
            "token_count": token_count,
            "token_limit": PRIVATE_PERSONA_TOKEN_LIMIT,
            "is_over_limit": token_count > PRIVATE_PERSONA_TOKEN_LIMIT,
            "group_chat_zero_leak": True,
            "history": history_view,
        }

    def get_persona(self) -> dict[str, Any]:
        with self._lock:
            raw = read_global_pref(
                self.core_db,
                PRIVATE_PERSONA_PREF_KEY,
                default_private_persona_prefs,
            )
            return self._to_response(self._normalize(raw))

    def update_persona(
        self,
        *,
        enabled: bool | None = None,
        style_intensity: str | None = None,
        owner_nickname: str | None = None,
        schedule_habits: str | None = None,
        emotional_taboos: str | None = None,
        companion_tone_notes: str | None = None,
        reason: str = "",
    ) -> dict[str, Any]:
        with self._lock:
            current = self._normalize(
                read_global_pref(
                    self.core_db,
                    PRIVATE_PERSONA_PREF_KEY,
                    default_private_persona_prefs,
                )
            )
            snapshot = {
                "version": current["version"],
                "enabled": current["enabled"],
                "style_intensity": current["style_intensity"],
                "owner_nickname": current["owner_nickname"],
                "schedule_habits": current["schedule_habits"],
                "emotional_taboos": current["emotional_taboos"],
                "companion_tone_notes": current["companion_tone_notes"],
                "updated_at": current.get("updated_at"),
                "reason": reason.strip() or f"v{current['version']} 变更前自动备份",
            }
            nxt = copy.deepcopy(current)
            if enabled is not None:
                nxt["enabled"] = bool(enabled)
            if style_intensity is not None:
                cand = style_intensity.strip().upper()
                if cand not in _INTENSITY_DESCRIPTIONS:
                    raise ValueError(f"不支持的风格浓度档位: {style_intensity}")
                nxt["style_intensity"] = cand
            if owner_nickname is not None:
                nxt["owner_nickname"] = owner_nickname.strip()[:32]
            if schedule_habits is not None:
                nxt["schedule_habits"] = schedule_habits.strip()[:300]
            if emotional_taboos is not None:
                nxt["emotional_taboos"] = emotional_taboos.strip()[:300]
            if companion_tone_notes is not None:
                nxt["companion_tone_notes"] = companion_tone_notes.strip()[:300]

            nxt = self._normalize(nxt)
            compiled = compile_private_persona_prompt(nxt)
            token_count = self.estimator.count_text(compiled) if compiled else 0
            if token_count > PRIVATE_PERSONA_TOKEN_LIMIT:
                raise ValueError(
                    f"私聊精细性格配额超限（当前 {token_count} Tokens > 上限 {PRIVATE_PERSONA_TOKEN_LIMIT} Tokens），请精简作息或雷区描述后重试"
                )

            history = list(current.get("history") or [])
            history.append(snapshot)
            nxt["history"] = history[-_MAX_PERSONA_HISTORY:]
            nxt["version"] = int(current["version"]) + 1
            nxt["updated_at"] = now_cst_iso()
            write_global_pref(self.core_db, PRIVATE_PERSONA_PREF_KEY, nxt)
            return self._to_response(nxt)

    def rollback_version(self, target_version: int) -> dict[str, Any]:
        with self._lock:
            current = self._normalize(
                read_global_pref(
                    self.core_db,
                    PRIVATE_PERSONA_PREF_KEY,
                    default_private_persona_prefs,
                )
            )
            match = next(
                (
                    h
                    for h in (current.get("history") or [])
                    if isinstance(h, dict) and int(h.get("version") or 0) == int(target_version)
                ),
                None,
            )
            if match is None:
                raise LookupError(f"未找到版本 v{target_version} 的私聊性格快照")
            return self.update_persona(
                enabled=bool(match.get("enabled", True)),
                style_intensity=str(match.get("style_intensity") or "BALANCED"),
                owner_nickname=str(match.get("owner_nickname") or "主人"),
                schedule_habits=str(match.get("schedule_habits") or ""),
                emotional_taboos=str(match.get("emotional_taboos") or ""),
                companion_tone_notes=str(match.get("companion_tone_notes") or ""),
                reason=f"回滚至 v{target_version}",
            )
