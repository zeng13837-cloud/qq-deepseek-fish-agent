"""物理隔离双向量库接口与 sqlite-vec 实现（遵守代码铁律 #1：公开与私密句柄物理分离）。"""

from __future__ import annotations

import re
import sqlite3
import struct
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Literal, Protocol

import sqlite_vec

VisibilityScope = Literal["PUBLIC_GROUP", "PRIVATE_OWNER"]

_VALID_TABLE_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]{2,63}$")
_SCOPE_TABLE_PREFIX: dict[VisibilityScope, str] = {
    "PUBLIC_GROUP": "vec_public_",
    "PRIVATE_OWNER": "vec_private_",
}
_SCOPE_EXPECTED_FILENAME: dict[VisibilityScope, str] = {
    "PUBLIC_GROUP": "kb_public_vec.db",
    "PRIVATE_OWNER": "kb_private_vec.db",
}


class VectorStoreInterface(Protocol):
    """向量存储抽象契约，保障未来可平滑替换为其他向量引擎或兜底后端。"""

    scope: VisibilityScope
    db_path: Path

    def ensure_table(self, table_name: str, dim: int) -> None: ...

    def upsert_vector(
        self, table_name: str, chunk_id: int, embedding: Sequence[float]
    ) -> None: ...

    def upsert_vectors_batch(
        self, table_name: str, items: Sequence[tuple[int, Sequence[float]]]
    ) -> None: ...

    def upsert_vector_blob(
        self, table_name: str, chunk_id: int, blob: bytes
    ) -> None: ...

    def fetch_vectors_by_chunk_ids(
        self, table_name: str, chunk_ids: Sequence[int]
    ) -> dict[int, bytes]: ...

    def search_knn(
        self, table_name: str, query_embedding: Sequence[float], top_k: int = 5
    ) -> list[tuple[int, float]]: ...

    def delete_by_chunk_ids(self, table_name: str, chunk_ids: Sequence[int]) -> None: ...

    def drop_table(self, table_name: str) -> None: ...

    def health_check(self) -> dict[str, Any]: ...


class SqliteVecStore:
    """基于 sqlite-vec 的独立物理向量数据库封装。"""

    def __init__(self, db_path: Path, scope: VisibilityScope) -> None:
        expected_name = _SCOPE_EXPECTED_FILENAME[scope]
        if db_path.name != expected_name:
            raise ValueError(
                f"物理隔离校验失败：scope={scope} 必须绑定 {expected_name}，禁止绑定 {db_path.name}"
            )
        self.scope: VisibilityScope = scope
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

    def _validate_table_name(self, table_name: str) -> str:
        if not _VALID_TABLE_RE.match(table_name):
            raise ValueError(f"非法向量表名: {table_name}")
        required_prefix = _SCOPE_TABLE_PREFIX[self.scope]
        if not table_name.startswith(required_prefix):
            raise ValueError(
                f"作用域表前缀隔离失败：scope={self.scope} 仅允许 {required_prefix}*，收到 {table_name}"
            )
        return table_name

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        try:
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("PRAGMA synchronous = FULL;")
            conn.execute("PRAGMA busy_timeout = 5000;")
            conn.enable_load_extension(True)
            sqlite_vec.load(conn)
            conn.enable_load_extension(False)
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @staticmethod
    def _pack_float32(vector: Sequence[float]) -> bytes:
        return struct.pack(f"{len(vector)}f", *vector)

    def ensure_table(self, table_name: str, dim: int) -> None:
        if dim <= 0:
            raise ValueError(f"向量维度必须大于 0，收到 {dim}")
        safe_name = self._validate_table_name(table_name)
        with self._connect() as conn:
            conn.execute(
                f"CREATE VIRTUAL TABLE IF NOT EXISTS {safe_name} USING vec0("
                f"chunk_id INTEGER PRIMARY KEY, embedding FLOAT[{int(dim)}]"
                ")"
            )

    def upsert_vector(
        self, table_name: str, chunk_id: int, embedding: Sequence[float]
    ) -> None:
        blob = self._pack_float32(embedding)
        self.upsert_vector_blob(table_name, chunk_id, blob)

    def upsert_vectors_batch(
        self, table_name: str, items: Sequence[tuple[int, Sequence[float]]]
    ) -> None:
        """单连接单事务批量写入向量，大幅减少 WSL2 ext4 同步 fsync 开销。"""
        if not items:
            return
        safe_name = self._validate_table_name(table_name)
        packed = [(int(cid), self._pack_float32(vec)) for cid, vec in items]
        cids = [cid for cid, _ in packed]
        placeholders = ",".join("?" for _ in cids)
        with self._connect() as conn:
            conn.execute(
                f"DELETE FROM {safe_name} WHERE chunk_id IN ({placeholders})",
                tuple(cids),
            )
            conn.executemany(
                f"INSERT INTO {safe_name}(chunk_id, embedding) VALUES (?, ?)",
                packed,
            )

    def upsert_vector_blob(
        self, table_name: str, chunk_id: int, blob: bytes
    ) -> None:
        """写入原始 float32 字节向量（支持跨库 0-Token 无损迁移）。"""
        self.upsert_vector_blobs_batch(table_name, [(chunk_id, blob)])

    def upsert_vector_blobs_batch(
        self, table_name: str, items: Sequence[tuple[int, bytes]]
    ) -> None:
        """单连接单事务批量写入原始 float32 字节向量（支持 0-Token 跨库迁移）。"""
        if not items:
            return
        safe_name = self._validate_table_name(table_name)
        packed = [(int(cid), blob) for cid, blob in items]
        cids = [cid for cid, _ in packed]
        placeholders = ",".join("?" for _ in cids)
        with self._connect() as conn:
            conn.execute(
                f"DELETE FROM {safe_name} WHERE chunk_id IN ({placeholders})",
                tuple(cids),
            )
            conn.executemany(
                f"INSERT INTO {safe_name}(chunk_id, embedding) VALUES (?, ?)",
                packed,
            )

    def fetch_vectors_by_chunk_ids(
        self, table_name: str, chunk_ids: Sequence[int]
    ) -> dict[int, bytes]:
        """按 chunk_id 批量读取原始 float32 向量字节（用于同维度 0-Token 迁移）。"""
        if not chunk_ids:
            return {}
        safe_name = self._validate_table_name(table_name)
        placeholders = ",".join("?" for _ in chunk_ids)
        with self._connect() as conn:
            exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name = ?",
                (safe_name,),
            ).fetchone()
            if not exists:
                return {}
            rows = conn.execute(
                f"SELECT chunk_id, embedding FROM {safe_name} WHERE chunk_id IN ({placeholders})",
                tuple(int(cid) for cid in chunk_ids),
            ).fetchall()
        return {int(row[0]): bytes(row[1]) for row in rows if row[1] is not None}

    def table_exists(self, table_name: str) -> bool:
        """检查指定向量虚表是否已物理建表，避免空库检索报错。"""
        safe_name = self._validate_table_name(table_name)
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name = ?",
                (safe_name,),
            ).fetchone()
        return row is not None

    def search_knn(
        self, table_name: str, query_embedding: Sequence[float], top_k: int = 5
    ) -> list[tuple[int, float]]:
        safe_name = self._validate_table_name(table_name)
        blob = self._pack_float32(query_embedding)
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT chunk_id, distance FROM {safe_name} "
                "WHERE embedding MATCH ? AND k = ? ORDER BY distance",
                (blob, int(top_k)),
            ).fetchall()
        return [(int(row[0]), float(row[1])) for row in rows]

    def delete_by_chunk_ids(self, table_name: str, chunk_ids: Sequence[int]) -> None:
        if not chunk_ids:
            return
        safe_name = self._validate_table_name(table_name)
        placeholders = ",".join("?" for _ in chunk_ids)
        with self._connect() as conn:
            conn.execute(
                f"DELETE FROM {safe_name} WHERE chunk_id IN ({placeholders})",
                tuple(int(cid) for cid in chunk_ids),
            )

    def drop_table(self, table_name: str) -> None:
        safe_name = self._validate_table_name(table_name)
        with self._connect() as conn:
            conn.execute(f"DROP TABLE IF EXISTS {safe_name}")

    def health_check(self) -> dict[str, Any]:
        with self._connect() as conn:
            vec_version = conn.execute("SELECT vec_version()").fetchone()[0]
            journal_mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
            synchronous = conn.execute("PRAGMA synchronous;").fetchone()[0]
        return {
            "scope": self.scope,
            "path": str(self.db_path),
            "sqlite_vec_version": str(vec_version),
            "journal_mode": str(journal_mode).lower(),
            "synchronous": int(synchronous),
        }


class PublicVectorStore(SqliteVecStore):
    """纯公开向量库专用连接类（群聊链路唯一允许注入的向量依赖）。"""

    def __init__(self, db_dir: Path) -> None:
        super().__init__(db_path=db_dir / "kb_public_vec.db", scope="PUBLIC_GROUP")


class PrivateVectorStore(SqliteVecStore):
    """纯私密向量库专用连接类（仅限主人私聊与 Web 后台注入）。"""

    def __init__(self, db_dir: Path) -> None:
        super().__init__(db_path=db_dir / "kb_private_vec.db", scope="PRIVATE_OWNER")
