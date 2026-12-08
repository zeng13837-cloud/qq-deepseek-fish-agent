"""Phase 12 专业白盒实验室 4 合 1 后端引擎（70% RAG/数据库工程 + 30% Agent/深度学习直觉）。

严格遵守 Zero Mock 三大硬标准：
1. 100% 绑定 core.db / kb_public_vec.db / kb_private_vec.db 真实数据，严禁写死假数据；
2. 内置新手阶梯导览路线与专业术语白话三件套气泡；
3. 每次控制变量实验与病例闯关均输出白话因果归因结论。
"""

from __future__ import annotations

import json
import math
import struct
from typing import Any, Literal

from sqlalchemy import text

from app.config import Settings
from app.db.core import CoreDatabaseManager
from app.db.vectors import PrivateVectorStore, PublicVectorStore
from app.gateway.finops_breaker import BudgetTrippedError, ProviderUnavailableError
from app.memory.injector import LayeredPromptInjector
from app.pipeline.contracts import ChunkConfig, SearchScope
from app.pipeline.registry import PipelineRegistry
from app.pipeline.text_utils import TokenEstimator, extract_query_terms, now_cst_iso
from app.services.golden_eval import GoldenEvalService

_CURRICULUM_LADDER: tuple[dict[str, Any], ...] = (
    {
        "step": 1,
        "key": "ingest_clean",
        "title": "数据流入与清洗",
        "weight_group": "MAIN_70",
        "summary": "理解 QQ 消息/卡片/附件如何 0-Token 落入不可变原始湖，再经降噪与分流。",
        "target_module": "xray",
    },
    {
        "step": 2,
        "key": "chunk_vector",
        "title": "切片与向量化",
        "weight_group": "MAIN_70",
        "summary": "观察文本如何切成带重叠的语义块，并分别写入公开与私密双物理向量库。",
        "target_module": "sandbox",
    },
    {
        "step": 3,
        "key": "hybrid_rerank",
        "title": "混合检索与精排",
        "weight_group": "MAIN_70",
        "summary": "调节向量/BM25 权重、RRF 精排与同轨实体图谱，对比黄金题分数 Delta。",
        "target_module": "sandbox",
    },
    {
        "step": 4,
        "key": "db_mapping",
        "title": "数据库表映射与物理隔离",
        "weight_group": "MAIN_70",
        "summary": "透视 core.db 26 张表、v_public_published_docs 只读视图与双向量库边界。",
        "target_module": "xray",
    },
    {
        "step": 5,
        "key": "agent_dl",
        "title": "Agent 决策与深度学习直觉",
        "weight_group": "ADV_30",
        "summary": "回放 L0/L1/L2 分层注入与脱敏过程，直观看懂 Embedding 余弦聚簇与窗口衰减。",
        "target_module": "agent_dl",
    },
)

_GLOSSARY_BUBBLES: tuple[dict[str, str], ...] = (
    {
        "term": "物理双向量库",
        "one_line": "把公开和私密知识拆进两个完全独立的 SQLite 向量文件，而不是靠一个 if 条件过滤。",
        "engineering_role": "从数据库连接层彻底杜绝群聊问答意外召回主人私密笔记。",
        "dafeiyu_location": "data/db/kb_public_vec.db 与 kb_private_vec.db (PublicRetriever / PrivateDebugRetriever)",
    },
    {
        "term": "RRF 倒数排名精排",
        "one_line": "不依赖各自绝对分数，而是把向量排名和关键词排名按 1/(k+名次) 重新融合排序。",
        "engineering_role": "0-Token 消除向量余弦分和 BM25 分量纲差异导致的排序偏科。",
        "dafeiyu_location": "backend/app/pipeline/reranker.py (RrfMetadataReranker)",
    },
    {
        "term": "entity_relations 双轨图谱",
        "one_line": "记录人、灵感、附件、专题之间关系的小账本，并且每条关系都写死公开或私密标签。",
        "engineering_role": "让卡片底部展示同轨关联脉络，并辅助检索召回关联上下文。",
        "dafeiyu_location": "core.db entity_relations 表 (backend/app/memory/entity_graph.py)",
    },
    {
        "term": "L0/L1/L2 分层注入",
        "one_line": "把核心底线(L0≤800T)、规则画像(L1)和检索证据(L2)按优先级装进大模型提示词。",
        "engineering_role": "防止上下文塞爆冲淡核心人设，并确保群聊严格过滤私密层。",
        "dafeiyu_location": "backend/app/memory/injector.py (LayeredPromptInjector)",
    },
    {
        "term": "Embedding 余弦相似度",
        "one_line": "把两段文字变成高维空间里的两个箭头，夹角越小代表语义越接近。",
        "engineering_role": "让“本地大模型省钱方案”也能召回写着“Ollama 零成本推理”的笔记。",
        "dafeiyu_location": "backend/app/pipeline/embedder.py (DualTrackEmbedder)",
    },
)


def _unpack_f32_blob(blob: bytes) -> list[float]:
    if not blob or len(blob) % 4 != 0:
        return []
    count = len(blob) // 4
    return list(struct.unpack(f"<{count}f", blob))


def _cosine_sim(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na <= 1e-12 or nb <= 1e-12:
        return 0.0
    return round(dot / (na * nb), 4)


class WhiteboxLabService:
    """4 合 1 白盒实验室后端：X 光显微镜、控制变量沙盒、真实病例微任务、Agent/深度学习透视。"""

    def __init__(
        self,
        *,
        core_db: CoreDatabaseManager,
        public_vec: PublicVectorStore,
        private_vec: PrivateVectorStore,
        settings: Settings,
        pipeline_registry: PipelineRegistry,
        layered_injector: LayeredPromptInjector,
        estimator: TokenEstimator | None = None,
    ) -> None:
        self.core_db = core_db
        self.public_vec = public_vec
        self.private_vec = private_vec
        self.settings = settings
        self.pipeline_registry = pipeline_registry
        self.layered_injector = layered_injector
        self.estimator = estimator or TokenEstimator()

    def get_curriculum(self) -> dict[str, Any]:
        """返回新手阶梯导览路线、70/30 教学权重配比与白话三件套术语气泡。"""
        return {
            "weights": {"rag_and_db_pct": 70, "agent_and_dl_pct": 30},
            "ladder": list(_CURRICULUM_LADDER),
            "glossary_bubbles": list(_GLOSSARY_BUBBLES),
        }

    # ------------------------------------------------------------------
    # 模块 ①：全链路 X 光显微镜（Zero Mock 真实库映射）
    # ------------------------------------------------------------------

    def list_xray_candidates(self, limit: int = 24) -> dict[str, Any]:
        """0-Token 列出可供 X 光显微镜透视的真实文档、原始消息与附件样本。"""
        lim = max(1, min(100, int(limit)))
        with self.core_db.session() as session:
            docs = session.execute(
                text(
                    "SELECT id, title, visibility_scope, doc_kind, status, phase, "
                    "pipeline_step, updated_at "
                    "FROM kb_documents WHERE status != 'RECYCLE_BIN' AND doc_kind != 'PRIVATE_NOTE' "
                    "ORDER BY updated_at DESC LIMIT :lim"
                ),
                {"lim": lim},
            ).mappings().all()
            msgs = session.execute(
                text(
                    "SELECT id, source_type, visibility_scope, status, is_local_noise, "
                    "substr(plain_text, 1, 80) AS preview, created_at "
                    "FROM raw_messages ORDER BY created_at DESC LIMIT :lim"
                ),
                {"lim": lim},
            ).mappings().all()
            atts = session.execute(
                text(
                    "SELECT id, attachment_type, original_filename, visibility_scope, "
                    "parse_status, download_status, created_at "
                    "FROM raw_attachments ORDER BY created_at DESC LIMIT :lim"
                ),
                {"lim": lim},
            ).mappings().all()

        return {
            "kb_docs": [dict(d) for d in docs],
            "raw_messages": [dict(m) for m in msgs],
            "attachments": [dict(a) for a in atts],
        }

    def inspect_xray_trace(
        self, item_type: Literal["kb_doc", "raw_msg", "attachment"], item_id: str
    ) -> dict[str, Any]:
        """0-Token 展开真实数据的 5 节点全链路变换前后对比与底层数据库表映射。"""
        with self.core_db.session() as session:
            doc_row: dict[str, Any] | None = None
            raw_msgs: list[dict[str, Any]] = []
            raw_atts: list[dict[str, Any]] = []

            if item_type == "kb_doc":
                d = session.execute(
                    text("SELECT * FROM kb_documents WHERE id = :id"), {"id": item_id}
                ).mappings().first()
                if d is None:
                    raise ValueError(f"未找到知识库文档: {item_id}")
                doc_row = dict(d)
                mids = json.loads(doc_row.get("source_raw_msg_ids_json") or "[]")
                aids = json.loads(doc_row.get("source_att_ids_json") or "[]")
                if mids:
                    ph = ",".join(f":m_{i}" for i in range(len(mids)))
                    raw_msgs = [
                        dict(r)
                        for r in session.execute(
                            text(f"SELECT * FROM raw_messages WHERE id IN ({ph})"),
                            {f"m_{i}": m for i, m in enumerate(mids)},
                        ).mappings().all()
                    ]
                if aids:
                    ph = ",".join(f":a_{i}" for i in range(len(aids)))
                    raw_atts = [
                        dict(r)
                        for r in session.execute(
                            text(f"SELECT * FROM raw_attachments WHERE id IN ({ph})"),
                            {f"a_{i}": a for i, a in enumerate(aids)},
                        ).mappings().all()
                    ]
            elif item_type == "raw_msg":
                m = session.execute(
                    text("SELECT * FROM raw_messages WHERE id = :id"), {"id": item_id}
                ).mappings().first()
                if m is None:
                    raise ValueError(f"未找到原始消息: {item_id}")
                raw_msgs = [dict(m)]
                raw_atts = [
                    dict(r)
                    for r in session.execute(
                        text("SELECT * FROM raw_attachments WHERE raw_message_id = :id"),
                        {"id": item_id},
                    ).mappings().all()
                ]
                linked_doc = session.execute(
                    text(
                        "SELECT * FROM kb_documents "
                        "WHERE source_raw_msg_ids_json LIKE :pat LIMIT 1"
                    ),
                    {"pat": f"%{item_id}%"},
                ).mappings().first()
                if linked_doc:
                    doc_row = dict(linked_doc)
            else:
                a = session.execute(
                    text("SELECT * FROM raw_attachments WHERE id = :id"), {"id": item_id}
                ).mappings().first()
                if a is None:
                    raise ValueError(f"未找到原始附件: {item_id}")
                raw_atts = [dict(a)]
                if a.get("raw_message_id"):
                    m = session.execute(
                        text("SELECT * FROM raw_messages WHERE id = :id"),
                        {"id": a["raw_message_id"]},
                    ).mappings().first()
                    if m:
                        raw_msgs = [dict(m)]
                linked_doc = session.execute(
                    text(
                        "SELECT * FROM kb_documents "
                        "WHERE source_att_ids_json LIKE :pat LIMIT 1"
                    ),
                    {"pat": f"%{item_id}%"},
                ).mappings().first()
                if linked_doc:
                    doc_row = dict(linked_doc)

            chunks: list[dict[str, Any]] = []
            fts_count = 0
            rel_count = 0
            vec_reg: dict[str, Any] | None = None
            vec_present = False
            scope = (
                str(doc_row["visibility_scope"])
                if doc_row
                else str((raw_msgs[0] if raw_msgs else raw_atts[0])["visibility_scope"])
            )

            if doc_row:
                did = str(doc_row["id"])
                chunks = [
                    dict(r)
                    for r in session.execute(
                        text(
                            "SELECT id, chunk_uid, chunk_index, content, tokenized_content, "
                            "token_count, char_start, char_end, is_active "
                            "FROM kb_chunks WHERE doc_id = :id ORDER BY chunk_index ASC"
                        ),
                        {"id": did},
                    ).mappings().all()
                ]
                fts_count = int(
                    session.execute(
                        text("SELECT COUNT(*) FROM kb_chunks_fts WHERE doc_id = :id"),
                        {"id": did},
                    ).scalar_one()
                )
                rel_count = int(
                    session.execute(
                        text(
                            "SELECT COUNT(*) FROM entity_relations "
                            "WHERE src_type = 'INSIGHT' AND src_id = :id"
                        ),
                        {"id": did},
                    ).scalar_one()
                )
            reg = session.execute(
                text(
                    "SELECT visibility_scope, embed_model_id, embed_dim, vec_db_filename, table_name "
                    "FROM vector_index_registry WHERE visibility_scope = :sc AND status = 'ACTIVE' LIMIT 1"
                ),
                {"sc": scope},
            ).mappings().first()
            if reg:
                vec_reg = dict(reg)
                if chunks:
                    store = self.public_vec if scope == "PUBLIC_GROUP" else self.private_vec
                    cids = [int(c["id"]) for c in chunks]
                    tbl = str(vec_reg["table_name"])
                    if store.table_exists(tbl):
                        blobs = store.fetch_vectors_by_chunk_ids(tbl, cids)
                        vec_present = len(blobs) > 0

        raw_preview = "\n".join(str(m.get("plain_text") or "") for m in raw_msgs).strip()
        att_preview = "\n".join(
            f"[{a.get('attachment_type')}] {a.get('original_filename')} ({a.get('parse_status')}): "
            f"{str(a.get('extracted_text_md') or '')[:200]}"
            for a in raw_atts
        ).strip()
        screen_sug = None
        if raw_msgs and raw_msgs[0].get("screen_suggestion_json"):
            try:
                screen_sug = json.loads(str(raw_msgs[0]["screen_suggestion_json"]))
            except ValueError:
                screen_sug = None

        vec_db_file = "kb_public_vec.db" if scope == "PUBLIC_GROUP" else "kb_private_vec.db"
        nodes = [
            {
                "step": 1,
                "key": "raw_ingest",
                "title": "原始落盘（0-Token 不可变湖）",
                "status": "DONE" if (raw_msgs or raw_atts) else "SKIPPED",
                "before": "QQ/Web 原始事件或上传字节流",
                "after": raw_preview[:400] or att_preview[:400] or "（直接新建文档，无前置消息）",
                "tables": [
                    {
                        "db_file": "core.db",
                        "table": "raw_messages / raw_attachments",
                        "primary_keys": [str(m["id"]) for m in raw_msgs] + [str(a["id"]) for a in raw_atts],
                        "why_isolated": "不可变原始证据湖，按 visibility_scope 打标。",
                    }
                ],
            },
            {
                "step": 2,
                "key": "clean_route",
                "title": "降噪、分流与附件解析",
                "status": "DONE" if (raw_msgs or raw_atts or doc_row) else "PENDING",
                "before": raw_preview[:240] or "待解析原始媒体/链接",
                "after": (
                    json.dumps(screen_sug, ensure_ascii=False)[:400]
                    if screen_sug
                    else (att_preview[:400] or (str(doc_row["content_md"])[:300] if doc_row else "等待清洗"))
                ),
                "tables": [
                    {
                        "db_file": "core.db",
                        "table": "raw_messages (screen_suggestion_json) / kb_documents",
                        "primary_keys": [str(doc_row["id"])] if doc_row else [],
                        "why_isolated": "同源双轨拆分：公开正文与 PRIVATE_NOTE 物理分行存储。",
                    }
                ],
            },
            {
                "step": 3,
                "key": "chunking",
                "title": "语义切片（重叠窗口 + jieba 分词）",
                "status": "DONE" if chunks else "PENDING",
                "before": str(doc_row["content_md"])[:300] if doc_row else "尚未生成知识库文档",
                "after": (
                    f"共切出 {len(chunks)} 段活跃切片，首段示例：{chunks[0]['content'][:220]}"
                    if chunks
                    else "尚未定稿切片"
                ),
                "tables": [
                    {
                        "db_file": "core.db",
                        "table": "kb_chunks + kb_chunks_fts",
                        "primary_keys": [str(c["id"]) for c in chunks[:10]],
                        "why_isolated": f"已写入 {fts_count} 条 FTS5 全文检索倒排记录。",
                    }
                ],
            },
            {
                "step": 4,
                "key": "vector_index",
                "title": "向量化与双物理库落位",
                "status": "DONE" if vec_present else ("PENDING" if doc_row else "SKIPPED"),
                "before": f"待编码切片数：{len(chunks)}",
                "after": (
                    f"已落入 {vec_reg['table_name']}（dim={vec_reg['embed_dim']}，实体边={rel_count}）"
                    if vec_reg and vec_present
                    else "尚未写入向量索引或暂无切片"
                ),
                "tables": [
                    {
                        "db_file": vec_db_file,
                        "table": str(vec_reg["table_name"]) if vec_reg else "vec0_uninitialized",
                        "primary_keys": [str(c["id"]) for c in chunks[:10]],
                        "why_isolated": (
                            f"物理独立数据库文件 {vec_db_file}，群聊 PublicRetriever 物理禁连私密库。"
                        ),
                    },
                    {
                        "db_file": "core.db",
                        "table": "entity_relations + v_public_published_docs",
                        "primary_keys": [str(doc_row["id"])] if doc_row else [],
                        "why_isolated": f"同轨实体关系边数：{rel_count}；群聊仅通过只读安全视图读取公开已发布文档。",
                    },
                ],
            },
        ]

        return {
            "item_type": item_type,
            "item_id": item_id,
            "visibility_scope": scope,
            "doc_summary": (
                {
                    "id": doc_row["id"],
                    "title": doc_row["title"],
                    "status": doc_row["status"],
                    "doc_kind": doc_row["doc_kind"],
                    "phase": doc_row["phase"],
                }
                if doc_row
                else None
            ),
            "nodes": nodes,
            "chunk_count": len(chunks),
            "fts_count": fts_count,
            "entity_relation_count": rel_count,
            "vector_indexed": vec_present,
        }

    # ------------------------------------------------------------------
    # 模块 ②：控制变量互动沙盒（左右对比 + 黄金题 Delta + 白话归因）
    # ------------------------------------------------------------------

    async def _eval_single_config(
        self,
        *,
        query: str,
        search_scope: SearchScope,
        cfg: dict[str, Any],
        golden_rows: list[dict[str, Any]],
    ) -> dict[str, Any]:
        retriever = self.pipeline_registry.get_debug_retriever()
        top_k = max(1, min(20, int(cfg.get("top_k") or 5)))
        vec_w = float(cfg.get("vec_weight", 0.65))
        bm25_w = float(cfg.get("bm25_weight", 0.35))
        min_sc = float(cfg.get("min_score", 0.0))
        reranker_mode = str(cfg.get("reranker_mode") or "noop")
        use_entity = bool(cfg.get("use_entity_graph", False))

        ret = await retriever.retrieve(
            query,
            top_k=top_k,
            vec_weight=vec_w,
            bm25_weight=bm25_w,
            min_score=min_sc,
            search_scope=search_scope,
            reranker_mode=reranker_mode,
            use_entity_graph=use_entity,
        )

        golden_scores: list[dict[str, Any]] = []
        for g in golden_rows:
            g_ret = await retriever.retrieve(
                g["query_text"],
                top_k=top_k,
                vec_weight=vec_w,
                bm25_weight=bm25_w,
                min_score=min_sc,
                search_scope=g["search_scope"],
                reranker_mode=reranker_mode,
                use_entity_graph=use_entity,
            )
            scored = GoldenEvalService._score_hits(
                g["expected_doc_ids"], g["expected_keywords"], g_ret.hits
            )
            golden_scores.append({"id": g["id"], "title": g["title"], **scored})

        avg_golden = (
            round(sum(x["score"] for x in golden_scores) / len(golden_scores), 4)
            if golden_scores
            else None
        )
        return {
            "config": {
                "top_k": top_k,
                "vec_weight": vec_w,
                "bm25_weight": bm25_w,
                "min_score": min_sc,
                "reranker_mode": reranker_mode,
                "use_entity_graph": use_entity,
            },
            "hits": [
                {
                    "chunk_id": h.chunk_id,
                    "doc_id": h.doc_id,
                    "title": h.title,
                    "scope_badge": h.scope_badge,
                    "vec_score": h.vec_score,
                    "bm25_score": h.bm25_score,
                    "fused_score": h.fused_score,
                    "rerank_score": h.rerank_score,
                    "matched_terms": h.matched_terms,
                    "preview": h.content[:180],
                }
                for h in ret.hits
            ],
            "debug_meta": ret.debug_meta,
            "golden_avg_score": avg_golden,
            "golden_details": golden_scores,
        }

    async def run_sandbox_compare(
        self,
        *,
        query: str,
        search_scope: SearchScope = "ALL",
        baseline: dict[str, Any],
        experiment: dict[str, Any],
        golden_query_ids: list[str] | None = None,
        sample_text: str | None = None,
    ) -> dict[str, Any]:
        """运行两组参数控制变量对比，支持切片 A/B、Reranker/实体开关与黄金题 Delta 归因。"""
        golden_rows: list[dict[str, Any]] = []
        if golden_query_ids:
            ph = ",".join(f":gq_{i}" for i in range(len(golden_query_ids)))
            params = {f"gq_{i}": qid for i, qid in enumerate(golden_query_ids)}
            with self.core_db.session() as session:
                rows = session.execute(
                    text(f"SELECT * FROM golden_queries WHERE id IN ({ph})"), params
                ).mappings().all()
            golden_rows = [GoldenEvalService._row_to_dict(r) for r in rows]

        base_res = await self._eval_single_config(
            query=query, search_scope=search_scope, cfg=baseline, golden_rows=golden_rows
        )
        exp_res = await self._eval_single_config(
            query=query, search_scope=search_scope, cfg=experiment, golden_rows=golden_rows
        )

        chunk_ab: dict[str, Any] | None = None
        if sample_text and sample_text.strip():
            chunker = self.pipeline_registry.get_chunker()
            cfg_a = ChunkConfig(
                strategy_id="baseline",
                target_tokens=int(baseline.get("target_tokens") or 450),
                overlap_tokens=int(baseline.get("overlap_tokens") or 80),
            )
            cfg_b = ChunkConfig(
                strategy_id="experiment",
                target_tokens=int(experiment.get("target_tokens") or 240),
                overlap_tokens=int(experiment.get("overlap_tokens") or 50),
            )
            ab = chunker.compare_ab(sample_text, cfg_a, cfg_b)
            chunk_ab = {
                "baseline_chunk_count": ab.stats_a.chunk_count,
                "baseline_avg_tokens": ab.stats_a.avg_tokens,
                "experiment_chunk_count": ab.stats_b.chunk_count,
                "experiment_avg_tokens": ab.stats_b.avg_tokens,
            }

        golden_delta: float | None = None
        if base_res["golden_avg_score"] is not None and exp_res["golden_avg_score"] is not None:
            golden_delta = round(exp_res["golden_avg_score"] - base_res["golden_avg_score"], 4)

        base_ids = [h["doc_id"] for h in base_res["hits"]]
        exp_ids = [h["doc_id"] for h in exp_res["hits"]]
        reasons: list[str] = []
        if exp_res["config"]["reranker_mode"] != base_res["config"]["reranker_mode"]:
            reasons.append(
                f"精排器由 `{base_res['config']['reranker_mode']}` 切换为 `{exp_res['config']['reranker_mode']}`"
            )
        if exp_res["config"]["use_entity_graph"] != base_res["config"]["use_entity_graph"]:
            reasons.append(
                "开启同轨实体关联加权" if exp_res["config"]["use_entity_graph"] else "关闭实体关联加权"
            )
        if exp_res["config"]["bm25_weight"] != base_res["config"]["bm25_weight"]:
            reasons.append(
                f"BM25 关键词权重由 {base_res['config']['bm25_weight']} 调为 {exp_res['config']['bm25_weight']}"
            )
        if base_ids != exp_ids:
            reasons.append("召回排名序列已发生变化")
        else:
            reasons.append("Top-K 文档顺序一致，仅微调内部精排分数")
        if golden_delta is not None:
            sign = "+" if golden_delta >= 0 else ""
            reasons.append(f"黄金测试集均分变化 {sign}{golden_delta:.4f}")

        return {
            "query": query,
            "search_scope": search_scope,
            "baseline": base_res,
            "experiment": exp_res,
            "golden_delta": golden_delta,
            "chunk_ab": chunk_ab,
            "rank_changed": base_ids != exp_ids,
            "attribution_summary_zh": "；".join(reasons) + "。",
        }

    # ------------------------------------------------------------------
    # 模块 ③：真实病例诊断微任务（Zero Mock）
    # ------------------------------------------------------------------

    def list_real_cases(self, limit: int = 12) -> dict[str, Any]:
        """从真实黄金题低分项、/纠偏现场与防爬附件中生成可动手修复的实战病例卡。"""
        cases: list[dict[str, Any]] = []
        with self.core_db.session() as session:
            gq_rows = session.execute(
                text(
                    "SELECT id, title, query_text, search_scope, last_run_score, last_run_detail_json "
                    "FROM golden_queries ORDER BY COALESCE(last_run_score, 0.0) ASC, updated_at DESC LIMIT :lim"
                ),
                {"lim": limit},
            ).mappings().all()
            for r in gq_rows:
                sc = r["last_run_score"]
                cases.append(
                    {
                        "case_id": f"gq:{r['id']}",
                        "source_type": "GOLDEN_QUERY",
                        "title": f"检索病例：{r['title']}",
                        "symptom": (
                            f"最近回测得分仅 {sc:.2f}，存在漏召回或排序偏低"
                            if sc is not None
                            else "该黄金题尚未建立基线调优，请验证最优检索配比"
                        ),
                        "query_text": r["query_text"],
                        "search_scope": r["search_scope"],
                        "baseline_score": sc,
                        "action_hint": "尝试调节 vec_weight / bm25_weight 或开启 rrf + 实体关联复测提分",
                    }
                )

            prop_rows = session.execute(
                text(
                    "SELECT id, proposed_title, original_query, original_answer, status "
                    "FROM memory_proposals WHERE proposal_source = 'CHAT_CORRECTION' "
                    "ORDER BY created_at DESC LIMIT 5"
                )
            ).mappings().all()
            for p in prop_rows:
                cases.append(
                    {
                        "case_id": f"prop:{p['id']}",
                        "source_type": "CHAT_CORRECTION",
                        "title": f"纠偏现场：{p['proposed_title']}",
                        "symptom": f"原回答引发人工纠偏（当前状态：{p['status']}）",
                        "query_text": p["original_query"] or p["proposed_title"],
                        "search_scope": "ALL",
                        "baseline_score": None,
                        "action_hint": "检查召回上下文并验证增加关键词/RRF 精排后是否命中更准确规则",
                    }
                )

        return {"cases": cases[:limit], "count": len(cases[:limit]), "zero_mock": True}

    async def diagnose_case(
        self,
        case_id: str,
        *,
        vec_weight: float = 0.5,
        bm25_weight: float = 0.5,
        reranker_mode: Literal["noop", "rrf", "remote"] = "rrf",
        use_entity_graph: bool = True,
        top_k: int = 5,
    ) -> dict[str, Any]:
        """对真实病例执行调参复测，输出修复前后对比与白话原理复盘。"""
        if not case_id.startswith("gq:"):
            raise ValueError("目前仅支持黄金检索病例 (gq:<id>) 自动复测评分")
        gq_id = case_id[3:]
        with self.core_db.session() as session:
            row = session.execute(
                text("SELECT * FROM golden_queries WHERE id = :id"), {"id": gq_id}
            ).mappings().first()
        if row is None:
            raise ValueError(f"未找到对应病例黄金题: {gq_id}")

        gq = GoldenEvalService._row_to_dict(row)
        retriever = self.pipeline_registry.get_debug_retriever()
        baseline_ret = await retriever.retrieve(
            gq["query_text"],
            top_k=top_k,
            vec_weight=0.65,
            bm25_weight=0.35,
            search_scope=gq["search_scope"],
            reranker_mode="noop",
            use_entity_graph=False,
        )
        fixed_ret = await retriever.retrieve(
            gq["query_text"],
            top_k=top_k,
            vec_weight=vec_weight,
            bm25_weight=bm25_weight,
            search_scope=gq["search_scope"],
            reranker_mode=reranker_mode,
            use_entity_graph=use_entity_graph,
        )
        base_m = GoldenEvalService._score_hits(
            gq["expected_doc_ids"], gq["expected_keywords"], baseline_ret.hits
        )
        fixed_m = GoldenEvalService._score_hits(
            gq["expected_doc_ids"], gq["expected_keywords"], fixed_ret.hits
        )
        delta = round(fixed_m["score"] - base_m["score"], 4)
        return {
            "case_id": case_id,
            "title": gq["title"],
            "query_text": gq["query_text"],
            "before": base_m,
            "after": fixed_m,
            "score_delta": delta,
            "improved": delta > 0,
            "principle_recap_zh": (
                f"基准配置得分 {base_m['score']:.2f}，调优后得分 {fixed_m['score']:.2f}（变化 {delta:+.4f}）。"
                "当问题含精确专有名词或项目名时，提高 BM25 权重并启用 RRF 精排与实体关联通常能显著提升 MRR。"
            ),
        }

    # ------------------------------------------------------------------
    # 模块 ④：Agent 决策回放仪 & 深度学习直觉透视（进阶 30%）
    # ------------------------------------------------------------------

    async def get_agent_decision_replay(
        self,
        *,
        query: str | None = None,
        mode: Literal["GROUP", "PRIVATE"] = "GROUP",
        group_id: str = "",
        top_k: int = 5,
    ) -> dict[str, Any]:
        """逐步回放真实 Agent 分层记忆注入、隐私过滤与近期会话/FinOps 决策流水。"""
        sandbox_trace: dict[str, Any] | None = None
        if query and query.strip():
            bundle = await self.layered_injector.preview_sandbox(
                mode=mode, query=query.strip(), group_id=group_id, top_k=top_k
            )
            wb = bundle.to_whitebox_dict()
            sandbox_trace = {
                "steps": [
                    {"step": 1, "name": "意图与渠道鉴权", "detail": f"模式={mode}，群号={group_id or '私聊/全局'}"},
                    {"step": 2, "name": "L0/L1 核心记忆加载", "detail": wb["token_breakdown"]},
                    {"step": 3, "name": "L2 分轨检索与隐私安检", "detail": f"命中 {len(wb['l2_hits'])} 条（已严格按轨道过滤）"},
                    {"step": 4, "name": "最终 Prompt 骨架装配", "detail": f"消息段数={len(wb['messages'])}"},
                ],
                "whitebox_bundle": wb,
            }

        with self.core_db.session() as session:
            sessions = session.execute(
                text(
                    "SELECT session_type, session_key, visibility_scope, last_active_at, "
                    "length(messages_json) AS payload_bytes "
                    "FROM short_term_sessions ORDER BY last_active_at DESC LIMIT 12"
                )
            ).mappings().all()
            recent_logs = session.execute(
                text(
                    "SELECT module_name, model_name, prompt_tokens, completion_tokens, "
                    "total_tokens, cost_cny, status, latency_ms, created_at "
                    "FROM finops_usage_logs ORDER BY created_at DESC LIMIT 15"
                )
            ).mappings().all()

        return {
            "replay_timestamp": now_cst_iso(),
            "sandbox_trace": sandbox_trace,
            "recent_sessions": [dict(s) for s in sessions],
            "recent_finops_calls": [dict(l) for l in recent_logs],
        }

    async def analyze_dl_intuition(
        self,
        *,
        query: str,
        search_scope: SearchScope = "ALL",
        top_k: int = 6,
    ) -> dict[str, Any]:
        """锚定真实已入库切片，展示 Embedding 余弦相似度矩阵、Token 分词与注意力上下文占位。"""
        cleaned_q = query.strip()
        if not cleaned_q:
            raise ValueError("请输入用于深度学习直觉透视的真实文本问题")

        q_tokens = extract_query_terms(cleaned_q)
        q_token_count = self.estimator.count_text(cleaned_q)

        scope_filter = (
            ("PUBLIC_GROUP",)
            if search_scope == "PUBLIC_ONLY"
            else (("PRIVATE_OWNER",) if search_scope == "PRIVATE_ONLY" else ("PUBLIC_GROUP", "PRIVATE_OWNER"))
        )
        sc_ph = ",".join(f":sc_{i}" for i in range(len(scope_filter)))
        sc_params = {f"sc_{i}": sc for i, sc in enumerate(scope_filter)}

        with self.core_db.session() as session:
            chunks = session.execute(
                text(
                    f"""
                    SELECT c.id, c.doc_id, c.visibility_scope, c.content, c.token_count,
                           d.title, d.topic_name
                    FROM kb_chunks c
                    INNER JOIN kb_documents d ON d.id = c.doc_id
                    WHERE c.is_active = 1
                      AND d.status = 'PUBLISHED'
                      AND c.visibility_scope IN ({sc_ph})
                    ORDER BY c.id DESC
                    LIMIT :lim
                    """
                ),
                {**sc_params, "lim": max(2, min(12, int(top_k)))},
            ).mappings().all()
            reg_rows = session.execute(
                text("SELECT visibility_scope, table_name FROM vector_index_registry WHERE status = 'ACTIVE'")
            ).mappings().all()
        tbl_by_scope = {str(r["visibility_scope"]): str(r["table_name"]) for r in reg_rows}

        chunk_list = [dict(c) for c in chunks]
        vectors_by_cid: dict[int, list[float]] = {}
        for sc in scope_filter:
            tbl = tbl_by_scope.get(sc, "")
            cids = [int(c["id"]) for c in chunk_list if c["visibility_scope"] == sc]
            if not tbl or not cids:
                continue
            store = self.public_vec if sc == "PUBLIC_GROUP" else self.private_vec
            if store.table_exists(tbl):
                raw_blobs = store.fetch_vectors_by_chunk_ids(tbl, cids)
                for cid, blob in raw_blobs.items():
                    vectors_by_cid[cid] = _unpack_f32_blob(blob)

        q_vec: list[float] = []
        vec_mode = "TERM_OVERLAP_FALLBACK"
        embedder = self.pipeline_registry.get_embedder()
        if vectors_by_cid:
            try:
                q_vec, _m, _dim, _bill = await embedder.embed_query(cleaned_q, module_name="QA_CREATION")
                vec_mode = "COSINE_EMBEDDING"
            except (BudgetTrippedError, ProviderUnavailableError, RuntimeError):
                q_vec = []

        points: list[dict[str, Any]] = []
        q_set = {t.lower() for t in q_tokens}
        for c in chunk_list:
            cid = int(c["id"])
            c_vec = vectors_by_cid.get(cid)
            if q_vec and c_vec and len(q_vec) == len(c_vec):
                sim = _cosine_sim(q_vec, c_vec)
            else:
                c_terms = {t.lower() for t in extract_query_terms(str(c["content"]))}
                union = q_set | c_terms
                sim = round(len(q_set & c_terms) / len(union), 4) if union else 0.0
            points.append(
                {
                    "chunk_id": cid,
                    "doc_id": c["doc_id"],
                    "title": c["title"],
                    "topic_name": c["topic_name"],
                    "visibility_scope": c["visibility_scope"],
                    "token_count": int(c["token_count"]),
                    "similarity_to_query": sim,
                    "preview": str(c["content"])[:140],
                }
            )
        points.sort(key=lambda p: p["similarity_to_query"], reverse=True)

        total_chunk_tokens = sum(p["token_count"] for p in points)
        return {
            "query": cleaned_q,
            "query_terms": q_tokens,
            "query_token_count": q_token_count,
            "similarity_mode": vec_mode,
            "chunk_points": points,
            "context_window_budget": {
                "l0_cap_tokens": 800,
                "sample_chunks_tokens": total_chunk_tokens,
                "lost_in_middle_warning": total_chunk_tokens > 3200,
                "explanation_zh": (
                    "当输入上下文过长时，模型注意力往往呈现 U 型分布（首尾强、中间弱），"
                    "因此大肥鱼通过 RRF 精排与 L0<=800T 守卫把高相关证据放在提示词高权重位置。"
                ),
            },
        }
