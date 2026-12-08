"""第 4 段管线：双物理向量库注册表管理与 FTS5 同步向量化索引器。"""

from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
import uuid
from typing import Any

from sqlalchemy import text

from app.db.core import CoreDatabaseManager
from app.db.vectors import PrivateVectorStore, PublicVectorStore, SqliteVecStore, VisibilityScope
from app.gateway.finops_breaker import FinOpsGateway
from app.pipeline.contracts import (
    ChunkPiece,
    EmbedderProtocol,
    EmbeddingDimensionMismatchError,
    EmbedIndexResult,
    ReindexAlreadyRunningError,
)
from app.pipeline.text_utils import now_cst_iso

logger = logging.getLogger(__name__)

_MODEL_SLUG_RE = re.compile(r"[^a-zA-Z0-9]+")


def _slugify_model(model_id: str) -> str:
    tail = model_id.rsplit("/", 1)[-1]
    slug = _MODEL_SLUG_RE.sub("_", tail).strip("_").lower()
    if not slug or not slug[0].isalpha():
        slug = f"m_{slug}"
    return slug[:24]


def make_vector_table_name(
    scope: VisibilityScope, model_id: str, embed_dim: int, generation: int
) -> str:
    """构造满足 vectors.py 安全前缀与长度限制的向量虚表名。"""
    prefix = "vec_public" if scope == "PUBLIC_GROUP" else "vec_private"
    return f"{prefix}_{_slugify_model(model_id)}_{int(embed_dim)}_g{int(generation)}"


class VectorRegistryManager:
    """管理 vector_index_registry 的活跃代次、维度校验与空表平滑重绑。"""

    def __init__(
        self,
        core_db: CoreDatabaseManager,
        public_vec: PublicVectorStore,
        private_vec: PrivateVectorStore,
    ) -> None:
        self.core_db = core_db
        self.public_vec = public_vec
        self.private_vec = private_vec
        self._locks: dict[VisibilityScope, asyncio.Lock] = {
            "PUBLIC_GROUP": asyncio.Lock(),
            "PRIVATE_OWNER": asyncio.Lock(),
        }

    def store_for_scope(self, scope: VisibilityScope) -> SqliteVecStore:
        if scope == "PUBLIC_GROUP":
            return self.public_vec
        return self.private_vec

    def get_active_registry(self, scope: VisibilityScope) -> dict[str, Any] | None:
        """读取指定作用域当前 ACTIVE 的向量表注册信息。"""
        with self.core_db.session() as session:
            row = session.execute(
                text(
                    "SELECT * FROM vector_index_registry "
                    "WHERE visibility_scope = :scope AND status = 'ACTIVE' LIMIT 1"
                ),
                {"scope": scope},
            ).mappings().first()
        return dict(row) if row else None

    async def ensure_active_table(
        self, scope: VisibilityScope, embed_model_id: str, embed_dim: int
    ) -> dict[str, Any]:
        """校验或初始化物理向量虚表；空表允许零损重绑维度，非空库维度冲突严格阻断。"""
        async with self._locks[scope]:
            return self._ensure_active_table_unlocked(scope, embed_model_id, embed_dim)

    def _ensure_active_table_unlocked(
        self, scope: VisibilityScope, embed_model_id: str, embed_dim: int
    ) -> dict[str, Any]:
        """在已持有 scope 异步锁前提下校验/初始化物理向量虚表。"""
        store = self.store_for_scope(scope)
        active = self.get_active_registry(scope)
        if active is not None:
            same_model = str(active["embed_model_id"]) == embed_model_id
            same_dim = int(active["embed_dim"]) == int(embed_dim)
            if same_model and same_dim:
                store.ensure_table(str(active["table_name"]), int(embed_dim))
                return active

            live_chunks = self._count_active_chunks(scope)
            if live_chunks > 0:
                raise EmbeddingDimensionMismatchError(
                    f"{scope} 已有 {live_chunks} 条活跃切片绑定为 "
                    f"{active['embed_model_id']}({active['embed_dim']}维)，"
                    f"无法直接混写 {embed_model_id}({embed_dim}维)；请通过影子重索引切换"
                )

            old_table = str(active["table_name"])
            next_gen = int(active["index_generation"]) + 1
            new_table = make_vector_table_name(scope, embed_model_id, embed_dim, next_gen)
            new_id = f"vecreg_{uuid.uuid4().hex[:14]}"
            now_iso = now_cst_iso()
            with self.core_db.session() as session:
                session.execute(
                    text("UPDATE vector_index_registry SET status = 'RETIRED' WHERE id = :id"),
                    {"id": active["id"]},
                )
                session.execute(
                    text(
                        """
                        INSERT INTO vector_index_registry (
                            id, visibility_scope, embed_model_id, embed_dim,
                            index_generation, vec_db_filename, table_name,
                            backend_type, status, chunk_count, activated_at, created_at
                        ) VALUES (
                            :id, :scope, :model_id, :dim,
                            :gen, :db_file, :tbl,
                            'sqlite_vec', 'ACTIVE', 0, :ts, :ts
                        )
                        """
                    ),
                    {
                        "id": new_id,
                        "scope": scope,
                        "model_id": embed_model_id,
                        "dim": int(embed_dim),
                        "gen": next_gen,
                        "db_file": store.db_path.name,
                        "tbl": new_table,
                        "ts": now_iso,
                    },
                )
            if store.table_exists(old_table):
                store.drop_table(old_table)
            store.ensure_table(new_table, int(embed_dim))
            return self.get_active_registry(scope)  # type: ignore[return-value]

        new_table = make_vector_table_name(scope, embed_model_id, embed_dim, 1)
        new_id = f"vecreg_{uuid.uuid4().hex[:14]}"
        now_iso = now_cst_iso()
        with self.core_db.session() as session:
            session.execute(
                text(
                    """
                    INSERT INTO vector_index_registry (
                        id, visibility_scope, embed_model_id, embed_dim,
                        index_generation, vec_db_filename, table_name,
                        backend_type, status, chunk_count, activated_at, created_at
                    ) VALUES (
                        :id, :scope, :model_id, :dim,
                        1, :db_file, :tbl,
                        'sqlite_vec', 'ACTIVE', 0, :ts, :ts
                    )
                    """
                ),
                {
                    "id": new_id,
                    "scope": scope,
                    "model_id": embed_model_id,
                    "dim": int(embed_dim),
                    "db_file": store.db_path.name,
                    "tbl": new_table,
                    "ts": now_iso,
                },
            )
        store.ensure_table(new_table, int(embed_dim))
        return self.get_active_registry(scope)  # type: ignore[return-value]

    def _count_active_chunks(self, scope: VisibilityScope) -> int:
        with self.core_db.session() as session:
            return int(
                session.execute(
                    text(
                        "SELECT COUNT(*) FROM kb_chunks "
                        "WHERE visibility_scope = :scope AND is_active = 1"
                    ),
                    {"scope": scope},
                ).scalar_one()
            )

    def refresh_chunk_count(self, scope: VisibilityScope) -> int:
        """重新统计指定作用域活跃切片数并同步至当前 ACTIVE 注册表记录。"""
        count = self._count_active_chunks(scope)
        with self.core_db.session() as session:
            session.execute(
                text(
                    "UPDATE vector_index_registry SET chunk_count = :cnt "
                    "WHERE visibility_scope = :scope AND status = 'ACTIVE'"
                ),
                {"cnt": count, "scope": scope},
            )
        return count

    def list_registries(self, scope: VisibilityScope | None = None) -> list[dict[str, Any]]:
        """列出向量索引注册表历史与当前活跃代次。"""
        with self.core_db.session() as session:
            if scope:
                rows = session.execute(
                    text(
                        "SELECT * FROM vector_index_registry WHERE visibility_scope = :sc "
                        "ORDER BY index_generation DESC, created_at DESC"
                    ),
                    {"sc": scope},
                ).mappings().all()
            else:
                rows = session.execute(
                    text(
                        "SELECT * FROM vector_index_registry "
                        "ORDER BY visibility_scope ASC, index_generation DESC, created_at DESC"
                    )
                ).mappings().all()
        return [dict(r) for r in rows]

    async def create_building_registry(
        self,
        scope: VisibilityScope,
        embed_model_id: str,
        embed_dim: int,
        *,
        estimated_cost_cny: float = 0.0,
    ) -> dict[str, Any]:
        """在独立代次创建 BUILDING 影子向量虚表（并发安全，绝不触碰当前 ACTIVE 索引）。"""
        store = self.store_for_scope(scope)
        async with self._locks[scope]:
            with self.core_db.session() as session:
                running = session.execute(
                    text(
                        "SELECT id FROM vector_index_registry "
                        "WHERE visibility_scope = :sc AND status = 'BUILDING' LIMIT 1"
                    ),
                    {"sc": scope},
                ).first()
                if running is not None:
                    raise ReindexAlreadyRunningError(
                        f"{scope} 已有正在构建的影子重索引表 ({running[0]})，请等待完成"
                    )
                max_gen = int(
                    session.execute(
                        text(
                            "SELECT COALESCE(MAX(index_generation), 0) "
                            "FROM vector_index_registry WHERE visibility_scope = :sc"
                        ),
                        {"sc": scope},
                    ).scalar_one()
                    or 0
                )
                next_gen = max_gen + 1
                new_table = make_vector_table_name(scope, embed_model_id, embed_dim, next_gen)
                new_id = f"vecreg_{uuid.uuid4().hex[:14]}"
                now_iso = now_cst_iso()
                session.execute(
                    text(
                        """
                        INSERT INTO vector_index_registry (
                            id, visibility_scope, embed_model_id, embed_dim,
                            index_generation, vec_db_filename, table_name,
                            backend_type, status, chunk_count, estimated_cost_cny, created_at
                        ) VALUES (
                            :id, :scope, :model_id, :dim,
                            :gen, :db_file, :tbl,
                            'sqlite_vec', 'BUILDING', 0, :est_cost, :ts
                        )
                        """
                    ),
                    {
                        "id": new_id,
                        "scope": scope,
                        "model_id": embed_model_id,
                        "dim": int(embed_dim),
                        "gen": next_gen,
                        "db_file": store.db_path.name,
                        "tbl": new_table,
                        "est_cost": float(estimated_cost_cny),
                        "ts": now_iso,
                    },
                )
                created = session.execute(
                    text("SELECT * FROM vector_index_registry WHERE id = :id"), {"id": new_id}
                ).mappings().one()
            store.ensure_table(new_table, int(embed_dim))
            return dict(created)

    async def atomic_promote_building(
        self,
        scope: VisibilityScope,
        building_reg_id: str,
        chunk_count: int,
    ) -> dict[str, Any]:
        """短事务内将 BUILDING 影子表原子切换为 ACTIVE，退役并异步安全卸载旧物理虚表。"""
        async with self._locks[scope]:
            return self._atomic_promote_building_unlocked(scope, building_reg_id, chunk_count)

    async def try_atomic_promote_building(
        self,
        scope: VisibilityScope,
        building_reg_id: str,
        embedded_ids: set[int],
    ) -> dict[str, Any] | None:
        """在持锁窗口内复核活跃切片集合与影子表完全一致后再原子切流；不一致返回 None 触发补齐/清洗。"""
        async with self._locks[scope]:
            with self.core_db.session() as session:
                live_ids = {
                    int(cid)
                    for cid in session.execute(
                        text(
                            "SELECT id FROM kb_chunks "
                            "WHERE visibility_scope = :sc AND is_active = 1"
                        ),
                        {"sc": scope},
                    ).scalars().all()
                }
            if live_ids != embedded_ids:
                return None
            return self._atomic_promote_building_unlocked(
                scope, building_reg_id, len(embedded_ids)
            )

    def _atomic_promote_building_unlocked(
        self,
        scope: VisibilityScope,
        building_reg_id: str,
        chunk_count: int,
    ) -> dict[str, Any]:
        store = self.store_for_scope(scope)
        old_tables: list[str] = []
        now_iso = now_cst_iso()
        with self.core_db.session() as session:
            old_rows = session.execute(
                text(
                    "SELECT id, table_name FROM vector_index_registry "
                    "WHERE visibility_scope = :sc AND status = 'ACTIVE'"
                ),
                {"sc": scope},
            ).mappings().all()
            old_tables = [str(r["table_name"]) for r in old_rows if r["table_name"]]

            session.execute(
                text(
                    "UPDATE vector_index_registry SET status = 'RETIRED' "
                    "WHERE visibility_scope = :sc AND status = 'ACTIVE'"
                ),
                {"sc": scope},
            )
            upd = session.execute(
                text(
                    """
                    UPDATE vector_index_registry
                    SET status = 'ACTIVE',
                        chunk_count = :cnt,
                        activated_at = :ts
                    WHERE id = :bid AND visibility_scope = :sc AND status = 'BUILDING'
                    """
                ),
                {"cnt": int(chunk_count), "ts": now_iso, "bid": building_reg_id, "sc": scope},
            )
            if int(upd.rowcount or 0) == 0:
                raise ValueError(f"影子注册表 {building_reg_id} 状态异常，无法原子切换")
            promoted = session.execute(
                text("SELECT * FROM vector_index_registry WHERE id = :id"),
                {"id": building_reg_id},
            ).mappings().one()

        for old_tbl in old_tables:
            if old_tbl != str(promoted["table_name"]) and store.table_exists(old_tbl):
                try:
                    store.drop_table(old_tbl)
                except (sqlite3.Error, OSError, ValueError) as exc:
                    logger.warning("清理已退役向量旧表失败 (%s): %s", old_tbl, exc)
        return dict(promoted)

    def recover_stale_building_registries(self) -> int:
        """进程启动时清理遗留 BUILDING 影子注册记录与半成品虚表，防重启 409 永久死锁。"""
        cleaned = 0
        with self.core_db.session() as session:
            stale_rows = session.execute(
                text(
                    "SELECT id, visibility_scope, table_name "
                    "FROM vector_index_registry WHERE status = 'BUILDING'"
                )
            ).mappings().all()
            if not stale_rows:
                return 0
            session.execute(text("DELETE FROM vector_index_registry WHERE status = 'BUILDING'"))
        for row in stale_rows:
            cleaned += 1
            scope = str(row["visibility_scope"])
            tbl = str(row["table_name"] or "")
            if scope not in ("PUBLIC_GROUP", "PRIVATE_OWNER") or not tbl:
                continue
            store = self.store_for_scope(scope)  # type: ignore[arg-type]
            if store.table_exists(tbl):
                try:
                    store.drop_table(tbl)
                except (sqlite3.Error, OSError, ValueError) as exc:
                    logger.warning("启动清理遗留 BUILDING 影子表失败 (%s): %s", tbl, exc)
        return cleaned

    async def abort_building_registry(
        self, scope: VisibilityScope, building_reg_id: str
    ) -> None:
        """重索引失败或熔断时清理 BUILDING 影子虚表与注册记录，保持旧 ACTIVE 索引毫发无伤。"""
        store = self.store_for_scope(scope)
        async with self._locks[scope]:
            table_name = ""
            with self.core_db.session() as session:
                row = session.execute(
                    text(
                        "SELECT table_name FROM vector_index_registry "
                        "WHERE id = :bid AND visibility_scope = :sc AND status = 'BUILDING'"
                    ),
                    {"bid": building_reg_id, "sc": scope},
                ).mappings().first()
                if row:
                    table_name = str(row["table_name"])
                session.execute(
                    text(
                        "DELETE FROM vector_index_registry "
                        "WHERE id = :bid AND visibility_scope = :sc AND status = 'BUILDING'"
                    ),
                    {"bid": building_reg_id, "sc": scope},
                )
            if table_name and store.table_exists(table_name):
                try:
                    store.drop_table(table_name)
                except (sqlite3.Error, OSError, ValueError) as exc:
                    logger.warning("回滚删除 BUILDING 影子表失败 (%s): %s", table_name, exc)


class DualTrackEmbedder(EmbedderProtocol):
    """基于 FinOps 网关的双库物理路由嵌入器（公开进 public_vec，私密进 private_vec）。"""

    def __init__(
        self,
        core_db: CoreDatabaseManager,
        public_vec: PublicVectorStore,
        private_vec: PrivateVectorStore,
        finops: FinOpsGateway,
        registry_manager: VectorRegistryManager | None = None,
    ) -> None:
        self.core_db = core_db
        self.public_vec = public_vec
        self.private_vec = private_vec
        self.finops = finops
        self.registry = registry_manager or VectorRegistryManager(
            core_db=core_db, public_vec=public_vec, private_vec=private_vec
        )

    async def embed_query(
        self,
        query_text: str,
        *,
        module_name: str = "QA_CREATION",
        group_id: str = "",
    ) -> tuple[list[float], str, int, dict[str, Any] | None]:
        """向量化单条查询词并返回 (vector, model_id, dim, billing)。"""
        resp = await self.finops.call_embeddings(
            module_name=module_name,  # type: ignore[arg-type]
            texts=[query_text],
            group_id=group_id,
        )
        data = resp.get("data") or {}
        items = data.get("data") or []
        if not items or not isinstance(items[0], dict) or not items[0].get("embedding"):
            raise ValueError("嵌入模型未返回有效的 query embedding")
        vec = [float(x) for x in items[0]["embedding"]]
        billing = resp.get("billing") or {}
        model_id = str(data.get("model") or billing.get("model_name") or "BAAI/bge-m3")
        return vec, model_id, len(vec), billing

    async def index_chunks(
        self,
        doc_id: str,
        visibility_scope: VisibilityScope,
        pieces: list[ChunkPiece],
        *,
        agent_id: str,
        profile_id: str,
        group_id: str,
        project_id: str,
        phase: str,
        chunk_strategy_version: str,
        module_name: str = "EMBEDDING",
    ) -> EmbedIndexResult:
        if not pieces:
            raise ValueError("待向量化的切片列表不能为空")

        # 1. 在 SQLite 写锁外按微批调用 FinOps Embedding 网关（失败直接中止，不污染 DB）
        vectors: list[list[float]] = []
        agg_billing: dict[str, Any] = {"calls": 0, "total_tokens": 0, "cost_cny": 0.0}
        model_id = "BAAI/bge-m3"

        for batch in self._split_embedding_batches(pieces):
            resp = await self.finops.call_embeddings(
                module_name=module_name,  # type: ignore[arg-type]
                texts=[p.content for p in batch],
                group_id=group_id,
            )
            data = resp.get("data") or {}
            billing = resp.get("billing") or {}
            model_id = str(data.get("model") or billing.get("model_name") or model_id)
            agg_billing["calls"] += 1
            agg_billing["total_tokens"] += int(billing.get("total_tokens") or 0)
            agg_billing["cost_cny"] = round(
                agg_billing["cost_cny"] + float(billing.get("cost_cny") or 0.0), 6
            )

            raw_items = sorted(
                (x for x in (data.get("data") or []) if isinstance(x, dict)),
                key=lambda item: int(item.get("index", 0)),
            )
            if len(raw_items) != len(batch):
                raise ValueError(
                    f"嵌入接口返回向量数 ({len(raw_items)}) 与请求切片数 ({len(batch)}) 不一致"
                )
            for item in raw_items:
                vectors.append([float(v) for v in item["embedding"]])

        embed_dim = len(vectors[0])
        if embed_dim <= 0 or any(len(v) != embed_dim for v in vectors):
            raise ValueError("嵌入接口返回的向量维度不一致或为空")

        # 2-4. 在作用域短锁内原子校验 ACTIVE 维度、写入 kb_chunks + FTS5 + 向量虚表（防与影子切流撞车）
        now_iso = now_cst_iso()
        inserted_ids: list[int] = []
        async with self.registry._locks[visibility_scope]:
            reg = self.registry._ensure_active_table_unlocked(
                visibility_scope, model_id, embed_dim
            )
            table_name = str(reg["table_name"])
            target_store = self.registry.store_for_scope(visibility_scope)

            with self.core_db.session() as session:
                for piece in pieces:
                    chunk_uid = f"chk_{uuid.uuid4().hex[:16]}"
                    cur = session.execute(
                        text(
                            """
                            INSERT INTO kb_chunks (
                                chunk_uid, doc_id, agent_id, profile_id, group_id,
                                project_id, phase, visibility_scope, chunk_index,
                                content, tokenized_content, token_count,
                                chunk_strategy_version, char_start, char_end,
                                is_active, created_at
                            ) VALUES (
                                :uid, :doc_id, :agent_id, :profile_id, :group_id,
                                :project_id, :phase, :scope, :cidx,
                                :content, :tok_content, :tok_cnt,
                                :strat_ver, :cstart, :cend,
                                1, :now_iso
                            )
                            """
                        ),
                        {
                            "uid": chunk_uid,
                            "doc_id": doc_id,
                            "agent_id": agent_id,
                            "profile_id": profile_id,
                            "group_id": group_id,
                            "project_id": project_id,
                            "phase": phase,
                            "scope": visibility_scope,
                            "cidx": piece.chunk_index,
                            "content": piece.content,
                            "tok_content": piece.tokenized_content,
                            "tok_cnt": piece.token_count,
                            "strat_ver": chunk_strategy_version,
                            "cstart": piece.char_start,
                            "cend": piece.char_end,
                            "now_iso": now_iso,
                        },
                    )
                    chunk_id = int(cur.lastrowid)
                    inserted_ids.append(chunk_id)
                    session.execute(
                        text(
                            "INSERT INTO kb_chunks_fts(chunk_id, doc_id, visibility_scope, tokenized_content) "
                            "VALUES (:cid, :doc_id, :scope, :tok_content)"
                        ),
                        {
                            "cid": chunk_id,
                            "doc_id": doc_id,
                            "scope": visibility_scope,
                            "tok_content": piece.tokenized_content,
                        },
                    )

            try:
                target_store.upsert_vectors_batch(
                    table_name, list(zip(inserted_ids, vectors, strict=True))
                )
            except Exception:
                self._rollback_inserted_chunks(inserted_ids, target_store, table_name)
                raise

            self.registry.refresh_chunk_count(visibility_scope)
        return EmbedIndexResult(
            doc_id=doc_id,
            visibility_scope=visibility_scope,
            registry_id=str(reg["id"]),
            table_name=table_name,
            embed_model_id=model_id,
            embed_dim=embed_dim,
            chunk_ids=inserted_ids,
            billing=agg_billing,
        )

    def _split_embedding_batches(self, pieces: list[ChunkPiece]) -> list[list[ChunkPiece]]:
        token_budget = max(256, int(self.finops.settings.finops_per_call_token_cap * 0.75))
        batches: list[list[ChunkPiece]] = []
        current: list[ChunkPiece] = []
        acc_tokens = 0
        for piece in pieces:
            piece_toks = max(1, piece.token_count)
            if current and (len(current) >= 16 or acc_tokens + piece_toks > token_budget):
                batches.append(current)
                current = []
                acc_tokens = 0
            current.append(piece)
            acc_tokens += piece_toks
        if current:
            batches.append(current)
        return batches

    def _rollback_inserted_chunks(
        self,
        chunk_ids: list[int],
        store: SqliteVecStore,
        table_name: str,
    ) -> None:
        if not chunk_ids:
            return
        try:
            store.delete_by_chunk_ids(table_name, chunk_ids)
        except (sqlite3.Error, OSError, ValueError) as exc:
            logger.warning("回滚清理向量切片失败 (%s): %s", table_name, exc)
        ph = ",".join(f":c_{i}" for i in range(len(chunk_ids)))
        params = {f"c_{i}": cid for i, cid in enumerate(chunk_ids)}
        with self.core_db.session() as session:
            session.execute(text(f"DELETE FROM kb_chunks WHERE id IN ({ph})"), params)
