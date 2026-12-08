"""Phase 11 可定制「白盒学习手动 / 非重点轻内容低成本半自动」分流规则服务。

零 DDL 落地于 group_profiles.dynamic_schema_json["_ingest_rules"]，
所有半自动处理条目完整保留处理轨迹（trace），支持后续白盒显微镜解剖复盘。
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from sqlalchemy import text

from app.db.core import CoreDatabaseManager
from app.db.init_db import DEFAULT_PROFILE_ID
from app.gateway.finops_breaker import FinOpsGateway
from app.pipeline.card_unpacker import detect_platform
from app.pipeline.text_utils import now_cst_iso

_VALID_CHANNELS = frozenset({"MANUAL_WHITEBOX", "LOW_COST_HALF_AUTO"})


def default_ingest_rules() -> dict[str, Any]:
    """默认以白盒手动学习为主通道，同时预置可扩展的轻内容半自动分流规则结构。"""
    return {
        "default_channel": "MANUAL_WHITEBOX",
        "half_auto_prefer_free_model": True,
        "rules": [],
    }


def _safe_json_dict(raw: Any) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(str(raw))
        return parsed if isinstance(parsed, dict) else {}
    except ValueError:
        return {}


class IngestRulesService:
    """管理单群差异化分流规则，并执行保留轨迹的低成本半自动初筛。"""

    def __init__(
        self,
        *,
        core_db: CoreDatabaseManager,
        finops: FinOpsGateway | None = None,
    ) -> None:
        self.core_db = core_db
        self.finops = finops

    def get_rules(self, profile_id: str = DEFAULT_PROFILE_ID) -> dict[str, Any]:
        with self.core_db.profile_lock, self.core_db.session() as session:
            row = session.execute(
                text("SELECT id, group_name, dynamic_schema_json FROM group_profiles WHERE id = :pid"),
                {"pid": profile_id},
            ).mappings().first()
        if row is None:
            raise ValueError(f"未找到群配置记录: {profile_id}")
        dyn = _safe_json_dict(row["dynamic_schema_json"])
        raw_rules = dyn.get("_ingest_rules")
        cfg = default_ingest_rules()
        if isinstance(raw_rules, dict):
            if raw_rules.get("default_channel") in _VALID_CHANNELS:
                cfg["default_channel"] = raw_rules["default_channel"]
            if "half_auto_prefer_free_model" in raw_rules:
                cfg["half_auto_prefer_free_model"] = bool(raw_rules["half_auto_prefer_free_model"])
            if isinstance(raw_rules.get("rules"), list):
                cfg["rules"] = [r for r in raw_rules["rules"] if isinstance(r, dict)]
        return {"profile_id": row["id"], "group_name": row["group_name"], **cfg}

    def update_rules(
        self,
        *,
        profile_id: str = DEFAULT_PROFILE_ID,
        default_channel: str = "MANUAL_WHITEBOX",
        half_auto_prefer_free_model: bool = True,
        rules: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        if default_channel not in _VALID_CHANNELS:
            raise ValueError(f"非法默认分流通道: {default_channel}")

        normalized_rules: list[dict[str, Any]] = []
        for idx, r in enumerate(rules or []):
            action = str(r.get("action") or "MANUAL_WHITEBOX")
            if action not in _VALID_CHANNELS:
                raise ValueError(f"规则 #{idx + 1} 包含非法分流动作: {action}")
            normalized_rules.append(
                {
                    "id": str(r.get("id") or f"rule_{uuid.uuid4().hex[:8]}"),
                    "name": str(r.get("name") or f"分流规则_{idx + 1}")[:80],
                    "enabled": bool(r.get("enabled", True)),
                    "source_group_ids": [str(g).strip() for g in (r.get("source_group_ids") or []) if str(g).strip()],
                    "content_types": [str(c).strip().upper() for c in (r.get("content_types") or []) if str(c).strip()],
                    "platforms": [str(p).strip().lower() for p in (r.get("platforms") or []) if str(p).strip()],
                    "topic_keywords": [str(k).strip() for k in (r.get("topic_keywords") or []) if str(k).strip()],
                    "action": action,
                }
            )

        payload = {
            "default_channel": default_channel,
            "half_auto_prefer_free_model": bool(half_auto_prefer_free_model),
            "rules": normalized_rules,
        }
        now_iso = now_cst_iso()
        with self.core_db.profile_lock, self.core_db.session() as session:
            row = session.execute(
                text("SELECT dynamic_schema_json FROM group_profiles WHERE id = :pid"),
                {"pid": profile_id},
            ).first()
            if row is None:
                raise ValueError(f"未找到群配置记录: {profile_id}")
            dyn = _safe_json_dict(row[0])
            dyn["_ingest_rules"] = payload
            session.execute(
                text(
                    "UPDATE group_profiles SET dynamic_schema_json = :dyn, updated_at = :ts WHERE id = :pid"
                ),
                {"dyn": json.dumps(dyn, ensure_ascii=False), "ts": now_iso, "pid": profile_id},
            )
        return self.get_rules(profile_id)

    def evaluate_message(self, raw_msg_id: str, *, profile_id: str | None = None) -> dict[str, Any]:
        """0-Token 评估单条原始消息应走「白盒学习手动」还是「轻内容半自动」通道。"""
        with self.core_db.session() as session:
            msg = session.execute(
                text("SELECT * FROM raw_messages WHERE id = :id"),
                {"id": raw_msg_id},
            ).mappings().first()
            if msg is None:
                raise ValueError(f"未找到原始消息: {raw_msg_id}")
            atts = session.execute(
                text("SELECT attachment_type, normalized_url, original_filename FROM raw_attachments WHERE raw_message_id = :id"),
                {"id": raw_msg_id},
            ).mappings().all()

        target_pid = profile_id or str(msg["profile_id"] or DEFAULT_PROFILE_ID)
        cfg = self.get_rules(target_pid)
        group_id = str(msg["group_id"] or "")
        plain_text = str(msg["plain_text"] or "")
        cards = json.loads(msg["unpacked_cards_json"] or "[]")

        content_types = {str(a["attachment_type"]) for a in atts}
        if not content_types:
            content_types.add("TEXT")
        platforms: set[str] = set()
        for c in cards:
            if isinstance(c, dict) and c.get("platform"):
                platforms.add(str(c["platform"]).lower())
        for a in atts:
            if a.get("normalized_url"):
                plat, _ = detect_platform(url=str(a["normalized_url"]))
                platforms.add(plat)

        matched_rule: dict[str, Any] | None = None
        for rule in cfg["rules"]:
            if not rule.get("enabled", True):
                continue
            r_groups = rule.get("source_group_ids") or []
            if r_groups and group_id not in r_groups:
                continue
            r_types = rule.get("content_types") or []
            if r_types and not (content_types & set(r_types)):
                continue
            r_plats = rule.get("platforms") or []
            if r_plats and not (platforms & set(r_plats)):
                continue
            r_kws = rule.get("topic_keywords") or []
            if r_kws and not any(kw.lower() in plain_text.lower() for kw in r_kws):
                continue
            matched_rule = rule
            break

        channel = matched_rule["action"] if matched_rule else cfg["default_channel"]
        return {
            "raw_msg_id": raw_msg_id,
            "profile_id": target_pid,
            "channel": channel,
            "matched_rule_id": matched_rule["id"] if matched_rule else None,
            "matched_rule_name": matched_rule["name"] if matched_rule else "默认白盒基线",
            "detected_content_types": sorted(content_types),
            "detected_platforms": sorted(platforms),
        }

    async def process_half_auto(
        self,
        raw_msg_ids: list[str],
        *,
        profile_id: str = DEFAULT_PROFILE_ID,
        force: bool = False,
    ) -> dict[str, Any]:
        """对命中半自动规则的轻内容执行低成本摘要并保留完整可解剖轨迹（[半自动待核]）。"""
        processed: list[dict[str, Any]] = []
        skipped_manual: list[str] = []

        for mid in raw_msg_ids:
            ev = self.evaluate_message(mid, profile_id=profile_id)
            if not force and ev["channel"] != "LOW_COST_HALF_AUTO":
                skipped_manual.append(mid)
                continue

            with self.core_db.session() as session:
                row = session.execute(
                    text("SELECT id, group_id, plain_text, unpacked_cards_json FROM raw_messages WHERE id = :id"),
                    {"id": mid},
                ).mappings().first()
            if row is None:
                continue

            plain = str(row["plain_text"] or "").strip()
            cards = json.loads(row["unpacked_cards_json"] or "[]")
            card_hint = ""
            if cards and isinstance(cards[0], dict):
                card_hint = f"[{cards[0].get('platform_label', '')}] {cards[0].get('title', '')}".strip()

            trace: list[dict[str, Any]] = [
                {
                    "step": "rule_routing",
                    "at": now_cst_iso(),
                    "channel": "LOW_COST_HALF_AUTO",
                    "matched_rule": ev["matched_rule_name"],
                    "platforms": ev["detected_platforms"],
                    "content_types": ev["detected_content_types"],
                }
            ]

            summary_text = f"[半自动待核] {card_hint or plain[:120]}"
            suggested_topic = "轻内容摘要"
            suggested_tags = list(ev["detected_platforms"][:3])
            billing: dict[str, Any] | None = None

            if self.finops is not None and (plain or card_hint):
                msgs = [
                    {
                        "role": "system",
                        "content": (
                            "请对以下群内轻内容做不超过 80 字的中文客观摘要，输出严格 JSON："
                            '{"summary": "...", "topic": "...", "tags": ["..."]}'
                        ),
                    },
                    {"role": "user", "content": f"{card_hint}\n{plain}"[:1200]},
                ]
                resp = await self.finops.call_chat(
                    tier="ECONOMY_FREE",
                    module_name="SCREENING",
                    messages=msgs,
                    group_id=str(row["group_id"] or ""),
                    temperature=0.1,
                )
                billing = resp.get("billing")
                choices = resp.get("data", {}).get("choices") or []
                reply = ""
                if choices and isinstance(choices[0], dict):
                    reply = str((choices[0].get("message") or {}).get("content", "")).strip()
                try:
                    parsed_obj = json.loads(reply.strip("` \n").removeprefix("json").strip())
                    if isinstance(parsed_obj, dict):
                        summary_text = f"[半自动待核] {str(parsed_obj.get('summary') or reply)[:160]}"
                        suggested_topic = str(parsed_obj.get("topic") or suggested_topic)
                        if isinstance(parsed_obj.get("tags"), list):
                            suggested_tags = [str(t) for t in parsed_obj["tags"][:5]]
                except ValueError:
                    if reply:
                        summary_text = f"[半自动待核] {reply[:160]}"
                trace.append(
                    {
                        "step": "economy_llm_summary",
                        "at": now_cst_iso(),
                        "provider_id": (billing or {}).get("provider_id"),
                        "model_name": (billing or {}).get("model_name"),
                        "total_tokens": (billing or {}).get("total_tokens", 0),
                    }
                )

            suggestion_payload = {
                "id": mid,
                "processing_mode": "LOW_COST_HALF_AUTO",
                "badge": "[半自动待核]",
                "topic": suggested_topic,
                "summary": summary_text,
                "tags": suggested_tags,
                "trace": trace,
            }
            now_iso = now_cst_iso()
            with self.core_db.session() as session:
                session.execute(
                    text(
                        """
                        UPDATE raw_messages
                        SET status = 'AI_SCREENED',
                            screen_suggestion_json = :sug,
                            updated_at = :ts
                        WHERE id = :id
                        """
                    ),
                    {"sug": json.dumps(suggestion_payload, ensure_ascii=False), "ts": now_iso, "id": mid},
                )
            processed.append({"raw_msg_id": mid, "suggestion": suggestion_payload, "billing": billing})

        return {
            "processed_count": len(processed),
            "processed": processed,
            "skipped_manual_count": len(skipped_manual),
            "skipped_manual_ids": skipped_manual,
        }

    def get_processing_trace(self, raw_msg_id: str) -> dict[str, Any]:
        """只读读取单条消息的分流判定与半自动处理轨迹，供白盒实验室解剖复盘。"""
        with self.core_db.session() as session:
            row = session.execute(
                text(
                    "SELECT id, status, is_local_noise, is_system_command, "
                    "unpacked_cards_json, screen_suggestion_json, created_at, updated_at "
                    "FROM raw_messages WHERE id = :id"
                ),
                {"id": raw_msg_id},
            ).mappings().first()
        if row is None:
            raise ValueError(f"未找到原始消息: {raw_msg_id}")
        sug = json.loads(row["screen_suggestion_json"] or "{}") if row["screen_suggestion_json"] else {}
        ev = self.evaluate_message(raw_msg_id)
        return {
            "raw_msg_id": raw_msg_id,
            "status": row["status"],
            "is_local_noise": bool(row["is_local_noise"]),
            "is_system_command": bool(row["is_system_command"]),
            "evaluated_channel": ev["channel"],
            "matched_rule_name": ev["matched_rule_name"],
            "processing_mode": sug.get("processing_mode", "MANUAL_WHITEBOX"),
            "trace": sug.get("trace") or [],
            "suggestion": sug,
        }
