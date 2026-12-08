"""0-Token 黄金测试题集（golden_queries）管理与一键回归对比服务。"""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

from sqlalchemy import text

from app.config import Settings
from app.db.core import CoreDatabaseManager
from app.db.init_db import DEFAULT_AGENT_ID, DEFAULT_PROFILE_ID
from app.gateway.budget_repo import ensure_today_budget
from app.pipeline.contracts import SearchScope
from app.pipeline.registry import PipelineRegistry
from app.pipeline.text_utils import now_cst_iso


class EvalAlreadyRunningError(RuntimeError):
    """黄金测试集回测正在进行中，拒绝并发连点重入。"""


class EvalBudgetBlockedError(RuntimeError):
    """FinOps 日预算已触发熔断，回测前置拦截。"""


def _validate_eval_payload(
    *,
    title: str,
    query_text: str,
    expected_doc_ids: list[str],
    expected_keywords: list[str],
) -> tuple[str, str, list[str], list[str]]:
    clean_title = title.strip()
    clean_query = query_text.strip()
    docs = list(dict.fromkeys(d.strip() for d in expected_doc_ids if d and d.strip()))
    kws = list(dict.fromkeys(k.strip() for k in expected_keywords if k and k.strip()))
    if not clean_title or not clean_query:
        raise ValueError("黄金题标题与查询问题不能为空")
    if not docs and not kws:
        raise ValueError("期望命中文档 ID 与期望关键词至少须填写一项")
    return clean_title, clean_query, docs, kws


class GoldenEvalService:
    """黄金测试集 CRUD 与白盒 RAG 回归评分/Delta 对比引擎。"""

    def __init__(
        self,
        core_db: CoreDatabaseManager,
        settings: Settings,
        pipeline_registry: PipelineRegistry,
        clock: Any = None,
    ) -> None:
        self.core_db = core_db
        self.settings = settings
        self.pipeline_registry = pipeline_registry
        self._clock = clock
        self._run_lock = asyncio.Lock()

    @staticmethod
    def _row_to_dict(row: Any) -> dict[str, Any]:
        item = dict(row)
        item["expected_doc_ids"] = json.loads(item.pop("expected_doc_ids_json") or "[]")
        item["expected_keywords"] = json.loads(item.pop("expected_keywords_json") or "[]")
        raw_detail = item.pop("last_run_detail_json", None)
        item["last_run_detail"] = json.loads(raw_detail) if raw_detail else None
        return item

    def list_queries(
        self,
        *,
        search_scope: SearchScope | None = None,
        limit: int = 50,
        offset: int = 0,
        agent_id: str = DEFAULT_AGENT_ID,
    ) -> dict[str, Any]:
        conditions = ["agent_id = :aid"]
        params: dict[str, Any] = {"aid": agent_id, "limit": limit, "offset": offset}
        if search_scope:
            conditions.append("search_scope = :scope")
            params["scope"] = search_scope
        where_sql = " AND ".join(conditions)
        with self.core_db.session() as session:
            total = int(
                session.execute(
                    text(f"SELECT COUNT(*) FROM golden_queries WHERE {where_sql}"), params
                ).scalar_one()
            )
            rows = session.execute(
                text(
                    f"SELECT * FROM golden_queries WHERE {where_sql} "
                    "ORDER BY updated_at DESC, created_at DESC LIMIT :limit OFFSET :offset"
                ),
                params,
            ).mappings().all()
        items = [self._row_to_dict(r) for r in rows]
        return {"items": items, "count": len(items), "total": total}

    def create_query(
        self,
        *,
        title: str,
        query_text: str,
        search_scope: SearchScope = "ALL",
        expected_doc_ids: list[str] | None = None,
        expected_keywords: list[str] | None = None,
        agent_id: str = DEFAULT_AGENT_ID,
    ) -> dict[str, Any]:
        clean_title, clean_query, docs, kws = _validate_eval_payload(
            title=title,
            query_text=query_text,
            expected_doc_ids=expected_doc_ids or [],
            expected_keywords=expected_keywords or [],
        )
        qid = f"gq_{uuid.uuid4().hex[:14]}"
        now_iso = now_cst_iso()
        with self.core_db.session() as session:
            prof = session.execute(
                text("SELECT qq_group_id FROM group_profiles WHERE id = :pid"),
                {"pid": DEFAULT_PROFILE_ID},
            ).mappings().first()
            group_id = str(prof["qq_group_id"] or "") if prof else ""
            session.execute(
                text(
                    """
                    INSERT INTO golden_queries (
                        id, agent_id, group_id, title, query_text, search_scope,
                        expected_doc_ids_json, expected_keywords_json,
                        created_at, updated_at
                    ) VALUES (
                        :id, :aid, :gid, :title, :qtext, :scope,
                        :docs, :kws, :now_iso, :now_iso
                    )
                    """
                ),
                {
                    "id": qid,
                    "aid": agent_id,
                    "gid": group_id,
                    "title": clean_title,
                    "qtext": clean_query,
                    "scope": search_scope,
                    "docs": json.dumps(docs, ensure_ascii=False),
                    "kws": json.dumps(kws, ensure_ascii=False),
                    "now_iso": now_iso,
                },
            )
            row = session.execute(
                text("SELECT * FROM golden_queries WHERE id = :id"), {"id": qid}
            ).mappings().one()
        return self._row_to_dict(row)

    def update_query(
        self,
        query_id: str,
        *,
        title: str | None = None,
        query_text: str | None = None,
        search_scope: SearchScope | None = None,
        expected_doc_ids: list[str] | None = None,
        expected_keywords: list[str] | None = None,
    ) -> dict[str, Any]:
        with self.core_db.session() as session:
            existing = session.execute(
                text("SELECT * FROM golden_queries WHERE id = :id"), {"id": query_id}
            ).mappings().first()
            if existing is None:
                raise ValueError(f"未找到黄金测试题: {query_id}")

            cur_docs = json.loads(existing["expected_doc_ids_json"] or "[]")
            cur_kws = json.loads(existing["expected_keywords_json"] or "[]")
            clean_title, clean_query, docs, kws = _validate_eval_payload(
                title=title if title is not None else str(existing["title"]),
                query_text=query_text if query_text is not None else str(existing["query_text"]),
                expected_doc_ids=expected_doc_ids if expected_doc_ids is not None else cur_docs,
                expected_keywords=expected_keywords if expected_keywords is not None else cur_kws,
            )
            scope = search_scope or str(existing["search_scope"])
            now_iso = now_cst_iso()
            session.execute(
                text(
                    """
                    UPDATE golden_queries
                    SET title = :title,
                        query_text = :qtext,
                        search_scope = :scope,
                        expected_doc_ids_json = :docs,
                        expected_keywords_json = :kws,
                        updated_at = :now_iso
                    WHERE id = :id
                    """
                ),
                {
                    "id": query_id,
                    "title": clean_title,
                    "qtext": clean_query,
                    "scope": scope,
                    "docs": json.dumps(docs, ensure_ascii=False),
                    "kws": json.dumps(kws, ensure_ascii=False),
                    "now_iso": now_iso,
                },
            )
            row = session.execute(
                text("SELECT * FROM golden_queries WHERE id = :id"), {"id": query_id}
            ).mappings().one()
        return self._row_to_dict(row)

    def delete_query(self, query_id: str) -> dict[str, Any]:
        with self.core_db.session() as session:
            res = session.execute(
                text("DELETE FROM golden_queries WHERE id = :id"), {"id": query_id}
            )
            if not res.rowcount:
                raise ValueError(f"未找到黄金测试题: {query_id}")
        return {"deleted": True, "query_id": query_id}

    @staticmethod
    def _score_hits(
        expected_docs: list[str],
        expected_keywords: list[str],
        hits: list[Any],
    ) -> dict[str, Any]:
        hit_doc_ids = list(dict.fromkeys(str(h.doc_id) for h in hits))
        corpus_text = "\n".join(f"{h.title}\n{h.content}" for h in hits).lower()

        doc_recall: float | None = None
        missing_docs: list[str] = []
        if expected_docs:
            hit_set = set(hit_doc_ids)
            matched_docs = [d for d in expected_docs if d in hit_set]
            missing_docs = [d for d in expected_docs if d not in hit_set]
            doc_recall = round(len(matched_docs) / len(expected_docs), 4)

        kw_hit_rate: float | None = None
        missing_kws: list[str] = []
        if expected_keywords:
            matched_kws = [k for k in expected_keywords if k.lower() in corpus_text]
            missing_kws = [k for k in expected_keywords if k.lower() not in corpus_text]
            kw_hit_rate = round(len(matched_kws) / len(expected_keywords), 4)

        if doc_recall is not None and kw_hit_rate is not None:
            score = round(0.6 * doc_recall + 0.4 * kw_hit_rate, 4)
        elif doc_recall is not None:
            score = doc_recall
        elif kw_hit_rate is not None:
            score = kw_hit_rate
        else:
            score = 0.0

        mrr = 0.0
        if expected_docs:
            exp_set = set(expected_docs)
            for idx, doc_id in enumerate(hit_doc_ids, start=1):
                if doc_id in exp_set:
                    mrr = round(1.0 / idx, 4)
                    break

        return {
            "score": score,
            "doc_recall": doc_recall,
            "keyword_hit_rate": kw_hit_rate,
            "mrr": mrr,
            "hit_doc_ids": hit_doc_ids,
            "missing_doc_ids": missing_docs,
            "missing_keywords": missing_kws,
            "hit_count": len(hits),
        }

    async def run_queries(
        self,
        *,
        query_ids: list[str] | None = None,
        top_k: int = 5,
        vec_weight: float = 0.65,
        bm25_weight: float = 0.35,
        min_score: float = 0.0,
    ) -> dict[str, Any]:
        """防重入一键回测黄金测试集，记录分数并与上轮计算 Delta。"""
        if self._run_lock.locked():
            raise EvalAlreadyRunningError("黄金测试集回测正在运行中，请等待本轮完成后再试")

        async with self._run_lock:
            budget = ensure_today_budget(self.core_db, self.settings, clock=self._clock)
            if budget["is_tripped"]:
                raise EvalBudgetBlockedError(
                    f"FinOps 预算已熔断（{budget.get('tripped_reason') or '已触顶'}），暂停黄金题回测"
                )

            with self.core_db.session() as session:
                if query_ids:
                    clean_ids = [qid.strip() for qid in query_ids if qid and qid.strip()]
                    if not clean_ids:
                        rows = []
                    else:
                        ph = ",".join(f":qid_{i}" for i in range(len(clean_ids)))
                        params = {f"qid_{i}": qid for i, qid in enumerate(clean_ids)}
                        rows = session.execute(
                            text(f"SELECT * FROM golden_queries WHERE id IN ({ph})"), params
                        ).mappings().all()
                else:
                    rows = session.execute(
                        text("SELECT * FROM golden_queries ORDER BY created_at ASC")
                    ).mappings().all()

            queries = [self._row_to_dict(r) for r in rows]
            if not queries:
                return {
                    "ran_count": 0,
                    "avg_score": 0.0,
                    "avg_delta": None,
                    "aborted_by_budget": False,
                    "results": [],
                }

            retriever = self.pipeline_registry.get_debug_retriever()
            results: list[dict[str, Any]] = []
            aborted_by_budget = False
            abort_message = ""

            for item in queries:
                try:
                    retrieval = await retriever.retrieve(
                        item["query_text"],
                        top_k=top_k,
                        vec_weight=vec_weight,
                        bm25_weight=bm25_weight,
                        min_score=min_score,
                        search_scope=item["search_scope"],
                    )
                except Exception as exc:
                    if type(exc).__name__ == "BudgetTrippedError":
                        if not results:
                            raise EvalBudgetBlockedError(str(exc)) from exc
                        aborted_by_budget = True
                        abort_message = str(exc)
                        break
                    raise

                metrics = self._score_hits(
                    item["expected_doc_ids"], item["expected_keywords"], retrieval.hits
                )
                prev_score = (
                    float(item["last_run_score"]) if item["last_run_score"] is not None else None
                )
                delta = (
                    round(metrics["score"] - prev_score, 4) if prev_score is not None else None
                )
                run_at = now_cst_iso()
                detail_payload = {
                    **metrics,
                    "prev_score": prev_score,
                    "delta": delta,
                    "params": {
                        "top_k": top_k,
                        "vec_weight": vec_weight,
                        "bm25_weight": bm25_weight,
                        "min_score": min_score,
                    },
                    "degraded_mode": bool(retrieval.debug_meta.get("degraded_mode")),
                }
                with self.core_db.session() as session:
                    session.execute(
                        text(
                            """
                            UPDATE golden_queries
                            SET last_run_score = :score,
                                last_run_detail_json = :detail,
                                last_run_at = :run_at,
                                updated_at = :run_at
                            WHERE id = :id
                            """
                        ),
                        {
                            "id": item["id"],
                            "score": metrics["score"],
                            "detail": json.dumps(detail_payload, ensure_ascii=False),
                            "run_at": run_at,
                        },
                    )
                results.append(
                    {
                        "id": item["id"],
                        "title": item["title"],
                        "search_scope": item["search_scope"],
                        "score": metrics["score"],
                        "prev_score": prev_score,
                        "delta": delta,
                        "last_run_at": run_at,
                        "detail": detail_payload,
                    }
                )

            avg_score = round(sum(r["score"] for r in results) / len(results), 4)
            deltas = [r["delta"] for r in results if r["delta"] is not None]
            avg_delta = round(sum(deltas) / len(deltas), 4) if deltas else None
            return {
                "ran_count": len(results),
                "total_requested": len(queries),
                "avg_score": avg_score,
                "avg_delta": avg_delta,
                "aborted_by_budget": aborted_by_budget,
                "abort_message": abort_message,
                "results": results,
            }
