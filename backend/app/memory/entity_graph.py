"""Phase 12 轻量双轨实体关联图谱服务（激活 schema.sql entity_relations，0-Token 且严守物理隔离）。

遵守 V2.0 代码铁律与 26 表零 DDL 约束：
1. 严禁导入 PrivateVectorStore 或 PrivateDebugRetriever；
2. 所有边强写 visibility_scope（PUBLIC_GROUP / PRIVATE_OWNER），公开查询绝不泄漏任何私密边；
3. 与 KnowledgeIsolationService 的发布、密级迁移、回收站与四端级联硬清除保持严格同步。
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from sqlalchemy import text

from app.db.core import CoreDatabaseManager
from app.db.vectors import VisibilityScope
from app.pipeline.contracts import IsolationViolationError
from app.pipeline.text_utils import extract_query_terms, now_cst_iso


def _make_rel_id() -> str:
    return f"erel_{uuid.uuid4().hex[:14]}"


def _safe_json_list(raw: Any) -> list[str]:
    if not raw:
        return []
    try:
        parsed = json.loads(str(raw))
        return [str(x).strip() for x in parsed if str(x).strip()] if isinstance(parsed, list) else []
    except ValueError:
        return []


def _safe_json_dict(raw: Any) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(str(raw))
        return parsed if isinstance(parsed, dict) else {}
    except ValueError:
        return {}


class EntityGraphService:
    """激活 entity_relations 表，维护人/灵感/时期/附件/专题双轨关联与级联销毁。"""

    def __init__(self, core_db: CoreDatabaseManager) -> None:
        self.core_db = core_db

    def sync_document_relations(self, doc_id: str) -> dict[str, Any]:
        """0-Token 从 kb_documents 同步生成同轨实体关联边；非 PUBLISHED 文档清空活跃边。"""
        with self.core_db.session() as session:
            doc = session.execute(
                text("SELECT * FROM kb_documents WHERE id = :id"),
                {"id": doc_id},
            ).mappings().first()

            # 先幂等清理该文档既有的出边/归属边
            session.execute(
                text(
                    "DELETE FROM entity_relations "
                    "WHERE (src_type = 'INSIGHT' AND src_id = :doc_id) "
                    "   OR (dst_type = 'INSIGHT' AND dst_id = :doc_id) "
                    "   OR json_extract(metadata_json, '$.doc_id') = :doc_id"
                ),
                {"doc_id": doc_id},
            )

            if doc is None or doc["status"] in ("RECYCLE_BIN", "DEPRECATED"):
                return {"doc_id": doc_id, "created_edges": 0, "status": "CLEARED"}

            scope: VisibilityScope = doc["visibility_scope"]
            agent_id = str(doc["agent_id"])
            group_id = str(doc["group_id"] or "")
            project_id = str(doc["project_id"] or "proj_default")
            phase = str(doc["phase"] or "INCUBATION")
            doc_title = str(doc["title"] or "")
            topic_name = str(doc["topic_name"] or "").strip()
            tags = _safe_json_list(doc["tags_json"])
            att_ids = _safe_json_list(doc["source_att_ids_json"])
            dyn_meta = _safe_json_dict(doc["dynamic_metadata_json"])
            proposer_qq = str(doc["proposer_qq_id"] or "").strip()
            now_iso = now_cst_iso()

            edges: list[dict[str, Any]] = []

            def _add_edge(
                dst_type: str,
                dst_id: str,
                relation_type: str,
                *,
                weight: float = 1.0,
                extra_meta: dict[str, Any] | None = None,
            ) -> None:
                if not dst_id:
                    return
                meta = {"doc_id": doc_id, "doc_title": doc_title[:80], **(extra_meta or {})}
                edges.append(
                    {
                        "id": _make_rel_id(),
                        "agent_id": agent_id,
                        "group_id": group_id,
                        "project_id": project_id,
                        "phase": phase,
                        "scope": scope,
                        "src_type": "INSIGHT",
                        "src_id": doc_id,
                        "rel": relation_type,
                        "dst_type": dst_type,
                        "dst_id": dst_id,
                        "weight": weight,
                        "meta": json.dumps(meta, ensure_ascii=False),
                        "ts": now_iso,
                    }
                )

            if proposer_qq:
                m_row = session.execute(
                    text(
                        "SELECT custom_alias, latest_nickname "
                        "FROM member_identities WHERE qq_user_id = :qq"
                    ),
                    {"qq": proposer_qq},
                ).mappings().first()
                p_label = (
                    str(m_row["custom_alias"] or m_row["latest_nickname"] or proposer_qq).strip()
                    if m_row
                    else proposer_qq
                )
                _add_edge("PERSON", proposer_qq, "PROPOSED_BY", weight=1.0, extra_meta={"label": p_label})

            if topic_name:
                _add_edge("TOPIC", topic_name, "BELONGS_TO_TOPIC", weight=1.0, extra_meta={"label": topic_name})

            _add_edge("PHASE", phase, "IN_PHASE", weight=0.6, extra_meta={"label": phase})

            for aid in att_ids[:8]:
                att_row = session.execute(
                    text(
                        "SELECT original_filename, normalized_url FROM raw_attachments WHERE id = :aid"
                    ),
                    {"aid": aid},
                ).mappings().first()
                a_label = (
                    str(att_row["original_filename"] or att_row["normalized_url"] or aid).strip()
                    if att_row
                    else aid
                )
                _add_edge(
                    "ATTACHMENT",
                    aid,
                    "EVIDENCED_BY",
                    weight=0.9,
                    extra_meta={"label": a_label[:100]},
                )

            tech_stack = [str(t).strip() for t in (dyn_meta.get("tech_stack") or []) if str(t).strip()]
            for tech in tech_stack[:5]:
                _add_edge("TOPIC", f"tech:{tech}", "USES_TECH", weight=0.85, extra_meta={"label": tech})
            for tag in tags[:5]:
                if tag not in tech_stack:
                    _add_edge("TOPIC", f"tag:{tag}", "TAGGED_AS", weight=0.75, extra_meta={"label": tag})

            # 同轨文档共现关联（严守同 visibility_scope 物理不交叉）
            if doc["status"] == "PUBLISHED" and topic_name:
                peers = session.execute(
                    text(
                        """
                        SELECT id, title
                        FROM kb_documents
                        WHERE id != :doc_id
                          AND visibility_scope = :scope
                          AND status = 'PUBLISHED'
                          AND doc_kind != 'PRIVATE_NOTE'
                          AND topic_name = :topic
                        ORDER BY updated_at DESC
                        LIMIT 5
                        """
                    ),
                    {"doc_id": doc_id, "scope": scope, "topic": topic_name},
                ).mappings().all()
                for peer in peers:
                    _add_edge(
                        "INSIGHT",
                        str(peer["id"]),
                        "SHARES_TOPIC",
                        weight=0.8,
                        extra_meta={"label": str(peer["title"])[:80], "topic": topic_name},
                    )

            for e in edges:
                session.execute(
                    text(
                        """
                        INSERT INTO entity_relations (
                            id, agent_id, group_id, project_id, phase, visibility_scope,
                            src_type, src_id, relation_type, dst_type, dst_id,
                            weight, metadata_json, created_at
                        ) VALUES (
                            :id, :agent_id, :group_id, :project_id, :phase, :scope,
                            :src_type, :src_id, :rel, :dst_type, :dst_id,
                            :weight, :meta, :ts
                        )
                        """
                    ),
                    e,
                )
        return {"doc_id": doc_id, "created_edges": len(edges), "visibility_scope": scope}

    def migrate_document_scope(self, doc_id: str, new_scope: VisibilityScope) -> int:
        """文档密级迁移时同步迁移关联边作用域并清除潜在跨轨共现边。"""
        with self.core_db.session() as session:
            # 清除与其他文档的 SHARES_TOPIC 边以防跨轨串台，保留本卡到人/专题/附件归属边并切换密级
            session.execute(
                text(
                    "DELETE FROM entity_relations "
                    "WHERE relation_type = 'SHARES_TOPIC' "
                    "  AND ((src_type = 'INSIGHT' AND src_id = :doc_id) "
                    "    OR (dst_type = 'INSIGHT' AND dst_id = :doc_id))"
                ),
                {"doc_id": doc_id},
            )
            res = session.execute(
                text(
                    "UPDATE entity_relations SET visibility_scope = :scope "
                    "WHERE (src_type = 'INSIGHT' AND src_id = :doc_id) "
                    "   OR json_extract(metadata_json, '$.doc_id') = :doc_id"
                ),
                {"scope": new_scope, "doc_id": doc_id},
            )
            return int(res.rowcount or 0)

    def delete_document_relations(self, doc_id: str) -> int:
        """级联销毁指定文档的所有实体关系边（绝不留孤儿边）。"""
        with self.core_db.session() as session:
            res = session.execute(
                text(
                    "DELETE FROM entity_relations "
                    "WHERE (src_type = 'INSIGHT' AND src_id = :doc_id) "
                    "   OR (dst_type = 'INSIGHT' AND dst_id = :doc_id) "
                    "   OR json_extract(metadata_json, '$.doc_id') = :doc_id"
                ),
                {"doc_id": doc_id},
            )
            return int(res.rowcount or 0)

    def get_document_relations(
        self, doc_id: str, *, public_only: bool = False
    ) -> dict[str, Any]:
        """0-Token 查询单篇文档的同轨关联知识脉络（公开视图严禁泄露任何私密边）。"""
        with self.core_db.session() as session:
            doc = session.execute(
                text("SELECT id, title, visibility_scope, status FROM kb_documents WHERE id = :id"),
                {"id": doc_id},
            ).mappings().first()
            if doc is None:
                raise ValueError(f"未找到知识库文档: {doc_id}")

            doc_scope = str(doc["visibility_scope"])
            if public_only and doc_scope != "PUBLIC_GROUP":
                raise IsolationViolationError("公开脉络通道禁止访问 PRIVATE_OWNER 实体关联")

            scope_filter = "PUBLIC_GROUP" if (public_only or doc_scope == "PUBLIC_GROUP") else doc_scope
            rows = session.execute(
                text(
                    """
                    SELECT id, visibility_scope, src_type, src_id, relation_type,
                           dst_type, dst_id, weight, metadata_json, created_at
                    FROM entity_relations
                    WHERE visibility_scope = :scope
                      AND ((src_type = 'INSIGHT' AND src_id = :doc_id)
                        OR (dst_type = 'INSIGHT' AND dst_id = :doc_id))
                    ORDER BY weight DESC, created_at DESC
                    """
                ),
                {"scope": scope_filter, "doc_id": doc_id},
            ).mappings().all()

        relations: list[dict[str, Any]] = []
        for r in rows:
            meta = _safe_json_dict(r["metadata_json"])
            is_outbound = r["src_type"] == "INSIGHT" and r["src_id"] == doc_id
            relations.append(
                {
                    "id": r["id"],
                    "visibility_scope": r["visibility_scope"],
                    "direction": "OUTBOUND" if is_outbound else "INBOUND",
                    "relation_type": r["relation_type"],
                    "target_type": r["dst_type"] if is_outbound else r["src_type"],
                    "target_id": r["dst_id"] if is_outbound else r["src_id"],
                    "label": str(meta.get("label") or meta.get("doc_title") or r["dst_id"]),
                    "weight": float(r["weight"]),
                    "created_at": r["created_at"],
                }
            )
        return {
            "doc_id": doc_id,
            "title": doc["title"],
            "visibility_scope": scope_filter,
            "relations": relations,
            "count": len(relations),
        }

    def find_related_doc_ids_for_query(
        self,
        query: str,
        *,
        visibility_scope: VisibilityScope | None = None,
        public_only: bool = True,
    ) -> set[str]:
        """0-Token 基于查询关键词匹配实体边，返回同轨关联文档 ID 集合用于精排加权。"""
        terms = [t.lower() for t in extract_query_terms(query) if len(t) >= 2]
        if not terms:
            return set()

        effective_scope = "PUBLIC_GROUP" if public_only else visibility_scope
        where_parts = ["src_type = 'INSIGHT'"]
        params: dict[str, Any] = {}
        if effective_scope:
            where_parts.append("visibility_scope = :scope")
            params["scope"] = effective_scope

        with self.core_db.session() as session:
            rows = session.execute(
                text(
                    f"SELECT src_id, dst_id, metadata_json FROM entity_relations "
                    f"WHERE {' AND '.join(where_parts)} LIMIT 500"
                ),
                params,
            ).mappings().all()

        matched_docs: set[str] = set()
        for r in rows:
            haystack = f"{r['dst_id']} {r['metadata_json']}".lower()
            if any(t in haystack for t in terms):
                matched_docs.add(str(r["src_id"]))
        return matched_docs
