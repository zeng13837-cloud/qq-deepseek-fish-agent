"""第 2 段管线：情报关注雷达引导的纯文字批处理初筛器（绝不篡改原始正文）。"""

from __future__ import annotations

import json
import re
import uuid
from typing import Any

from sqlalchemy import text

from app.db.core import CoreDatabaseManager
from app.db.init_db import DEFAULT_PROFILE_ID
from app.gateway.finops_breaker import FinOpsGateway
from app.pipeline.contracts import CleanerProtocol, ScreenOutput
from app.pipeline.text_utils import now_cst_iso

_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


def _extract_json_suggestions(raw_reply: str) -> list[dict[str, Any]]:
    """容错解析模型返回的 JSON 建议数组，解析失败时返回空列表交由兜底封装。"""
    cleaned = raw_reply.strip()
    fence_match = _FENCE_RE.search(cleaned)
    if fence_match:
        cleaned = fence_match.group(1).strip()
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        return []
    if isinstance(parsed, list):
        return [x for x in parsed if isinstance(x, dict)]
    if isinstance(parsed, dict):
        items = parsed.get("items") or parsed.get("suggestions") or [parsed]
        return [x for x in items if isinstance(x, dict)]
    return []


class RadarBatchCleaner(CleanerProtocol):
    """结合情报关注雷达对有效纯文字消息做经济层批量初筛，严格保留原始证据不变。"""

    def __init__(self, core_db: CoreDatabaseManager, finops: FinOpsGateway) -> None:
        self.core_db = core_db
        self.finops = finops

    async def screen_messages(
        self, raw_msg_ids: list[str], profile_id: str = DEFAULT_PROFILE_ID
    ) -> ScreenOutput:
        clean_ids = [mid.strip() for mid in raw_msg_ids if mid and mid.strip()]
        batch_id = f"scr_{uuid.uuid4().hex[:12]}"
        if not clean_ids:
            return ScreenOutput(
                batch_id=batch_id,
                skipped=True,
                reason="NO_VALID_MESSAGES",
                processed_count=0,
            )

        with self.core_db.session() as session:
            prof = session.execute(
                text("SELECT attention_radar_json, qq_group_id FROM group_profiles WHERE id = :pid"),
                {"pid": profile_id},
            ).mappings().first()
            radar = json.loads(prof["attention_radar_json"] or "{}") if prof else {}
            group_id = str(prof["qq_group_id"] or "") if prof else ""

            ph = ",".join(f":id_{i}" for i in range(len(clean_ids)))
            params = {f"id_{i}": mid for i, mid in enumerate(clean_ids)}
            rows = session.execute(
                text(
                    f"""
                    SELECT id, plain_text, sender_card_snapshot, unpacked_cards_json
                    FROM raw_messages
                    WHERE id IN ({ph})
                      AND status = 'UNPROCESSED'
                      AND is_system_command = 0
                      AND is_local_noise = 0
                      AND is_recalled = 0
                    ORDER BY msg_timestamp ASC
                    """
                ),
                params,
            ).mappings().all()

        valid_rows = [dict(r) for r in rows if str(r["plain_text"] or "").strip()]
        if not valid_rows:
            return ScreenOutput(
                batch_id=batch_id,
                skipped=True,
                reason="NO_VALID_MESSAGES",
                processed_count=0,
            )

        suggestions_map: dict[str, dict[str, Any]] = {}
        total_billing: dict[str, Any] = {
            "calls": 0,
            "total_tokens": 0,
            "cost_cny": 0.0,
        }

        batch_size = 15
        for start in range(0, len(valid_rows), batch_size):
            chunk_rows = valid_rows[start : start + batch_size]
            messages_prompt = self._build_screening_prompt(radar, chunk_rows)
            resp = await self.finops.call_chat(
                tier="ECONOMY_FREE",
                module_name="SCREENING",
                messages=messages_prompt,
                group_id=group_id,
                temperature=0.1,
            )
            billing = resp.get("billing") or {}
            total_billing["calls"] += 1
            total_billing["total_tokens"] += int(billing.get("total_tokens") or 0)
            total_billing["cost_cny"] = round(
                total_billing["cost_cny"] + float(billing.get("cost_cny") or 0.0), 6
            )

            choices = resp.get("data", {}).get("choices") or []
            reply_content = ""
            if choices and isinstance(choices[0], dict):
                reply_content = str((choices[0].get("message") or {}).get("content", ""))

            parsed_items = _extract_json_suggestions(reply_content)
            by_id = {str(item.get("id", "")): item for item in parsed_items if item.get("id")}

            batch_suggestions: dict[str, dict[str, Any]] = {}
            for row in chunk_rows:
                mid = str(row["id"])
                suggestion = by_id.get(mid)
                if suggestion is None:
                    suggestion = {
                        "id": mid,
                        "relevance": "MEDIUM",
                        "topic": (radar.get("topics") or ["待归类"])[0]
                        if isinstance(radar.get("topics"), list) and radar.get("topics")
                        else "待归类",
                        "summary": reply_content[:200] or str(row["plain_text"])[:120],
                        "tags": [],
                        "todo_candidate": False,
                    }
                suggestions_map[mid] = suggestion
                batch_suggestions[mid] = suggestion

            # 每批调用成功后即时落盘，防止后续批熔断或网络异常导致前序结果丢失
            now_iso = now_cst_iso()
            with self.core_db.session() as session:
                for mid, sug in batch_suggestions.items():
                    session.execute(
                        text(
                            """
                            UPDATE raw_messages
                            SET status = 'AI_SCREENED',
                                screen_batch_id = :bid,
                                screen_suggestion_json = :sug,
                                updated_at = :now_iso
                            WHERE id = :mid AND status = 'UNPROCESSED'
                            """
                        ),
                        {
                            "bid": batch_id,
                            "sug": json.dumps(sug, ensure_ascii=False),
                            "now_iso": now_iso,
                            "mid": mid,
                        },
                    )

        return ScreenOutput(
            batch_id=batch_id,
            skipped=False,
            reason="SCREENED",
            processed_count=len(suggestions_map),
            suggestions_by_msg_id=suggestions_map,
            billing=total_billing,
        )

    @staticmethod
    def _build_screening_prompt(
        radar: dict[str, Any], rows: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        radar_desc = json.dumps(
            {
                "topics": radar.get("topics") or [],
                "keywords": radar.get("keywords") or [],
                "focus_directions": radar.get("focus_directions") or [],
                "exclude_terms": radar.get("exclude_terms") or [],
            },
            ensure_ascii=False,
        )
        msg_items = [
            {
                "id": str(r["id"]),
                "sender": str(r["sender_card_snapshot"] or "群友"),
                "text": str(r["plain_text"])[:800],
            }
            for r in rows
        ]
        system_msg = (
            "你是大肥鱼情报初筛助手。请严格依据【情报关注雷达】评估每条原始消息，输出纯 JSON 数组，"
            "每项包含字段: id, relevance(HIGH/MEDIUM/LOW), topic, summary, tags(字符串列表), todo_candidate(bool)。"
        )
        user_msg = (
            f"【情报关注雷达】\n{radar_desc}\n\n"
            f"【待初筛消息】\n{json.dumps(msg_items, ensure_ascii=False)}"
        )
        return [
            {"role": "system", "content": system_msg},
            {"role": "user", "content": user_msg},
        ]
