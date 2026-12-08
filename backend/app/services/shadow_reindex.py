"""Phase 6 维度兼容全库影子重索引引擎（0-Token 预估 + 不断服影子建表 + 原子切换与回滚）。"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import sqlite3
import uuid
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.db.core import CoreDatabaseManager
from app.db.vectors import VisibilityScope
from app.gateway.budget_repo import ensure_today_budget
from app.gateway.finops_breaker import (
    BudgetTrippedError,
    FinOpsGateway,
    ProviderUnavailableError,
    resolve_provider_api_key,
)
from app.pipeline.contracts import ApprovalRequiredError, ReindexAlreadyRunningError
from app.pipeline.embedder import VectorRegistryManager
from app.pipeline.text_utils import now_cst_iso

logger = logging.getLogger(__name__)


class ShadowReindexService:
    """实现零停机、维度兼容的影子重索引预估、分批构建、并发补齐与原子指针切换。"""

    def __init__(
        self,
        *,
        core_db: CoreDatabaseManager,
        registry_manager: VectorRegistryManager,
        finops_gateway: FinOpsGateway,
    ) -> None:
        self.core_db = core_db
        self.registry = registry_manager
        self.finops = finops_gateway
        self._bg_tasks: dict[str, asyncio.Task[Any]] = {}
        self._start_locks: dict[VisibilityScope, asyncio.Lock] = {
            "PUBLIC_GROUP": asyncio.Lock(),
            "PRIVATE_OWNER": asyncio.Lock(),
        }

    def _resolve_embedding_provider(self, provider_id: str | None = None) -> dict[str, Any] | None:
        with self.core_db.session() as session:
            if provider_id:
                row = session.execute(
                    text(
                        "SELECT * FROM model_providers "
                        "WHERE id = :pid AND tier = 'EMBEDDING' AND is_enabled = 1 LIMIT 1"
                    ),
                    {"pid": provider_id},
                ).mappings().first()
                return dict(row) if row else None
            rows = session.execute(
                text(
                    "SELECT * FROM model_providers "
                    "WHERE tier = 'EMBEDDING' AND is_enabled = 1 "
                    "ORDER BY priority ASC"
                )
            ).mappings().all()
        for r in rows:
            d = dict(r)
            if resolve_provider_api_key(str(d["api_key_env_var"]), self.finops.settings):
                return d
        return dict(rows[0]) if rows else None

    def get_overview(self) -> dict[str, Any]:
        """读取双轨向量索引注册表与最近 SHADOW_REINDEX 异步任务。"""
        registries = self.registry.list_registries()
        active_by_scope: dict[str, Any] = {}
        for r in registries:
            if r["status"] == "ACTIVE":
                active_by_scope[str(r["visibility_scope"])] = r
        with self.core_db.session() as session:
            job_rows = session.execute(
                text(
                    "SELECT * FROM async_jobs WHERE job_type = 'SHADOW_REINDEX' "
                    "ORDER BY created_at DESC LIMIT 20"
                )
            ).mappings().all()
            emb_providers = session.execute(
                text(
                    "SELECT id, provider_code, display_name, model_name, input_price_per_1m_cny, is_enabled "
                    "FROM model_providers WHERE tier = 'EMBEDDING' ORDER BY priority ASC"
                )
            ).mappings().all()
        return {
            "active_by_scope": active_by_scope,
            "registries": registries,
            "jobs": [self._serialize_job(j) for j in job_rows],
            "embedding_providers": [dict(p) for p in emb_providers],
        }

    @staticmethod
    def _serialize_job(row: Any) -> dict[str, Any]:
        item = dict(row)
        try:
            item["payload"] = json.loads(item.pop("payload_json") or "{}")
        except ValueError:
            item["payload"] = {}
        return item

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self.core_db.session() as session:
            row = session.execute(
                text("SELECT * FROM async_jobs WHERE id = :id AND job_type = 'SHADOW_REINDEX'"),
                {"id": job_id},
            ).mappings().first()
        return self._serialize_job(row) if row else None

    def estimate(
        self,
        *,
        scope: VisibilityScope,
        provider_id: str | None = None,
        target_model_id: str | None = None,
    ) -> dict[str, Any]:
        """严格 0-Token 本地估算待重索引切片数、批次与预计费用。"""
        with self.core_db.session() as session:
            stats = session.execute(
                text(
                    "SELECT COUNT(*) AS chunk_count, COALESCE(SUM(token_count), 0) AS total_tokens "
                    "FROM kb_chunks WHERE visibility_scope = :sc AND is_active = 1"
                ),
                {"sc": scope},
            ).mappings().one()
        chunk_count = int(stats["chunk_count"] or 0)
        total_tokens = int(stats["total_tokens"] or 0)

        provider = self._resolve_embedding_provider(provider_id)
        provider_ready = bool(
            provider
            and resolve_provider_api_key(str(provider["api_key_env_var"]), self.finops.settings)
        )
        model_id = (
            target_model_id.strip()
            if target_model_id and target_model_id.strip()
            else (str(provider["model_name"]) if provider else "BAAI/bge-m3")
        )
        price_per_1m = float(provider["input_price_per_1m_cny"]) if provider else 0.0
        est_cost = round((total_tokens * price_per_1m) / 1_000_000.0, 6)
        est_batches = math.ceil(chunk_count / 16) if chunk_count > 0 else 0

        budget = ensure_today_budget(self.core_db, self.finops.settings, self.finops._clock)
        rem_amt = float(budget.get("remaining_amount_cny", 0.0))
        rem_tok = int(budget.get("remaining_tokens", 0))
        is_tripped = bool(budget["is_tripped"])
        can_afford = (
            provider_ready
            and not is_tripped
            and (chunk_count == 0 or (est_cost <= rem_amt + 1e-9 and total_tokens <= rem_tok))
        )

        active_reg = self.registry.get_active_registry(scope)
        return {
            "visibility_scope": scope,
            "provider_id": str(provider["id"]) if provider else None,
            "provider_ready": provider_ready,
            "chunk_count": chunk_count,
            "total_tokens": total_tokens,
            "estimated_batches": est_batches,
            "target_model_id": model_id,
            "estimated_cost_cny": est_cost,
            "budget_tripped": is_tripped,
            "remaining_amount_cny": round(rem_amt, 6),
            "remaining_tokens": rem_tok,
            "can_afford": can_afford,
            "current_active": active_reg,
        }

    def _has_active_reindex(self, scope: VisibilityScope) -> str | None:
        with self.core_db.session() as session:
            b_row = session.execute(
                text(
                    "SELECT id FROM vector_index_registry "
                    "WHERE visibility_scope = :sc AND status = 'BUILDING' LIMIT 1"
                ),
                {"sc": scope},
            ).first()
            if b_row is not None:
                return f"已有正在构建的影子向量表 ({b_row[0]})"
            job_rows = session.execute(
                text(
                    "SELECT id, payload_json FROM async_jobs "
                    "WHERE job_type = 'SHADOW_REINDEX' AND status IN ('QUEUED', 'RUNNING')"
                )
            ).mappings().all()
            for jr in job_rows:
                try:
                    pl = json.loads(str(jr["payload_json"] or "{}"))
                except ValueError:
                    pl = {}
                if pl.get("visibility_scope") == scope:
                    return f"已有进行中的影子重索引任务 ({jr['id']})"
        return None

    async def start_reindex(
        self,
        *,
        scope: VisibilityScope,
        approved: bool,
        provider_id: str | None = None,
        target_model_id: str | None = None,
        wait_for_completion: bool = False,
    ) -> dict[str, Any]:
        """启动维度兼容影子重索引异步任务（必须人工 approved=True 且防同域重入）。"""
        if not approved:
            raise ApprovalRequiredError("影子重索引将消耗 Embedding 额度，必须显式传 approved=true 确认")

        async with self._start_locks[scope]:
            conflict_reason = self._has_active_reindex(scope)
            if conflict_reason:
                raise ReindexAlreadyRunningError(f"{scope} {conflict_reason}，请等待其完成")

            est = self.estimate(scope=scope, provider_id=provider_id, target_model_id=target_model_id)
            if not est["provider_ready"]:
                raise ProviderUnavailableError(
                    "所选或默认的 Embedding Provider 未启用或未配置有效 API Key，无法启动重索引"
                )
            if est["budget_tripped"] or not est["can_afford"]:
                raise BudgetTrippedError(
                    "当前预算已熔断或余额不足以覆盖影子重索引预估开销，请先补充额度"
                )
            if int(est["chunk_count"]) == 0:
                raise ValueError(f"{scope} 当前暂无活跃切片（chunk_count=0），无需启动重索引")

            cleaned_model_override = (
                target_model_id.strip() if target_model_id and target_model_id.strip() else None
            )
            effective_provider_id = est.get("provider_id")
            job_id = f"job_sr_{uuid.uuid4().hex[:14]}"
            now_iso = now_cst_iso()
            payload = {
                "visibility_scope": scope,
                "provider_id": effective_provider_id,
                "target_model_id": est["target_model_id"],
                "estimated_cost_cny": est["estimated_cost_cny"],
                "total_chunks": est["chunk_count"],
                "processed_chunks": 0,
                "building_reg_id": None,
                "promoted_table": None,
            }
            with self.core_db.session() as session:
                session.execute(
                    text(
                        """
                        INSERT INTO async_jobs (
                            id, job_type, payload_json, status, progress_pct,
                            attempts, max_attempts, created_at, updated_at
                        ) VALUES (
                            :id, 'SHADOW_REINDEX', :payload, 'QUEUED', 0,
                            1, 1, :now_iso, :now_iso
                        )
                        """
                    ),
                    {"id": job_id, "payload": json.dumps(payload, ensure_ascii=False), "now_iso": now_iso},
                )

            coro = self._run_reindex_job(
                job_id=job_id,
                scope=scope,
                provider_id=str(effective_provider_id) if effective_provider_id else None,
                model_override=cleaned_model_override,
                target_model_id=str(est["target_model_id"]),
                estimated_cost_cny=float(est["estimated_cost_cny"]),
            )
            task = asyncio.create_task(coro)
            self._bg_tasks[job_id] = task
            task.add_done_callback(lambda _t: self._bg_tasks.pop(job_id, None))
        if wait_for_completion:
            await task
        return self.get_job(job_id) or {"id": job_id, "status": "QUEUED"}

    async def await_all_tasks(self) -> None:
        if self._bg_tasks:
            await asyncio.gather(*list(self._bg_tasks.values()), return_exceptions=True)

    def _update_job(
        self,
        job_id: str,
        *,
        status: str | None = None,
        progress_pct: int | None = None,
        payload_updates: dict[str, Any] | None = None,
        error_message: str | None = None,
    ) -> None:
        now_iso = now_cst_iso()
        with self.core_db.session() as session:
            row = session.execute(
                text("SELECT status, progress_pct, payload_json FROM async_jobs WHERE id = :id"),
                {"id": job_id},
            ).mappings().first()
            if row is None:
                return
            try:
                payload = json.loads(row["payload_json"] or "{}")
            except ValueError:
                payload = {}
            if payload_updates:
                payload.update(payload_updates)
            session.execute(
                text(
                    """
                    UPDATE async_jobs
                    SET status = :st,
                        progress_pct = :pct,
                        payload_json = :payload,
                        error_message = :err,
                        updated_at = :now_iso
                    WHERE id = :id
                    """
                ),
                {
                    "st": status or str(row["status"]),
                    "pct": int(progress_pct if progress_pct is not None else row["progress_pct"]),
                    "payload": json.dumps(payload, ensure_ascii=False),
                    "err": error_message,
                    "now_iso": now_iso,
                    "id": job_id,
                },
            )

    def _fetch_active_chunks_snapshot(self, scope: VisibilityScope) -> list[dict[str, Any]]:
        with self.core_db.session() as session:
            rows = session.execute(
                text(
                    "SELECT id, content, token_count, group_id FROM kb_chunks "
                    "WHERE visibility_scope = :sc AND is_active = 1 ORDER BY id ASC"
                ),
                {"sc": scope},
            ).mappings().all()
        return [dict(r) for r in rows]

    def _split_batches(self, chunks: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
        token_cap = max(256, int(self.finops.settings.finops_per_call_token_cap * 0.75))
        batches: list[list[dict[str, Any]]] = []
        cur: list[dict[str, Any]] = []
        acc = 0
        for ch in chunks:
            t = max(1, int(ch.get("token_count") or 1))
            if cur and (len(cur) >= 16 or acc + t > token_cap):
                batches.append(cur)
                cur = []
                acc = 0
            cur.append(ch)
            acc += t
        if cur:
            batches.append(cur)
        return batches

    async def _embed_batch(
        self,
        batch: list[dict[str, Any]],
        *,
        provider_id: str | None = None,
        model_override: str | None = None,
    ) -> tuple[list[list[float]], str, int]:
        group_id = str(batch[0].get("group_id") or "")
        resp = await self.finops.call_embeddings(
            module_name="REINDEX",
            texts=[str(c["content"]) for c in batch],
            group_id=group_id,
            provider_id=provider_id,
            model_override=model_override,
        )
        data = resp.get("data") or {}
        billing = resp.get("billing") or {}
        model_id = str(
            billing.get("model_name") or model_override or data.get("model") or "BAAI/bge-m3"
        )
        raw_items = sorted(
            (x for x in (data.get("data") or []) if isinstance(x, dict)),
            key=lambda x: int(x.get("index", 0)),
        )
        if len(raw_items) != len(batch):
            raise ValueError(
                f"重索引批次向量返回数量 ({len(raw_items)}) 与请求数 ({len(batch)}) 不一致"
            )
        vectors = [[float(v) for v in item["embedding"]] for item in raw_items]
        dim = len(vectors[0])
        if dim <= 0 or any(len(v) != dim for v in vectors):
            raise ValueError("重索引批次返回向量维度为空或不一致")
        return vectors, model_id, dim

    async def _run_reindex_job(
        self,
        *,
        job_id: str,
        scope: VisibilityScope,
        provider_id: str | None,
        model_override: str | None,
        target_model_id: str,
        estimated_cost_cny: float,
    ) -> None:
        self._update_job(job_id, status="RUNNING", progress_pct=2)
        building_reg_id: str | None = None
        shadow_table = ""
        target_store = self.registry.store_for_scope(scope)
        embedded_ids: set[int] = set()
        resolved_dim = 0

        try:
            chunks = self._fetch_active_chunks_snapshot(scope)
            if not chunks:
                raise ValueError(f"{scope} 活跃切片为空")

            batches = self._split_batches(chunks)
            total_chunks = len(chunks)
            processed = 0

            for idx, batch in enumerate(batches):
                # 在 SQLite 事务外请求 Embedding HTTP
                vectors, model_id, dim = await self._embed_batch(
                    batch, provider_id=provider_id, model_override=model_override
                )
                if building_reg_id is None:
                    resolved_dim = dim
                    reg = await self.registry.create_building_registry(
                        scope=scope,
                        embed_model_id=model_id or target_model_id,
                        embed_dim=dim,
                        estimated_cost_cny=estimated_cost_cny,
                    )
                    building_reg_id = str(reg["id"])
                    shadow_table = str(reg["table_name"])
                    self._update_job(
                        job_id,
                        payload_updates={
                            "building_reg_id": building_reg_id,
                            "building_table": shadow_table,
                            "embed_dim": dim,
                        },
                    )
                elif dim != resolved_dim:
                    raise ValueError(f"影子重索引维度突变 ({resolved_dim} -> {dim})")

                pairs = [(int(ch["id"]), vec) for ch, vec in zip(batch, vectors, strict=True)]
                target_store.upsert_vectors_batch(shadow_table, pairs)
                embedded_ids.update(cid for cid, _ in pairs)
                processed += len(batch)
                pct = min(90, max(5, int((processed / max(1, total_chunks)) * 90)))
                self._update_job(
                    job_id,
                    progress_pct=pct,
                    payload_updates={"processed_chunks": processed, "batch_index": idx + 1},
                )

            if building_reg_id is None or not shadow_table:
                raise RuntimeError("未成功初始化影子向量表")

            # 切换前循环对齐：补齐窗口内新发布切片并清洗已删除/降级失效切片，然后在持有作用域锁下原子切流
            promoted: dict[str, Any] | None = None
            for _round in range(4):
                latest_chunks = self._fetch_active_chunks_snapshot(scope)
                latest_ids = {int(c["id"]) for c in latest_chunks}
                stale_ids = sorted(embedded_ids - latest_ids)
                if stale_ids:
                    target_store.delete_by_chunk_ids(shadow_table, stale_ids)
                    embedded_ids.difference_update(stale_ids)

                missing_chunks = [c for c in latest_chunks if int(c["id"]) not in embedded_ids]
                if missing_chunks:
                    for mbatch in self._split_batches(missing_chunks):
                        mvecs, _mmodel, mdim = await self._embed_batch(
                            mbatch, provider_id=provider_id, model_override=model_override
                        )
                        if mdim != resolved_dim:
                            raise ValueError(f"增量补齐批次维度不一致 ({resolved_dim} vs {mdim})")
                        mpairs = [
                            (int(ch["id"]), vec) for ch, vec in zip(mbatch, mvecs, strict=True)
                        ]
                        target_store.upsert_vectors_batch(shadow_table, mpairs)
                        embedded_ids.update(cid for cid, _ in mpairs)

                promoted = await self.registry.try_atomic_promote_building(
                    scope=scope,
                    building_reg_id=building_reg_id,
                    embedded_ids=embedded_ids,
                )
                if promoted is not None:
                    break

            if promoted is None:
                raise RuntimeError("影子重索引切流前并发写入持续未收敛，已回滚影子表请稍后重试")

            self._update_job(
                job_id,
                status="SUCCEEDED",
                progress_pct=100,
                payload_updates={
                    "processed_chunks": len(embedded_ids),
                    "promoted_table": promoted["table_name"],
                    "promoted_generation": promoted["index_generation"],
                    "embed_dim": promoted["embed_dim"],
                },
            )
        except (
            BudgetTrippedError,
            ProviderUnavailableError,
            sqlite3.Error,
            SQLAlchemyError,
            OSError,
            RuntimeError,
            ValueError,
            TypeError,
            KeyError,
            LookupError,
        ) as exc:
            logger.warning("影子重索引任务失败 (%s/%s): %s", job_id, scope, exc)
            if building_reg_id is not None:
                await self.registry.abort_building_registry(scope, building_reg_id)
            self._update_job(
                job_id,
                status="FAILED",
                error_message=str(exc),
                payload_updates={"rolled_back": True},
            )
