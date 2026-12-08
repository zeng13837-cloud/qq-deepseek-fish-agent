"""Phase 7 灵感专题聚合看板、多卡组合创作（含混选隐私强制锁定）与 0-Token 待审箱回流服务。"""

from __future__ import annotations

import json
import math
from typing import Any, Literal

from sqlalchemy import text

from app.config import Settings
from app.db.core import CoreDatabaseManager
from app.db.init_db import DEFAULT_PROFILE_ID
from app.db.vectors import VisibilityScope
from app.gateway.budget_repo import ensure_today_budget
from app.gateway.finops_breaker import FinOpsGateway
from app.pipeline.contracts import ApprovalRequiredError, RetrieverProtocol, SearchScope
from app.pipeline.text_utils import (
    TokenEstimator,
    build_fts5_match_query,
    phase_relation_for,
)
from app.services.ingest import IngestService

ComposeGoal = Literal["outline", "draft", "comparison"]


class InspirationBoardService:
    """实现灵感看板多维检索、专题聚合、多卡勾选组合创作与 Web 回流待审箱。"""

    def __init__(
        self,
        *,
        core_db: CoreDatabaseManager,
        settings: Settings,
        private_retriever: RetrieverProtocol,
        finops_gateway: FinOpsGateway,
        ingest_service: IngestService,
    ) -> None:
        self.core_db = core_db
        self.settings = settings
        self.private_retriever = private_retriever
        self.finops = finops_gateway
        self.ingest = ingest_service
        self.estimator = getattr(finops_gateway, "estimator", None) or TokenEstimator()

    def _get_phase_context(self) -> tuple[str, list[str]]:
        with self.core_db.session() as session:
            prof = session.execute(
                text(
                    "SELECT active_phase, inherited_phases_json "
                    "FROM group_profiles WHERE id = :pid LIMIT 1"
                ),
                {"pid": DEFAULT_PROFILE_ID},
            ).mappings().first()
        if not prof:
            return "INCUBATION", []
        active = str(prof["active_phase"] or "INCUBATION").strip() or "INCUBATION"
        try:
            raw = json.loads(str(prof["inherited_phases_json"] or "[]"))
            inh = [
                str(x).strip()
                for x in (raw if isinstance(raw, list) else [])
                if str(x).strip() and str(x).strip() != active
            ]
        except ValueError:
            inh = []
        return active, inh

    @staticmethod
    def _phase_badge(relation: str, doc_phase: str) -> str:
        if relation == "CURRENT":
            return f"[当前时期: {doc_phase}]"
        if relation == "INHERITED":
            return f"[继承只读: {doc_phase}]"
        return f"[历史: {doc_phase}]"

    async def list_cards(
        self,
        *,
        visibility_scope: VisibilityScope | None = None,
        topic_name: str | None = None,
        doc_kind: str | None = None,
        maturity_status: str | None = None,
        phase: str | None = None,
        phase_mode: Literal["ALL", "CURRENT_AND_INHERITED", "EXACT"] = "ALL",
        tag: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        status: str = "PUBLISHED",
        q: str | None = None,
        semantic_q: str | None = None,
        include_private_notes: bool = False,
        limit: int = 40,
        offset: int = 0,
    ) -> dict[str, Any]:
        """默认 0-Token SQL/FTS5 多维筛选看板；仅在明确传入 semantic_q 时按需触发向量语义检索。"""
        active_phase, inherited_phases = self._get_phase_context()
        semantic_scores: dict[str, float] = {}
        search_mode = "sql_0token"

        if semantic_q and semantic_q.strip():
            search_mode = "semantic"
            sc: SearchScope = (
                "PUBLIC_ONLY"
                if visibility_scope == "PUBLIC_GROUP"
                else ("PRIVATE_ONLY" if visibility_scope == "PRIVATE_OWNER" else "ALL")
            )
            ret = await self.private_retriever.retrieve(
                semantic_q.strip(),
                top_k=min(max(limit * 2, 20), 60),
                search_scope=sc,
                active_phase=active_phase,
                inherited_phases=inherited_phases,
                include_all_phases=(phase_mode in ("ALL", "EXACT") or bool(phase and phase.strip())),
            )
            for hit in ret.hits:
                prev = semantic_scores.get(hit.doc_id, 0.0)
                if hit.fused_score > prev:
                    semantic_scores[hit.doc_id] = float(hit.fused_score)
            if not semantic_scores:
                topics_summary, facets = self._collect_topics_and_facets()
                return {
                    "items": [],
                    "count": 0,
                    "total": 0,
                    "search_mode": search_mode,
                    "topics_summary": topics_summary,
                    "facets": facets,
                    "active_phase": active_phase,
                    "inherited_phases": inherited_phases,
                }

        conditions: list[str] = ["d.status != 'RECYCLE_BIN'"]
        params: dict[str, Any] = {}

        if status == "ALL_ACTIVE":
            conditions.append("d.status IN ('DRAFT', 'PUBLISHED')")
        elif status == "ALL":
            pass  # 已受 d.status != 'RECYCLE_BIN' 约束
        elif status:
            conditions.append("d.status = :st")
            params["st"] = status

        if visibility_scope:
            conditions.append("d.visibility_scope = :scope")
            params["scope"] = visibility_scope

        if doc_kind:
            conditions.append("d.doc_kind = :dkind")
            params["dkind"] = doc_kind
        elif not include_private_notes:
            conditions.append("d.doc_kind != 'PRIVATE_NOTE'")

        if topic_name:
            conditions.append("d.topic_name = :tname")
            params["tname"] = topic_name.strip()

        if maturity_status:
            conditions.append("d.maturity_status = :mstat")
            params["mstat"] = maturity_status

        if phase:
            conditions.append("d.phase = :ph_exact")
            params["ph_exact"] = phase.strip()
        elif phase_mode == "CURRENT_AND_INHERITED":
            allowed_p = [active_phase, *inherited_phases]
            pkeys = ",".join(f":ap_{i}" for i in range(len(allowed_p)))
            conditions.append(f"d.phase IN ({pkeys})")
            for i, pval in enumerate(allowed_p):
                params[f"ap_{i}"] = pval

        if tag and tag.strip():
            conditions.append(
                "EXISTS (SELECT 1 FROM json_each(d.tags_json) je WHERE je.value = :tag_val)"
            )
            params["tag_val"] = tag.strip()

        if date_from and date_from.strip():
            conditions.append("substr(d.updated_at, 1, 10) >= :df")
            params["df"] = date_from.strip()[:10]
        if date_to and date_to.strip():
            conditions.append("substr(d.updated_at, 1, 10) <= :dt")
            params["dt"] = date_to.strip()[:10]

        if semantic_scores:
            sids = list(semantic_scores.keys())
            sph = ",".join(f":sid_{i}" for i in range(len(sids)))
            conditions.append(f"d.id IN ({sph})")
            for i, sid in enumerate(sids):
                params[f"sid_{i}"] = sid

        if q and q.strip():
            q_clean = q.strip()
            params["qlike"] = f"%{q_clean}%"
            fts_q, _ = build_fts5_match_query(q_clean)
            if fts_q:
                params["fts_q"] = fts_q
                conditions.append(
                    "("
                    "d.title LIKE :qlike OR d.topic_name LIKE :qlike OR d.content_md LIKE :qlike "
                    "OR d.id IN ("
                    "  SELECT DISTINCT doc_id FROM kb_chunks_fts WHERE kb_chunks_fts MATCH :fts_q"
                    ")"
                    ")"
                )
            else:
                conditions.append(
                    "(d.title LIKE :qlike OR d.topic_name LIKE :qlike OR d.content_md LIKE :qlike)"
                )

        where_sql = " AND ".join(conditions)
        with self.core_db.session() as session:
            rows = session.execute(
                text(
                    f"""
                    SELECT d.id, d.title,
                           substr(COALESCE(d.content_md, ''), 1, 520) AS content_preview_raw,
                           d.visibility_scope, d.doc_kind,
                           d.topic_name, d.tags_json, d.maturity_status, d.phase, d.status,
                           d.source_raw_msg_ids_json, d.source_att_ids_json,
                           d.created_at, d.updated_at,
                           (SELECT p.id FROM kb_documents p
                            WHERE p.parent_doc_id = d.id
                              AND p.doc_kind = 'PRIVATE_NOTE'
                              AND p.status != 'RECYCLE_BIN'
                            LIMIT 1) AS private_note_doc_id
                    FROM kb_documents d
                    WHERE {where_sql}
                    ORDER BY d.updated_at DESC
                    """
                ),
                params,
            ).mappings().all()

        items: list[dict[str, Any]] = []
        for r in rows:
            doc_id = str(r["id"])
            vis: VisibilityScope = r["visibility_scope"]
            doc_phase = str(r["phase"] or "INCUBATION")
            p_rel = phase_relation_for(doc_phase, active_phase, inherited_phases)
            try:
                tags_list = json.loads(str(r["tags_json"] or "[]"))
            except ValueError:
                tags_list = []
            try:
                raw_ids = json.loads(str(r["source_raw_msg_ids_json"] or "[]"))
            except ValueError:
                raw_ids = []
            try:
                att_ids = json.loads(str(r["source_att_ids_json"] or "[]"))
            except ValueError:
                att_ids = []

            priv_note_id = str(r["private_note_doc_id"]) if r["private_note_doc_id"] else None
            items.append(
                {
                    "id": doc_id,
                    "title": str(r["title"]),
                    "content_preview": str(r["content_preview_raw"] or "").strip()[:260],
                    "visibility_scope": vis,
                    "scope_badge": "[公开]" if vis == "PUBLIC_GROUP" else "[私密]",
                    "doc_kind": str(r["doc_kind"]),
                    "topic_name": str(r["topic_name"] or ""),
                    "tags": tags_list if isinstance(tags_list, list) else [],
                    "maturity_status": str(r["maturity_status"] or "DRAFT"),
                    "phase": doc_phase,
                    "phase_relation": p_rel,
                    "phase_badge": self._phase_badge(p_rel, doc_phase),
                    "is_inherited_readonly": p_rel == "INHERITED",
                    "status": str(r["status"]),
                    "has_raw_evidence": bool(raw_ids or att_ids),
                    "raw_msg_count": len(raw_ids) if isinstance(raw_ids, list) else 0,
                    "att_count": len(att_ids) if isinstance(att_ids, list) else 0,
                    "has_private_note": priv_note_id is not None,
                    "private_note_doc_id": priv_note_id,
                    "semantic_score": semantic_scores.get(doc_id),
                    "created_at": str(r["created_at"]),
                    "updated_at": str(r["updated_at"]),
                }
            )

        if semantic_scores:
            items.sort(
                key=lambda x: (float(x.get("semantic_score") or 0.0), x["updated_at"]),
                reverse=True,
            )

        total = len(items)
        sliced = items[offset : offset + limit]
        topics_summary, facets = self._collect_topics_and_facets()
        return {
            "items": sliced,
            "count": len(sliced),
            "total": total,
            "search_mode": search_mode,
            "topics_summary": topics_summary,
            "facets": facets,
            "active_phase": active_phase,
            "inherited_phases": inherited_phases,
        }

    def _collect_topics_and_facets(self) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        with self.core_db.session() as session:
            topic_rows = session.execute(
                text(
                    """
                    SELECT topic_name,
                           COUNT(*) AS total_count,
                           SUM(CASE WHEN visibility_scope = 'PUBLIC_GROUP' THEN 1 ELSE 0 END) AS public_count,
                           SUM(CASE WHEN visibility_scope = 'PRIVATE_OWNER' THEN 1 ELSE 0 END) AS private_count,
                           MAX(CASE WHEN doc_kind = 'TOPIC_DIGEST' THEN 1 ELSE 0 END) AS has_digest,
                           MAX(updated_at) AS last_updated_at
                    FROM kb_documents
                    WHERE status = 'PUBLISHED' AND doc_kind != 'PRIVATE_NOTE' AND TRIM(topic_name) != ''
                    GROUP BY topic_name
                    ORDER BY total_count DESC, last_updated_at DESC
                    LIMIT 30
                    """
                )
            ).mappings().all()
            phase_rows = session.execute(
                text(
                    "SELECT phase, COUNT(*) AS cnt FROM kb_documents "
                    "WHERE status != 'RECYCLE_BIN' AND doc_kind != 'PRIVATE_NOTE' GROUP BY phase"
                )
            ).mappings().all()
            mat_rows = session.execute(
                text(
                    "SELECT maturity_status, COUNT(*) AS cnt FROM kb_documents "
                    "WHERE status != 'RECYCLE_BIN' AND doc_kind != 'PRIVATE_NOTE' GROUP BY maturity_status"
                )
            ).mappings().all()
        return (
            [dict(r) for r in topic_rows],
            {
                "by_phase": {str(r["phase"]): int(r["cnt"]) for r in phase_rows},
                "by_maturity": {str(r["maturity_status"]): int(r["cnt"]) for r in mat_rows},
            },
        )

    def _inspect_source_cards(
        self,
        doc_ids: list[str],
        *,
        include_private_notes: bool,
    ) -> tuple[list[dict[str, Any]], bool, list[str]]:
        unique_ids = list(dict.fromkeys(str(x).strip() for x in doc_ids if str(x).strip()))
        if not unique_ids:
            return [], False, []
        ph = ",".join(f":d_{i}" for i in range(len(unique_ids)))
        params = {f"d_{i}": did for i, did in enumerate(unique_ids)}

        with self.core_db.session() as session:
            rows = session.execute(
                text(
                    f"""
                    SELECT id, title, content_md, visibility_scope, doc_kind, topic_name,
                           maturity_status, phase, status
                    FROM kb_documents
                    WHERE id IN ({ph}) AND status != 'RECYCLE_BIN'
                    """
                ),
                params,
            ).mappings().all()
            note_rows = session.execute(
                text(
                    f"""
                    SELECT id, parent_doc_id, title, content_md
                    FROM kb_documents
                    WHERE parent_doc_id IN ({ph})
                      AND doc_kind = 'PRIVATE_NOTE'
                      AND status != 'RECYCLE_BIN'
                    """
                ),
                params,
            ).mappings().all()

        by_id = {str(r["id"]): dict(r) for r in rows}
        missing = [did for did in unique_ids if did not in by_id]
        if missing:
            raise LookupError(f"部分勾选文档不存在或已进入回收站: {', '.join(missing)}")

        notes_by_parent: dict[str, list[dict[str, Any]]] = {}
        for nr in note_rows:
            pid = str(nr["parent_doc_id"])
            notes_by_parent.setdefault(pid, []).append(dict(nr))

        cards: list[dict[str, Any]] = []
        private_doc_ids: list[str] = []
        has_private_mix = False

        for did in unique_ids:
            d = by_id[did]
            vis = str(d["visibility_scope"])
            child_notes = notes_by_parent.get(did, [])
            attached_notes = child_notes if include_private_notes else []
            if vis == "PRIVATE_OWNER" or attached_notes:
                has_private_mix = True
                private_doc_ids.append(did)
            cards.append(
                {
                    **d,
                    "scope_badge": "[公开]" if vis == "PUBLIC_GROUP" else "[私密]",
                    "private_notes": attached_notes,
                }
            )
        return cards, has_private_mix, private_doc_ids

    async def compose_cards(
        self,
        *,
        doc_ids: list[str],
        compose_goal: ComposeGoal = "draft",
        instruction: str = "",
        include_private_notes: bool = True,
    ) -> dict[str, Any]:
        """勾选 2~10 张跨时间/跨专题卡片组合创作，含混选私密素材强锁定预警。"""
        unique_ids = list(dict.fromkeys(str(x).strip() for x in doc_ids if str(x).strip()))
        if len(unique_ids) < 2 or len(unique_ids) > 10:
            raise ValueError("多卡组合创作要求至少勾选 2 张、最多不超过 10 张灵感卡片")

        cards, has_private_mix, private_doc_ids = self._inspect_source_cards(
            unique_ids, include_private_notes=include_private_notes
        )
        recommended_scope: VisibilityScope = (
            "PRIVATE_OWNER" if has_private_mix else "PUBLIC_GROUP"
        )
        privacy_warning = (
            "⚠️ 本次组合素材包含私密文档或同源私密批注，输出已强制锁定建议密级为 PRIVATE_OWNER（仅主人可见），切勿未脱敏直发群聊。"
            if has_private_mix
            else None
        )

        budget = ensure_today_budget(self.core_db, self.settings, clock=self.finops._clock)
        per_call_cap = int(budget.get("per_call_token_cap") or 32000)
        input_cap = max(800, int(per_call_cap * 0.7))
        per_card_char_cap = max(320, math.floor((input_cap * 1.4) / len(cards)))

        blocks: list[str] = []
        for idx, c in enumerate(cards, start=1):
            badge = c["scope_badge"]
            body = str(c["content_md"] or "").strip()[:per_card_char_cap]
            part = (
                f"### 素材 {idx}: {badge}《{c['title']}》 "
                f"(doc_id={c['id']}, phase={c['phase']}, topic={c['topic_name'] or '未分类'})\n{body}"
            )
            if c["private_notes"]:
                note_txt = "\n".join(
                    f"- [私密｜附注] {str(n['content_md'] or '').strip()[:300]}"
                    for n in c["private_notes"]
                )
                part = f"{part}\n{note_txt}"
            blocks.append(part)

        goal_label = {
            "outline": "结构化创意大纲与行动框架",
            "draft": "可直接沉淀定稿的完整方案初稿",
            "comparison": "跨时间/跨专题观点对比推演与共识提炼",
        }[compose_goal]

        sys_prompt = (
            "你是大肥鱼（Dafeiyu）的多卡灵感组合创作主笔。\n"
            "硬性溯源铁律：\n"
            "1. 每个关键论点或引用句末尾，必须显式标注溯源角标，格式如 `[公开｜标题]` 或 `[私密｜标题]`；\n"
            "2. 严禁抹除任何 `[私密｜...]` 标记或把私密素材伪装成公开口径；\n"
            "3. 末尾必须附带「引用素材密级清单」Markdown 小节。\n"
            "请以 Markdown 输出：首行以 `# 标题` 给出建议稿件标题，紧接正文。"
        )
        user_prompt = (
            f"【创作目标】{goal_label}\n"
            f"【补充要求】{instruction.strip() or '提炼核心脉络并给出可落地结构'}\n\n"
            f"【已勾选素材卡片（共 {len(cards)} 张）】\n" + "\n\n".join(blocks)
        )
        messages = [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": user_prompt},
        ]
        resp = await self.finops.call_chat(
            tier="HIGH_IQ_ON_DEMAND",
            module_name="QA_CREATION",
            messages=messages,
            group_id="",
        )
        data = resp.get("data") or {}
        choices = data.get("choices") or []
        raw_md = (
            str(choices[0].get("message", {}).get("content", "")).strip()
            if choices and isinstance(choices[0], dict)
            else ""
        )
        if not raw_md:
            raw_md = "# 组合创作初稿\n\n" + "\n".join(
                f"- {c['scope_badge']} 《{c['title']}》" for c in cards
            )

        draft_title = f"多卡组合创作：{cards[0]['title'][:28]} 等{len(cards)}篇"
        first_line = raw_md.splitlines()[0].strip() if raw_md else ""
        if first_line.startswith("#"):
            extracted_title = first_line.lstrip("# ").strip()
            if extracted_title:
                draft_title = extracted_title[:120]

        source_cards = [
            {
                "id": str(c["id"]),
                "title": str(c["title"]),
                "visibility_scope": str(c["visibility_scope"]),
                "scope_badge": c["scope_badge"],
                "phase": str(c["phase"]),
                "topic_name": str(c["topic_name"] or ""),
                "has_private_notes": bool(c["private_notes"]),
            }
            for c in cards
        ]
        return {
            "draft_title": draft_title,
            "draft_content_md": raw_md,
            "has_private_mix": has_private_mix,
            "recommended_scope": recommended_scope,
            "privacy_warning": privacy_warning,
            "private_source_doc_ids": private_doc_ids,
            "source_cards": source_cards,
            "billing": resp.get("billing"),
        }

    def backflow_to_inbox(
        self,
        *,
        title: str,
        content_md: str,
        visibility_scope: VisibilityScope = "PRIVATE_OWNER",
        source_doc_ids: list[str] | None = None,
        topic_name: str = "",
        confirm_mix_override: bool = False,
    ) -> dict[str, Any]:
        """Web 端多卡创作成果一键回流待审箱（严格二次服务端密级复核 + 0-Token 写入 raw_messages）。"""
        ids = list(dict.fromkeys(str(x).strip() for x in (source_doc_ids or []) if str(x).strip()))
        has_private_mix = False
        if ids:
            _cards, has_private_mix, _priv_ids = self._inspect_source_cards(
                ids, include_private_notes=True
            )

        if has_private_mix and visibility_scope == "PUBLIC_GROUP" and not confirm_mix_override:
            raise ApprovalRequiredError(
                "回流来源包含私密素材（PRIVATE_OWNER 或 PRIVATE_NOTE），默认严禁直接回流至公开待审箱；请保持 PRIVATE_OWNER 或显式传入 confirm_mix_override=true 确认已人工脱敏"
            )

        tags = ["创作回流"]
        if topic_name.strip():
            tags.append(topic_name.strip())
        res = self.ingest.create_backflow_note(
            title=title.strip() or "多卡组合创作回流稿",
            content=content_md,
            visibility_scope=visibility_scope,
            source_type="WEB_NOTE",
            sender_card_snapshot="多卡组合创作回流",
            suggestion_meta={
                "origin": "BOARD_COMPOSE_BACKFLOW",
                "topic_name": topic_name.strip(),
                "source_doc_ids": ids,
                "has_private_mix": has_private_mix,
                "confirm_mix_override": bool(confirm_mix_override),
                "suggested_tags": tags,
            },
        )
        return {**res, "has_private_mix": has_private_mix}
