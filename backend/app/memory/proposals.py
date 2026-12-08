"""Phase 6 记忆变更与 /纠偏 现场提案箱服务（0-Token 冲突检测、四态原子处置与版本快照）。"""

from __future__ import annotations

import json
import re
import uuid
from difflib import SequenceMatcher
from typing import Any, Literal

from sqlalchemy import text

from app.db.core import CoreDatabaseManager
from app.db.init_db import DEFAULT_AGENT_ID, DEFAULT_PROFILE_ID
from app.db.vectors import VisibilityScope
from app.memory.core_memory import (
    CoreMemoryService,
    MemoryCategory,
    MemoryLayer,
)
from app.pipeline.text_utils import extract_query_terms, now_cst_iso

ProposalSource = Literal["AI_EXTRACTED", "CHAT_CORRECTION", "WEB_LOG_FEEDBACK"]
ProposalStatus = Literal["PENDING", "ACCEPTED", "MODIFIED_ACCEPTED", "MERGED", "REJECTED"]
ReviewAction = Literal["ACCEPTED", "MODIFIED_ACCEPTED", "MERGED", "REJECTED"]

_POS_POLARITY_TERMS = frozenset(
    {"必须", "总是", "启用", "允许", "公开", "开启", "保留", "全部", "默认", "优先", "开放"}
)
_NEG_POLARITY_TERMS = frozenset(
    {
        "禁止",
        "严禁",
        "不要",
        "关闭",
        "忽略",
        "取消",
        "绝不",
        "不得",
        "不许",
        "停用",
        "排除",
        "改为",
        "不再",
        "减少",
    }
)
_STOP_TERMS = frozenset({"的", "了", "和", "与", "在", "是", "对", "请", "将", "把", "为", "中"})
_NUM_UNIT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(秒|分钟|小时|天|字|Token|元|条|次|个)", re.IGNORECASE)


class ProposalStateConflictError(ValueError):
    """尝试重复审批已处置的提案时抛出（对应 HTTP 409）。"""


def _filter_terms(raw_text: str) -> set[str]:
    return {
        t.lower()
        for t in extract_query_terms(raw_text)
        if len(t.strip()) >= 2 and t.lower() not in _STOP_TERMS
    }


def _extract_num_units(raw_text: str) -> dict[str, set[str]]:
    pairs: dict[str, set[str]] = {}
    for num, unit in _NUM_UNIT_RE.findall(raw_text):
        pairs.setdefault(unit.lower(), set()).add(num)
    return pairs


def _extract_polarity(raw_text: str) -> tuple[bool, bool, list[str]]:
    pos_hits = [w for w in _POS_POLARITY_TERMS if w in raw_text]
    neg_hits = [w for w in _NEG_POLARITY_TERMS if w in raw_text]
    return bool(pos_hits), bool(neg_hits), [*pos_hits, *neg_hits]


class MemoryProposalService:
    """管理 memory_proposals 入箱、0-Token 冲突标红检测与 L0 800T 守卫下的四态原子审批。"""

    def __init__(
        self,
        core_db: CoreDatabaseManager,
        core_memory: CoreMemoryService,
    ) -> None:
        self.core_db = core_db
        self.core_memory = core_memory

    def detect_conflicts(
        self,
        *,
        proposed_title: str,
        proposed_content: str,
        proposed_layer: MemoryLayer,
        proposed_category: MemoryCategory,
        target_memory_id: str | None = None,
        agent_id: str = DEFAULT_AGENT_ID,
    ) -> tuple[str | None, dict[str, Any] | None]:
        """纯本地 0-Token 冲突比对现有启用中的 core_memories，命中时返回结构化对照字典。"""
        candidates = self.core_memory.list_memories(is_enabled=True, agent_id=agent_id)["items"]
        if not candidates:
            return None, None

        prop_full = f"{proposed_title.strip()} {proposed_content.strip()}".strip()
        prop_terms = _filter_terms(prop_full)
        p_has_pos, p_has_neg, p_pol_words = _extract_polarity(prop_full)
        p_nums = _extract_num_units(prop_full)

        best_score = 0.0
        best_item: dict[str, Any] | None = None
        best_reasons: list[str] = []

        for item in candidates:
            cand_id = str(item["id"])
            cand_title = str(item["title"])
            cand_content = str(item["content"])
            cand_full = f"{cand_title} {cand_content}".strip()
            cand_terms = _filter_terms(cand_full)

            shared = sorted(prop_terms & cand_terms)
            overlap = len(shared) / max(1, min(len(prop_terms), len(cand_terms))) if cand_terms else 0.0
            union_sz = len(prop_terms | cand_terms)
            jaccard = len(shared) / max(1, union_sz)
            title_sim = SequenceMatcher(None, proposed_title.strip(), cand_title.strip()).ratio()

            cat_bonus = 0.15 if str(item["category"]) == proposed_category else 0.0
            layer_bonus = 0.10 if str(item["memory_layer"]) == proposed_layer else 0.0
            target_bonus = 0.35 if (target_memory_id and cand_id == target_memory_id) else 0.0
            topic_score = (
                0.45 * overlap
                + 0.35 * title_sim
                + 0.20 * jaccard
                + cat_bonus
                + layer_bonus
                + target_bonus
            )

            c_has_pos, c_has_neg, c_pol_words = _extract_polarity(cand_full)
            polarity_reversal = (p_has_pos and c_has_neg) or (p_has_neg and c_has_pos)

            c_nums = _extract_num_units(cand_full)
            num_diffs: list[str] = []
            for unit, vals in p_nums.items():
                if unit in c_nums and c_nums[unit] != vals:
                    num_diffs.append(f"{unit}: {sorted(c_nums[unit])} -> {sorted(vals)}")

            is_conflict = (
                (topic_score >= 0.30 and (polarity_reversal or bool(num_diffs)))
                or (topic_score >= 0.56)
                or (target_memory_id is not None and cand_id == target_memory_id)
            )
            if not is_conflict:
                continue

            reasons: list[str] = []
            if polarity_reversal:
                reasons.append(f"极性约束冲突（{'/'.join(c_pol_words[:3])} vs {'/'.join(p_pol_words[:3])}）")
            if num_diffs:
                reasons.append(f"阈值/数值冲突（{'; '.join(num_diffs)}）")
            if shared:
                reasons.append(f"高频语义重叠词：{', '.join(shared[:6])}")
            if title_sim >= 0.5:
                reasons.append(f"标题相似度 {title_sim:.2f}")

            if topic_score > best_score:
                best_score = topic_score
                best_item = item
                best_reasons = reasons

        if best_item is None:
            return None, None

        summary = {
            "conflict_memory_id": str(best_item["id"]),
            "existing_title": str(best_item["title"]),
            "existing_content": str(best_item["content"]),
            "existing_layer": str(best_item["memory_layer"]),
            "existing_category": str(best_item["category"]),
            "existing_scope": str(best_item["visibility_scope"]),
            "existing_version": int(best_item["current_version"]),
            "existing_tokens": int(best_item["token_count"]),
            "score": round(best_score, 3),
            "reasons": best_reasons,
            "suggested_action": "MERGED",
        }
        return str(best_item["id"]), summary

    def create_proposal(
        self,
        *,
        proposal_source: ProposalSource,
        proposed_title: str,
        proposed_content: str,
        proposed_layer: MemoryLayer = "L1_SOP",
        proposed_category: MemoryCategory = "SOP_RULE",
        target_memory_id: str | None = None,
        group_id: str = "",
        original_query: str = "",
        original_answer: str = "",
        retrieved_context: list[dict[str, Any]] | None = None,
        profile_id: str = DEFAULT_PROFILE_ID,
        agent_id: str = DEFAULT_AGENT_ID,
    ) -> dict[str, Any]:
        """写入 memory_proposals 并自动执行 0-Token 冲突标红检测。"""
        clean_title = proposed_title.strip()
        clean_content = proposed_content.strip()
        if not clean_title or not clean_content:
            raise ValueError("提案标题与正文不能为空")

        prop_id = f"mprop_{uuid.uuid4().hex[:14]}"
        now_iso = now_cst_iso()

        with self.core_db.session() as session:
            prof = session.execute(
                text("SELECT agent_id, qq_group_id, active_phase FROM group_profiles WHERE id = :pid"),
                {"pid": profile_id},
            ).mappings().first()
            resolved_aid = str(prof["agent_id"]) if prof else agent_id
            resolved_gid = group_id.strip() or (str(prof["qq_group_id"] or "") if prof else "")
            resolved_phase = str(prof["active_phase"] or "INCUBATION") if prof else "INCUBATION"

            valid_target_id: str | None = None
            if target_memory_id:
                exists_t = session.execute(
                    text("SELECT id FROM core_memories WHERE id = :id"), {"id": target_memory_id}
                ).scalar_one_or_none()
                if exists_t:
                    valid_target_id = str(exists_t)

        conflict_id, conflict_summary = self.detect_conflicts(
            proposed_title=clean_title,
            proposed_content=clean_content,
            proposed_layer=proposed_layer,
            proposed_category=proposed_category,
            target_memory_id=valid_target_id,
            agent_id=resolved_aid,
        )

        with self.core_db.session() as session:
            session.execute(
                text(
                    """
                    INSERT INTO memory_proposals (
                        id, agent_id, profile_id, group_id, phase,
                        proposal_source, target_memory_id, proposed_layer, proposed_category,
                        proposed_title, proposed_content, conflict_memory_id, conflict_summary,
                        original_query, original_answer, retrieved_context_json,
                        status, created_at
                    ) VALUES (
                        :id, :aid, :pid, :gid, :phase,
                        :src, :tid, :layer, :cat,
                        :title, :content, :cid, :csum,
                        :oq, :oa, :rctx,
                        'PENDING', :now_iso
                    )
                    """
                ),
                {
                    "id": prop_id,
                    "aid": resolved_aid,
                    "pid": profile_id,
                    "gid": resolved_gid,
                    "phase": resolved_phase,
                    "src": proposal_source,
                    "tid": valid_target_id,
                    "layer": proposed_layer,
                    "cat": proposed_category,
                    "title": clean_title,
                    "content": clean_content,
                    "cid": conflict_id,
                    "csum": json.dumps(conflict_summary, ensure_ascii=False)
                    if conflict_summary
                    else None,
                    "oq": original_query.strip() or None,
                    "oa": original_answer.strip() or None,
                    "rctx": json.dumps(retrieved_context or [], ensure_ascii=False),
                    "now_iso": now_iso,
                },
            )
            row = session.execute(
                text("SELECT * FROM memory_proposals WHERE id = :id"), {"id": prop_id}
            ).mappings().one()
        return self._serialize_row(row)

    def _serialize_row(self, row: Any) -> dict[str, Any]:
        item = dict(row)
        raw_csum = item.get("conflict_summary")
        if raw_csum:
            try:
                item["conflict_detail"] = json.loads(str(raw_csum))
            except ValueError:
                item["conflict_detail"] = {"raw": str(raw_csum)}
        else:
            item["conflict_detail"] = None
        try:
            item["retrieved_context"] = json.loads(item.pop("retrieved_context_json") or "[]")
        except ValueError:
            item["retrieved_context"] = []
        item["has_conflict"] = bool(item["conflict_memory_id"] or item["conflict_detail"])
        item["proposed_tokens"] = self.core_memory.count_memory_tokens(
            str(item["proposed_title"]), str(item["proposed_content"])
        )
        return item

    def list_proposals(
        self,
        *,
        status: ProposalStatus | None = None,
        proposal_source: ProposalSource | None = None,
        limit: int = 50,
        offset: int = 0,
        agent_id: str = DEFAULT_AGENT_ID,
    ) -> dict[str, Any]:
        conditions = ["agent_id = :aid"]
        params: dict[str, Any] = {"aid": agent_id, "lim": limit, "off": offset}
        if status:
            conditions.append("status = :st")
            params["st"] = status
        if proposal_source:
            conditions.append("proposal_source = :psrc")
            params["psrc"] = proposal_source
        where_sql = " AND ".join(conditions)

        with self.core_db.session() as session:
            total = int(
                session.execute(
                    text(f"SELECT COUNT(*) FROM memory_proposals WHERE {where_sql}"), params
                ).scalar_one()
                or 0
            )
            pending_count = int(
                session.execute(
                    text(
                        "SELECT COUNT(*) FROM memory_proposals "
                        "WHERE agent_id = :aid AND status = 'PENDING'"
                    ),
                    {"aid": agent_id},
                ).scalar_one()
                or 0
            )
            rows = session.execute(
                text(
                    f"SELECT * FROM memory_proposals WHERE {where_sql} "
                    "ORDER BY created_at DESC LIMIT :lim OFFSET :off"
                ),
                params,
            ).mappings().all()

        return {
            "items": [self._serialize_row(r) for r in rows],
            "total": total,
            "pending_count": pending_count,
        }

    def review_proposal(
        self,
        proposal_id: str,
        *,
        action: ReviewAction,
        title: str | None = None,
        content: str | None = None,
        memory_layer: MemoryLayer | None = None,
        category: MemoryCategory | None = None,
        visibility_scope: VisibilityScope | None = None,
        priority: int = 100,
        merge_target_memory_id: str | None = None,
        change_reason: str = "",
    ) -> dict[str, Any]:
        """在同一事务锁内原子审批纠偏提案；若导致 L0 > 800T 整体回滚并保持 PENDING。"""
        now_iso = now_cst_iso()
        with self.core_memory._write_lock, self.core_db.session() as session:
            row = session.execute(
                text("SELECT * FROM memory_proposals WHERE id = :id"), {"id": proposal_id}
            ).mappings().first()
            if row is None:
                raise LookupError(f"未找到记忆提案: {proposal_id}")
            if str(row["status"]) != "PENDING":
                raise ProposalStateConflictError(
                    f"提案 {proposal_id} 当前状态为 {row['status']}，不可重复审批"
                )

            saved_memory: dict[str, Any] | None = None
            target_id_out: str | None = (
                str(row["target_memory_id"]) if row["target_memory_id"] else None
            )

            if action != "REJECTED":
                final_title = (title or str(row["proposed_title"])).strip()
                final_content = (content or str(row["proposed_content"])).strip()
                final_layer: MemoryLayer = memory_layer or row["proposed_layer"]
                final_cat: MemoryCategory = category or row["proposed_category"]
                reason_text = (
                    change_reason.strip()
                    or f"审批纠偏提案 {proposal_id} ({action})"
                )

                if action == "MERGED":
                    merge_id = (
                        merge_target_memory_id
                        or row["target_memory_id"]
                        or row["conflict_memory_id"]
                    )
                    if not merge_id:
                        raise ValueError("MERGED 操作必须指定可合并的目标记忆 ID 或存在冲突记忆")
                    saved_memory = self.core_memory.update_memory_in_session(
                        session,
                        str(merge_id),
                        title=final_title,
                        content=final_content,
                        memory_layer=final_layer,
                        category=final_cat,
                        visibility_scope=visibility_scope,
                        priority=priority,
                        change_reason=reason_text,
                    )
                    target_id_out = str(saved_memory["id"])
                else:
                    update_target = target_id_out or (
                        merge_target_memory_id if action == "MODIFIED_ACCEPTED" else None
                    )
                    if update_target:
                        saved_memory = self.core_memory.update_memory_in_session(
                            session,
                            str(update_target),
                            title=final_title,
                            content=final_content,
                            memory_layer=final_layer,
                            category=final_cat,
                            visibility_scope=visibility_scope,
                            priority=priority,
                            change_reason=reason_text,
                        )
                        target_id_out = str(saved_memory["id"])
                    else:
                        saved_memory = self.core_memory.create_memory_in_session(
                            session,
                            title=final_title,
                            content=final_content,
                            memory_layer=final_layer,
                            category=final_cat,
                            visibility_scope=visibility_scope or "PRIVATE_OWNER",
                            priority=priority,
                            source_ref=f"proposal:{proposal_id}",
                            change_reason=reason_text,
                            agent_id=str(row["agent_id"]),
                            profile_id=str(row["profile_id"]),
                        )
                        target_id_out = str(saved_memory["id"])

            session.execute(
                text(
                    """
                    UPDATE memory_proposals
                    SET status = :st,
                        target_memory_id = :tid,
                        reviewed_at = :now_iso
                    WHERE id = :id AND status = 'PENDING'
                    """
                ),
                {"st": action, "tid": target_id_out, "now_iso": now_iso, "id": proposal_id},
            )
            updated = session.execute(
                text("SELECT * FROM memory_proposals WHERE id = :id"), {"id": proposal_id}
            ).mappings().one()

        return {
            "proposal": self._serialize_row(updated),
            "memory": saved_memory,
            "l0_budget": self.core_memory.get_l0_budget_summary(agent_id=str(updated["agent_id"])),
        }
