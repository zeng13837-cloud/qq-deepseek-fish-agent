"""第 5 段扩展精排器：0-Token RRF + 元数据加权重排器与 FinOps 管控远程重排器。

遵守 V2.0 代码铁律：
- 保持默认关闭（NoOpReranker），兼容 V1 全部既有回归；
- RrfMetadataReranker 严格 0-Token，严禁任何 LLM/HTTP 调用；
- RemoteApiReranker 受 FinOpsGateway 预算与主备 Failover 管控，异常或熔断时无缝回退 RRF。
"""

from __future__ import annotations

import json
import re
from dataclasses import replace

from app.gateway.finops_breaker import (
    BudgetTrippedError,
    FinOpsGateway,
    ProviderUnavailableError,
)
from app.pipeline.contracts import RerankerProtocol, RetrievalHit
from app.pipeline.text_utils import extract_query_terms

_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


class RrfMetadataReranker(RerankerProtocol):
    """纯 CPU 0-Token 精排器：基于向量/BM25 双路 RRF 倒数排名融合与时期/专题/实体元数据加权。"""

    def __init__(self, *, rrf_k: int = 40) -> None:
        self.rrf_k = max(1, int(rrf_k))

    def score_hits(
        self,
        query: str,
        hits: list[RetrievalHit],
        *,
        entity_boost_doc_ids: set[str] | None = None,
    ) -> list[RetrievalHit]:
        if not hits:
            return []

        vec_ranked = sorted(
            [h for h in hits if h.vec_score > 0.0],
            key=lambda h: (h.vec_score, h.fused_score),
            reverse=True,
        )
        bm25_ranked = sorted(
            [h for h in hits if h.bm25_score > 0.0],
            key=lambda h: (h.bm25_score, h.fused_score),
            reverse=True,
        )
        vec_rank_map = {h.chunk_id: idx for idx, h in enumerate(vec_ranked, start=1)}
        bm25_rank_map = {h.chunk_id: idx for idx, h in enumerate(bm25_ranked, start=1)}

        query_terms = extract_query_terms(query)
        term_denom = max(1, len(query_terms))
        boost_docs = entity_boost_doc_ids or set()
        k = self.rrf_k
        max_rrf = 2.0 / (k + 1)

        scored: list[RetrievalHit] = []
        for hit in hits:
            rv = vec_rank_map.get(hit.chunk_id)
            rb = bm25_rank_map.get(hit.chunk_id)
            raw_rrf = (1.0 / (k + rv) if rv else 0.0) + (1.0 / (k + rb) if rb else 0.0)
            rrf_norm = min(1.0, raw_rrf / max_rrf) if max_rrf > 0 else 0.0

            meta_boost = 0.0
            if hit.phase_relation == "CURRENT":
                meta_boost += 0.04
            elif hit.phase_relation == "INHERITED":
                meta_boost += 0.015
            if hit.doc_kind == "TOPIC_DIGEST":
                meta_boost += 0.03
            if hit.matched_terms:
                meta_boost += min(0.06, 0.06 * (len(hit.matched_terms) / term_denom))
            if hit.doc_id in boost_docs:
                meta_boost += 0.05

            final_score = round(
                min(1.0, max(0.0, 0.55 * hit.fused_score + 0.45 * rrf_norm + meta_boost)),
                6,
            )
            scored.append(replace(hit, rerank_score=final_score))

        scored.sort(
            key=lambda h: (
                h.rerank_score if h.rerank_score is not None else h.fused_score,
                h.fused_score,
            ),
            reverse=True,
        )
        return scored

    async def rerank(
        self,
        query: str,
        hits: list[RetrievalHit],
        top_k: int,
        *,
        entity_boost_doc_ids: set[str] | None = None,
    ) -> list[RetrievalHit]:
        ordered = self.score_hits(query, hits, entity_boost_doc_ids=entity_boost_doc_ids)
        return ordered[: max(1, top_k)]


def _parse_remote_scores(raw_text: str) -> dict[int, float]:
    cleaned = raw_text.strip()
    m = _FENCE_RE.search(cleaned)
    if m:
        cleaned = m.group(1).strip()
    try:
        parsed = json.loads(cleaned)
    except ValueError:
        return {}
    rows = parsed if isinstance(parsed, list) else (parsed.get("scores") or [] if isinstance(parsed, dict) else [])
    out: dict[int, float] = {}
    for item in rows:
        if not isinstance(item, dict):
            continue
        try:
            cid = int(item["chunk_id"])
            sc = max(0.0, min(1.0, float(item["score"])))
            out[cid] = round(sc, 6)
        except (KeyError, TypeError, ValueError):
            continue
    return out


class RemoteApiReranker(RerankerProtocol):
    """受 FinOps 管控的远程精排器（优先调用兼容模型评分，熔断或故障时优雅回退 RRF）。"""

    def __init__(
        self,
        *,
        finops: FinOpsGateway | None = None,
        fallback_rrf: RrfMetadataReranker | None = None,
    ) -> None:
        self.finops = finops
        self.fallback_rrf = fallback_rrf or RrfMetadataReranker()

    async def rerank(
        self,
        query: str,
        hits: list[RetrievalHit],
        top_k: int,
        *,
        entity_boost_doc_ids: set[str] | None = None,
        group_id: str = "",
    ) -> list[RetrievalHit]:
        base_scored = self.fallback_rrf.score_hits(
            query, hits, entity_boost_doc_ids=entity_boost_doc_ids
        )
        if not base_scored or self.finops is None:
            return base_scored[: max(1, top_k)]

        cand_slice = base_scored[: min(len(base_scored), max(8, top_k * 2))]
        compact = [
            {
                "chunk_id": h.chunk_id,
                "title": h.title[:60],
                "content": h.content[:260],
            }
            for h in cand_slice
        ]
        messages = [
            {
                "role": "system",
                "content": (
                    "你是检索结果相关性精排裁判。请根据用户问题对候选切片打分（0.0~1.0），"
                    '严格输出 JSON 数组：[{"chunk_id": 123, "score": 0.92}]。'
                ),
            },
            {
                "role": "user",
                "content": f"问题：{query}\n候选：{json.dumps(compact, ensure_ascii=False)}",
            },
        ]

        try:
            resp = await self.finops.call_chat(
                tier="ECONOMY_FREE",
                module_name="QA_CREATION",
                messages=messages,
                group_id=group_id,
                temperature=0.0,
            )
            choices = resp.get("data", {}).get("choices") or []
            reply = ""
            if choices and isinstance(choices[0], dict):
                reply = str((choices[0].get("message") or {}).get("content", ""))
            remote_map = _parse_remote_scores(reply)
            if not remote_map:
                return base_scored[: max(1, top_k)]

            blended: list[RetrievalHit] = []
            for h in base_scored:
                base_sc = h.rerank_score if h.rerank_score is not None else h.fused_score
                if h.chunk_id in remote_map:
                    final_sc = round(0.65 * remote_map[h.chunk_id] + 0.35 * base_sc, 6)
                else:
                    final_sc = round(0.8 * base_sc, 6)
                blended.append(replace(h, rerank_score=final_sc))
            blended.sort(
                key=lambda h: (
                    h.rerank_score if h.rerank_score is not None else h.fused_score,
                    h.fused_score,
                ),
                reverse=True,
            )
            return blended[: max(1, top_k)]
        except (BudgetTrippedError, ProviderUnavailableError, RuntimeError, ValueError):
            return base_scored[: max(1, top_k)]
