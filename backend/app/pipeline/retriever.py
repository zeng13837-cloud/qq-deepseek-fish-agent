"""第 5 段管线：Reranker 扩展插槽与后台/主人私聊双域白盒混合检索器。"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from typing import Any

from sqlalchemy import text

from app.db.core import CoreDatabaseManager
from app.db.init_db import DEFAULT_PROFILE_ID
from app.db.vectors import PrivateVectorStore, PublicVectorStore, SqliteVecStore, VisibilityScope
from app.memory.entity_graph import EntityGraphService
from app.pipeline.contracts import (
    EmbedderProtocol,
    RerankerProtocol,
    RetrievalHit,
    RetrievalResult,
    RetrieverProtocol,
    SearchScope,
)
from app.pipeline.public_retriever import PublicRetriever
from app.pipeline.text_utils import (
    bm25_to_similarity,
    build_fts5_match_query,
    distance_to_similarity,
    is_macro_overview_query,
    phase_relation_for,
)


class NoOpReranker(RerankerProtocol):
    """默认透传重排器：保持融合得分顺序并按 top_k 截断，预留后续 Cross-Encoder 替换口。"""

    async def rerank(
        self, query: str, hits: list[RetrievalHit], top_k: int
    ) -> list[RetrievalHit]:
        del query
        ordered = sorted(hits, key=lambda h: h.fused_score, reverse=True)
        return ordered[: max(1, top_k)]


class PrivateDebugRetriever(RetrieverProtocol):
    """主人私聊与 Web 白盒调试台专用双域检索器（显式区分 [公开]/[私密] 并过滤废弃/回收站）。"""

    def __init__(
        self,
        core_db: CoreDatabaseManager,
        public_vec: PublicVectorStore,
        private_vec: PrivateVectorStore,
        embedder: EmbedderProtocol,
        reranker: RerankerProtocol | None = None,
        reranker_map: dict[str, RerankerProtocol] | None = None,
        entity_graph: EntityGraphService | None = None,
    ) -> None:
        self.core_db = core_db
        self.public_vec = public_vec
        self.private_vec = private_vec
        self.embedder = embedder
        self.reranker = reranker or NoOpReranker()
        self.reranker_map = reranker_map or {}
        self.entity_graph = entity_graph

    def _scopes_for(self, search_scope: SearchScope) -> list[VisibilityScope]:
        if search_scope == "PUBLIC_ONLY":
            return ["PUBLIC_GROUP"]
        if search_scope == "PRIVATE_ONLY":
            return ["PRIVATE_OWNER"]
        return ["PUBLIC_GROUP", "PRIVATE_OWNER"]

    def _store_for(self, scope: VisibilityScope) -> SqliteVecStore:
        return self.public_vec if scope == "PUBLIC_GROUP" else self.private_vec

    def _resolve_phase_context(
        self,
        *,
        active_phase: str | None = None,
        inherited_phases: Sequence[str] | None = None,
        include_all_phases: bool = False,
    ) -> tuple[str, list[str], list[str] | None]:
        cur_active = (active_phase or "").strip()
        inh_list: list[str] | None = (
            [str(x).strip() for x in inherited_phases if str(x).strip()]
            if inherited_phases is not None
            else None
        )
        if not cur_active or inh_list is None:
            with self.core_db.session() as session:
                prof = session.execute(
                    text(
                        "SELECT active_phase, inherited_phases_json "
                        "FROM group_profiles WHERE id = :pid LIMIT 1"
                    ),
                    {"pid": DEFAULT_PROFILE_ID},
                ).mappings().first()
            if prof:
                if not cur_active:
                    cur_active = str(prof["active_phase"] or "INCUBATION").strip() or "INCUBATION"
                if inh_list is None:
                    try:
                        parsed_inh = json.loads(str(prof["inherited_phases_json"] or "[]"))
                        inh_list = [
                            str(x).strip()
                            for x in (parsed_inh if isinstance(parsed_inh, list) else [])
                            if str(x).strip()
                        ]
                    except ValueError:
                        inh_list = []
            else:
                cur_active = cur_active or "INCUBATION"
                inh_list = inh_list or []

        if include_all_phases:
            return cur_active, inh_list, None
        allowed: list[str] = [cur_active]
        for p in inh_list:
            if p not in allowed:
                allowed.append(p)
        return cur_active, inh_list, allowed

    async def retrieve(
        self,
        query: str,
        *,
        top_k: int = 5,
        vec_weight: float = 0.65,
        bm25_weight: float = 0.35,
        min_score: float = 0.0,
        search_scope: SearchScope = "ALL",
        group_id: str = "",
        active_phase: str | None = None,
        inherited_phases: Sequence[str] | None = None,
        include_all_phases: bool = False,
        reranker_mode: str | None = None,
        use_entity_graph: bool = False,
        **kwargs: Any,
    ) -> RetrievalResult:
        del kwargs
        cleaned_query = query.strip()
        if not cleaned_query:
            return RetrievalResult(
                query=query,
                search_scope=search_scope,
                hits=[],
                assembled_context_preview="",
                debug_meta={"reason": "EMPTY_QUERY"},
            )

        cur_active, inh_phases, allowed_phases = self._resolve_phase_context(
            active_phase=active_phase,
            inherited_phases=inherited_phases,
            include_all_phases=include_all_phases,
        )
        phase_sql = ""
        phase_params: dict[str, Any] = {}
        if allowed_phases:
            ph_keys = ",".join(f":ph_{i}" for i in range(len(allowed_phases)))
            phase_sql = f" AND d.phase IN ({ph_keys})"
            phase_params = {f"ph_{i}": p for i, p in enumerate(allowed_phases)}

        target_scopes = self._scopes_for(search_scope)
        fetch_k = min(max(top_k * (8 if allowed_phases else 4), 32 if allowed_phases else 20), 200)
        scope_ph = ",".join(f":sc_{i}" for i in range(len(target_scopes)))
        scope_params = {f"sc_{i}": sc for i, sc in enumerate(target_scopes)}

        with self.core_db.session() as session:
            active_pub_docs = int(
                session.execute(
                    text(
                        f"""
                        SELECT COUNT(*)
                        FROM kb_chunks c
                        INNER JOIN kb_documents d ON d.id = c.doc_id
                        WHERE c.visibility_scope IN ({scope_ph})
                          AND c.is_active = 1
                          AND d.status = 'PUBLISHED'{phase_sql}
                        """
                    ),
                    {**scope_params, **phase_params},
                ).scalar_one()
            )
            filtered_out_docs = int(
                session.execute(
                    text(
                        f"""
                        SELECT COUNT(*)
                        FROM kb_documents
                        WHERE visibility_scope IN ({scope_ph})
                          AND status IN ('DRAFT', 'DEPRECATED', 'RECYCLE_BIN')
                        """
                    ),
                    scope_params,
                ).scalar_one()
            )
            reg_rows = session.execute(
                text(
                    f"""
                    SELECT visibility_scope, table_name
                    FROM vector_index_registry
                    WHERE visibility_scope IN ({scope_ph}) AND status = 'ACTIVE'
                    """
                ),
                scope_params,
            ).mappings().all()

        if active_pub_docs == 0:
            return RetrievalResult(
                query=cleaned_query,
                search_scope=search_scope,
                hits=[],
                assembled_context_preview="",
                debug_meta={
                    "reason": "EMPTY_PUBLISHED_KB",
                    "filtered_non_published_docs": filtered_out_docs,
                    "vec_hits_count": 0,
                    "bm25_hits_count": 0,
                    "active_phase": cur_active,
                    "inherited_phases": inh_phases,
                },
            )

        vec_scores: dict[int, float] = {}
        vec_race_degraded = False
        active_tables = {
            str(r["visibility_scope"]): str(r["table_name"])
            for r in reg_rows
            if self._store_for(r["visibility_scope"]).table_exists(str(r["table_name"]))  # type: ignore[arg-type]
        }
        if active_tables:
            q_vec, _model_id, _dim, _billing = await self.embedder.embed_query(
                cleaned_query, module_name="QA_CREATION", group_id=group_id
            )
            for sc, tbl in active_tables.items():
                store = self._store_for(sc)  # type: ignore[arg-type]
                try:
                    for cid, dist in store.search_knn(tbl, q_vec, top_k=fetch_k):
                        vec_scores[cid] = max(vec_scores.get(cid, 0.0), distance_to_similarity(dist))
                except sqlite3.OperationalError as exc:
                    if "no such table" not in str(exc).lower():
                        raise
                    with self.core_db.session() as session:
                        fresh_reg = session.execute(
                            text(
                                "SELECT table_name, embed_dim FROM vector_index_registry "
                                "WHERE visibility_scope = :sc AND status = 'ACTIVE' LIMIT 1"
                            ),
                            {"sc": sc},
                        ).mappings().first()
                    fresh_tbl = str(fresh_reg["table_name"]) if fresh_reg else ""
                    fresh_dim = int(fresh_reg["embed_dim"]) if fresh_reg else 0
                    if (
                        fresh_tbl
                        and fresh_dim == len(q_vec)
                        and store.table_exists(fresh_tbl)
                    ):
                        for cid, dist in store.search_knn(fresh_tbl, q_vec, top_k=fetch_k):
                            vec_scores[cid] = max(
                                vec_scores.get(cid, 0.0), distance_to_similarity(dist)
                            )
                    else:
                        vec_race_degraded = True

        bm25_scores: dict[int, float] = {}
        fts_query, terms = build_fts5_match_query(cleaned_query)
        if fts_query:
            with self.core_db.session() as session:
                fts_rows = session.execute(
                    text(
                        f"""
                        SELECT f.chunk_id, bm25(kb_chunks_fts) AS rank_score
                        FROM kb_chunks_fts f
                        WHERE kb_chunks_fts MATCH :q
                          AND f.visibility_scope IN ({scope_ph})
                        ORDER BY rank_score ASC
                        LIMIT :lim
                        """
                    ),
                    {"q": fts_query, "lim": fetch_k, **scope_params},
                ).mappings().all()
            for r in fts_rows:
                bm25_scores[int(r["chunk_id"])] = bm25_to_similarity(float(r["rank_score"]))

        is_macro = is_macro_overview_query(cleaned_query)
        digest_fallback_ids: set[int] = set()
        if is_macro:
            with self.core_db.session() as session:
                d_rows = session.execute(
                    text(
                        f"""
                        SELECT c.id AS chunk_id
                        FROM kb_chunks c
                        INNER JOIN kb_documents d ON d.id = c.doc_id
                        WHERE c.is_active = 1
                          AND d.status = 'PUBLISHED'
                          AND d.doc_kind = 'TOPIC_DIGEST'
                          AND c.visibility_scope IN ({scope_ph}){phase_sql}
                        ORDER BY d.updated_at DESC, c.chunk_index ASC
                        LIMIT 24
                        """
                    ),
                    {**scope_params, **phase_params},
                ).mappings().all()
            for r in d_rows:
                digest_fallback_ids.add(int(r["chunk_id"]))

        cand_ids = sorted(set(vec_scores) | set(bm25_scores) | digest_fallback_ids)
        if not cand_ids:
            return RetrievalResult(
                query=cleaned_query,
                search_scope=search_scope,
                hits=[],
                assembled_context_preview="",
                debug_meta={
                    "filtered_non_published_docs": filtered_out_docs,
                    "vec_hits_count": len(vec_scores),
                    "bm25_hits_count": len(bm25_scores),
                    "is_macro_query": is_macro,
                    "digest_boost_applied": False,
                    "digest_hit_count": 0,
                    "active_phase": cur_active,
                    "inherited_phases": inh_phases,
                },
            )

        ph = ",".join(f":c_{i}" for i in range(len(cand_ids)))
        params = {f"c_{i}": cid for i, cid in enumerate(cand_ids)}
        with self.core_db.session() as session:
            rows = session.execute(
                text(
                    f"""
                    SELECT c.id AS chunk_id, c.doc_id, c.visibility_scope, c.content, c.created_at,
                           d.doc_kind, d.title, d.topic_name, d.phase AS doc_phase,
                           d.status AS doc_status, d.source_raw_msg_ids_json
                    FROM kb_chunks c
                    INNER JOIN kb_documents d ON d.id = c.doc_id
                    WHERE c.id IN ({ph})
                      AND c.is_active = 1
                      AND d.status = 'PUBLISHED'
                      AND c.visibility_scope IN ({scope_ph}){phase_sql}
                    """
                ),
                {**params, **scope_params, **phase_params},
            ).mappings().all()

        w_sum = max(1e-6, vec_weight + bm25_weight)
        w_vec = vec_weight / w_sum
        w_bm25 = bm25_weight / w_sum
        candidates: list[RetrievalHit] = []
        digest_boost_applied = False

        for row in rows:
            cid = int(row["chunk_id"])
            v_sc = vec_scores.get(cid, 0.0)
            b_sc = bm25_scores.get(cid, 0.0)
            fused = round(w_vec * v_sc + w_bm25 * b_sc, 6)
            doc_kind_val = str(row["doc_kind"])
            if is_macro and doc_kind_val == "TOPIC_DIGEST":
                title_topic = f"{row['title']} {row['topic_name']} {row['content']}".lower()
                topic_overlap = sum(1 for t in terms if t.lower() in title_topic)
                base_floor = 0.25 if topic_overlap > 0 else 0.05
                fused = min(1.0, round(max(fused, base_floor) * 1.35 + 0.15, 6))
                digest_boost_applied = True
            if fused < min_score:
                continue
            scope_val: VisibilityScope = row["visibility_scope"]
            badge = "[公开]" if scope_val == "PUBLIC_GROUP" else "[私密]"
            content_str = str(row["content"])
            matched = [t for t in terms if t.lower() in content_str.lower()]
            doc_phase_val = str(row["doc_phase"] or "INCUBATION")
            p_rel = phase_relation_for(doc_phase_val, cur_active, inh_phases)
            candidates.append(
                RetrievalHit(
                    chunk_id=cid,
                    doc_id=str(row["doc_id"]),
                    visibility_scope=scope_val,
                    scope_badge=badge,
                    title=str(row["title"]),
                    content=content_str,
                    topic_name=str(row["topic_name"]),
                    doc_kind=doc_kind_val,
                    vec_score=v_sc,
                    bm25_score=b_sc,
                    fused_score=fused,
                    matched_terms=matched,
                    source_raw_msg_ids=json.loads(row["source_raw_msg_ids_json"] or "[]"),
                    created_at=str(row["created_at"]),
                    phase=doc_phase_val,
                    phase_relation=p_rel,  # type: ignore[arg-type]
                )
            )

        entity_boost_docs: set[str] = set()
        if use_entity_graph and self.entity_graph is not None:
            vis_arg: VisibilityScope | None = (
                "PUBLIC_GROUP"
                if search_scope == "PUBLIC_ONLY"
                else ("PRIVATE_OWNER" if search_scope == "PRIVATE_ONLY" else None)
            )
            entity_boost_docs = self.entity_graph.find_related_doc_ids_for_query(
                cleaned_query,
                visibility_scope=vis_arg,
                public_only=(search_scope == "PUBLIC_ONLY"),
            )

        active_reranker = self.reranker_map.get(reranker_mode or "", self.reranker)
        if entity_boost_docs and hasattr(active_reranker, "rerank") and reranker_mode in ("rrf", "remote"):
            reranked = await active_reranker.rerank(
                cleaned_query, candidates, max(1, top_k), entity_boost_doc_ids=entity_boost_docs  # type: ignore[call-arg]
            )
        else:
            reranked = await active_reranker.rerank(cleaned_query, candidates, max(1, top_k))
        digest_hit_count = sum(1 for h in reranked if h.doc_kind == "TOPIC_DIGEST")
        context_lines = [
            f"{hit.scope_badge}《{hit.title}》({hit.doc_kind} / doc={hit.doc_id}):\n{hit.content}"
            for hit in reranked
        ]
        return RetrievalResult(
            query=cleaned_query,
            search_scope=search_scope,
            hits=reranked,
            assembled_context_preview="\n\n---\n\n".join(context_lines),
            debug_meta={
                "filtered_non_published_docs": filtered_out_docs,
                "vec_hits_count": len(vec_scores),
                "bm25_hits_count": len(bm25_scores),
                "matched_terms": terms,
                "used_reranker": type(active_reranker).__name__,
                "reranker_mode": reranker_mode or "default",
                "entity_boost_count": len(entity_boost_docs),
                "is_macro_query": is_macro,
                "digest_boost_applied": digest_boost_applied,
                "digest_hit_count": digest_hit_count,
                "vec_race_degraded": vec_race_degraded,
                "active_phase": cur_active,
                "inherited_phases": inh_phases,
            },
        )


__all__ = ["NoOpReranker", "PrivateDebugRetriever", "PublicRetriever"]
