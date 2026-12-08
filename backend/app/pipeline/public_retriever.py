"""群聊公开混合检索器（严格遵守代码铁律 #1：严禁导入或注入私密向量库）。"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from typing import Any

from sqlalchemy import text

from app.db.core import CoreDatabaseManager
from app.db.init_db import DEFAULT_PROFILE_ID
from app.db.vectors import PublicVectorStore
from app.memory.entity_graph import EntityGraphService
from app.pipeline.contracts import (
    EmbedderProtocol,
    IsolationViolationError,
    RerankerProtocol,
    RetrievalHit,
    RetrievalResult,
    RetrieverProtocol,
)
from app.pipeline.text_utils import (
    bm25_to_similarity,
    build_fts5_match_query,
    distance_to_similarity,
    is_macro_overview_query,
    phase_relation_for,
)


class _DefaultPublicPassThroughReranker:
    """内置默认重排器：按融合分降序截取 Top-K。"""

    async def rerank(
        self, query: str, hits: list[RetrievalHit], top_k: int
    ) -> list[RetrievalHit]:
        del query
        return sorted(hits, key=lambda h: h.fused_score, reverse=True)[:top_k]


class PublicRetriever(RetrieverProtocol):
    """QQ 群聊专用公开检索通道：仅挂载 PublicVectorStore 且只读 v_public_published_docs 门禁视图。"""

    def __init__(
        self,
        core_db: CoreDatabaseManager,
        public_vec: PublicVectorStore,
        embedder: EmbedderProtocol,
        reranker: RerankerProtocol | None = None,
        reranker_map: dict[str, RerankerProtocol] | None = None,
        entity_graph: EntityGraphService | None = None,
    ) -> None:
        if not isinstance(public_vec, PublicVectorStore) or public_vec.scope != "PUBLIC_GROUP":
            raise IsolationViolationError("PublicRetriever 仅允许注入纯公开物理向量库实例")
        self.core_db = core_db
        self.public_vec = public_vec
        self.embedder = embedder
        self.reranker = reranker or _DefaultPublicPassThroughReranker()
        self.reranker_map = reranker_map or {}
        self.entity_graph = entity_graph

    def _resolve_phase_context(
        self,
        *,
        group_id: str = "",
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
        gid_clean = str(group_id or "").strip()
        if not cur_active or inh_list is None:
            with self.core_db.session() as session:
                prof = None
                if gid_clean and gid_clean != "GLOBAL_OWNER":
                    prof = session.execute(
                        text(
                            "SELECT active_phase, inherited_phases_json "
                            "FROM group_profiles WHERE qq_group_id = :gid AND id != 'GLOBAL_OWNER' LIMIT 1"
                        ),
                        {"gid": gid_clean},
                    ).mappings().first()
                if prof is None:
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

    def _resolve_group_mount_clause(
        self,
        *,
        group_id: str,
        allowed_phases: Sequence[str] | None,
    ) -> tuple[str, dict[str, Any], list[dict[str, Any]]]:
        """构造严格遵守 agent_kb_mount 的跨群只读公开库隔离 SQL 片段（代码铁律 #1）。"""
        phase_cond = ""
        params: dict[str, Any] = {}
        if allowed_phases:
            ph_keys = ",".join(f":ph_{i}" for i in range(len(allowed_phases)))
            phase_cond = f" AND d.phase IN ({ph_keys})"
            params.update({f"ph_{i}": p for i, p in enumerate(allowed_phases)})

        gid_clean = str(group_id or "").strip()
        if not gid_clean:
            return phase_cond, params, []

        is_primary = False
        mounts: list[dict[str, Any]] = []
        with self.core_db.session() as session:
            prof = session.execute(
                text(
                    "SELECT id FROM group_profiles "
                    "WHERE qq_group_id = :gid AND id != 'GLOBAL_OWNER' LIMIT 1"
                ),
                {"gid": gid_clean},
            ).mappings().first()
            if prof is not None:
                pid = str(prof["id"])
                is_primary = pid == DEFAULT_PROFILE_ID
                mount_rows = session.execute(
                    text(
                        "SELECT target_group_id, target_phase FROM agent_kb_mount "
                        "WHERE profile_id = :pid AND visibility_scope = 'PUBLIC_GROUP' AND is_enabled = 1"
                    ),
                    {"pid": pid},
                ).mappings().all()
                mounts = [
                    {
                        "target_group_id": str(m["target_group_id"]).strip(),
                        "target_phase": str(m["target_phase"] or "*").strip().upper() or "*",
                    }
                    for m in mount_rows
                    if str(m["target_group_id"] or "").strip()
                ]
            else:
                # 兼容测试沙盒或单群尚未绑定 qq_group_id 时的默认主群
                default_prof = session.execute(
                    text("SELECT qq_group_id FROM group_profiles WHERE id = :pid LIMIT 1"),
                    {"pid": DEFAULT_PROFILE_ID},
                ).mappings().first()
                default_gid = str(default_prof["qq_group_id"] or "").strip() if default_prof else ""
                is_primary = (not default_gid) or (gid_clean == default_gid) or (gid_clean == "sandbox_group")

        params["own_gid"] = gid_clean
        own_group_expr = "(d.group_id = :own_gid OR COALESCE(d.group_id, '') = '')" if is_primary else "d.group_id = :own_gid"
        own_branch = f"({own_group_expr}{phase_cond})"

        branches = [own_branch]
        for idx, m in enumerate(mounts):
            mg_key = f"mgid_{idx}"
            params[mg_key] = m["target_group_id"]
            if m["target_phase"] in ("*", "ALL"):
                branches.append(f"(d.group_id = :{mg_key})")
            else:
                mp_key = f"mph_{idx}"
                params[mp_key] = m["target_phase"]
                branches.append(f"(d.group_id = :{mg_key} AND d.phase = :{mp_key})")

        return f" AND ({' OR '.join(branches)})", params, mounts

    async def retrieve(
        self,
        query: str,
        *,
        top_k: int = 5,
        vec_weight: float = 0.65,
        bm25_weight: float = 0.35,
        min_score: float = 0.0,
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
                search_scope="PUBLIC_ONLY",
                hits=[],
                assembled_context_preview="",
                debug_meta={"reason": "EMPTY_QUERY"},
            )

        cur_active, inh_phases, allowed_phases = self._resolve_phase_context(
            group_id=group_id,
            active_phase=active_phase,
            inherited_phases=inherited_phases,
            include_all_phases=include_all_phases,
        )
        scope_sql, scope_params, applied_mounts = self._resolve_group_mount_clause(
            group_id=group_id,
            allowed_phases=allowed_phases,
        )

        fetch_k = min(max(top_k * (8 if allowed_phases else 4), 32 if allowed_phases else 20), 200)
        vec_scores: dict[int, float] = {}
        bm25_scores: dict[int, float] = {}

        with self.core_db.session() as session:
            active_pub_count = int(
                session.execute(
                    text(
                        f"""
                        SELECT COUNT(*)
                        FROM kb_chunks c
                        INNER JOIN v_public_published_docs d ON d.id = c.doc_id
                        WHERE c.is_active = 1{scope_sql}
                        """
                    ),
                    scope_params,
                ).scalar_one()
            )
            reg_row = session.execute(
                text(
                    "SELECT table_name FROM vector_index_registry "
                    "WHERE visibility_scope = 'PUBLIC_GROUP' AND status = 'ACTIVE' LIMIT 1"
                )
            ).mappings().first()

        if active_pub_count == 0:
            return RetrievalResult(
                query=cleaned_query,
                search_scope="PUBLIC_ONLY",
                hits=[],
                assembled_context_preview="",
                debug_meta={
                    "reason": "EMPTY_PUBLIC_KB",
                    "vec_hits_count": 0,
                    "bm25_hits_count": 0,
                    "active_phase": cur_active,
                    "inherited_phases": inh_phases,
                    "group_id": group_id,
                    "mounted_targets": applied_mounts,
                },
            )

        # 1. 公开物理库向量召回（容错应对影子切流瞬间旧表刚被 DROP 的窗口竞态）
        table_name = str(reg_row["table_name"]) if reg_row else ""
        vec_race_degraded = False
        if table_name and self.public_vec.table_exists(table_name):
            q_vec, _model_id, _dim, _billing = await self.embedder.embed_query(
                cleaned_query, module_name="QA_CREATION", group_id=group_id
            )
            try:
                for cid, dist in self.public_vec.search_knn(table_name, q_vec, top_k=fetch_k):
                    vec_scores[cid] = distance_to_similarity(dist)
            except sqlite3.OperationalError as exc:
                if "no such table" not in str(exc).lower():
                    raise
                with self.core_db.session() as session:
                    fresh_reg = session.execute(
                        text(
                            "SELECT table_name, embed_dim FROM vector_index_registry "
                            "WHERE visibility_scope = 'PUBLIC_GROUP' AND status = 'ACTIVE' LIMIT 1"
                        )
                    ).mappings().first()
                fresh_tbl = str(fresh_reg["table_name"]) if fresh_reg else ""
                fresh_dim = int(fresh_reg["embed_dim"]) if fresh_reg else 0
                if (
                    fresh_tbl
                    and fresh_dim == len(q_vec)
                    and self.public_vec.table_exists(fresh_tbl)
                ):
                    for cid, dist in self.public_vec.search_knn(fresh_tbl, q_vec, top_k=fetch_k):
                        vec_scores[cid] = distance_to_similarity(dist)
                else:
                    vec_race_degraded = True

        # 2. FTS5 BM25 中文分词召回
        fts_query, terms = build_fts5_match_query(cleaned_query)
        if fts_query:
            with self.core_db.session() as session:
                fts_rows = session.execute(
                    text(
                        """
                        SELECT f.chunk_id, bm25(kb_chunks_fts) AS rank_score
                        FROM kb_chunks_fts f
                        WHERE kb_chunks_fts MATCH :q
                          AND f.visibility_scope = 'PUBLIC_GROUP'
                        ORDER BY rank_score ASC
                        LIMIT :lim
                        """
                    ),
                    {"q": fts_query, "lim": fetch_k},
                ).mappings().all()
            for r in fts_rows:
                bm25_scores[int(r["chunk_id"])] = bm25_to_similarity(float(r["rank_score"]))

        # 2.5 宏观综述提问：从只读安全视图补充公开专题滚动摘要（TOPIC_DIGEST）进入层次化候选池
        is_macro = is_macro_overview_query(cleaned_query)
        digest_fallback_ids: set[int] = set()
        if is_macro:
            with self.core_db.session() as session:
                digest_rows = session.execute(
                    text(
                        f"""
                        SELECT c.id AS chunk_id, d.topic_name, d.title
                        FROM kb_chunks c
                        INNER JOIN v_public_published_docs d ON d.id = c.doc_id
                        WHERE c.is_active = 1
                          AND c.visibility_scope = 'PUBLIC_GROUP'
                          AND d.doc_kind = 'TOPIC_DIGEST'{scope_sql}
                        ORDER BY d.updated_at DESC, c.chunk_index ASC
                        LIMIT 24
                        """
                    ),
                    scope_params,
                ).mappings().all()
            for r in digest_rows:
                digest_fallback_ids.add(int(r["chunk_id"]))

        cand_ids = sorted(set(vec_scores) | set(bm25_scores) | digest_fallback_ids)
        if not cand_ids:
            return RetrievalResult(
                query=cleaned_query,
                search_scope="PUBLIC_ONLY",
                hits=[],
                assembled_context_preview="",
                debug_meta={
                    "vec_hits_count": len(vec_scores),
                    "bm25_hits_count": len(bm25_scores),
                    "is_macro_query": is_macro,
                    "digest_boost_applied": False,
                    "digest_hit_count": 0,
                    "active_phase": cur_active,
                    "inherited_phases": inh_phases,
                },
            )

        # 3. 强制通过安全门禁只读视图 v_public_published_docs 过滤公开已定稿数据（含跨群挂载与时期过滤）
        ph = ",".join(f":c_{i}" for i in range(len(cand_ids)))
        params: dict[str, Any] = {f"c_{i}": cid for i, cid in enumerate(cand_ids)}
        params.update(scope_params)
        with self.core_db.session() as session:
            rows = session.execute(
                text(
                    f"""
                    SELECT c.id AS chunk_id, c.doc_id, c.content, c.created_at,
                           d.doc_kind, d.title, d.topic_name, d.phase AS doc_phase,
                           d.source_raw_msg_ids_json
                    FROM kb_chunks c
                    INNER JOIN v_public_published_docs d ON d.id = c.doc_id
                    WHERE c.id IN ({ph})
                      AND c.is_active = 1
                      AND c.visibility_scope = 'PUBLIC_GROUP'{scope_sql}
                    """
                ),
                params,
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
                # 层次化 RAG：宏观提问加权专题滚动摘要层（含专题名命中加成），优先提供全局视野再下钻明细切片
                title_topic = f"{row['title']} {row['topic_name']} {row['content']}".lower()
                topic_overlap = sum(1 for t in terms if t.lower() in title_topic)
                base_floor = 0.25 if topic_overlap > 0 else 0.05
                fused = min(1.0, round(max(fused, base_floor) * 1.35 + 0.15, 6))
                digest_boost_applied = True
            if fused < min_score:
                continue
            content_str = str(row["content"])
            matched = [t for t in terms if t.lower() in content_str.lower()]
            doc_phase_val = str(row["doc_phase"] or "INCUBATION")
            p_rel = phase_relation_for(doc_phase_val, cur_active, inh_phases)
            candidates.append(
                RetrievalHit(
                    chunk_id=cid,
                    doc_id=str(row["doc_id"]),
                    visibility_scope="PUBLIC_GROUP",
                    scope_badge="[公开]",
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
            entity_boost_docs = self.entity_graph.find_related_doc_ids_for_query(
                cleaned_query, public_only=True
            )

        active_reranker = self.reranker_map.get(reranker_mode or "", self.reranker)
        if entity_boost_docs and hasattr(active_reranker, "score_hits"):
            reranked = await active_reranker.rerank(
                cleaned_query, candidates, max(1, top_k), entity_boost_doc_ids=entity_boost_docs  # type: ignore[call-arg]
            )
        else:
            reranked = await active_reranker.rerank(cleaned_query, candidates, max(1, top_k))
        digest_hit_count = sum(1 for h in reranked if h.doc_kind == "TOPIC_DIGEST")
        context_lines = [
            f"{hit.scope_badge}《{hit.title}》(doc={hit.doc_id}):\n{hit.content}"
            for hit in reranked
        ]
        return RetrievalResult(
            query=cleaned_query,
            search_scope="PUBLIC_ONLY",
            hits=reranked,
            assembled_context_preview="\n\n---\n\n".join(context_lines),
            debug_meta={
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
                "group_id": group_id,
                "mounted_targets": applied_mounts,
            },
        )
