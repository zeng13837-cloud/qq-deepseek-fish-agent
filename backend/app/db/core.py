"""核心关系库（core.db）连接池与事务防损 PRAGMA 封装。"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker


def configure_sqlite_connection(dbapi_conn: Any, _connection_record: Any = None) -> None:
    """强制为每个 SQLite 连接注入 WAL、FULL 事务防损、外键及写锁等待策略。"""
    cursor = dbapi_conn.cursor()
    cursor.execute("PRAGMA journal_mode = WAL;")
    cursor.execute("PRAGMA synchronous = FULL;")
    cursor.execute("PRAGMA foreign_keys = ON;")
    cursor.execute("PRAGMA busy_timeout = 5000;")
    cursor.close()


class CoreDatabaseManager:
    """管理 data/db/core.db 的 SQLAlchemy Engine 与会话生命周期。"""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.profile_lock = threading.RLock()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.url = f"sqlite+pysqlite:///{self.db_path.as_posix()}"
        self.engine: Engine = create_engine(
            self.url,
            future=True,
            connect_args={"timeout": 30.0, "check_same_thread": False},
        )
        event.listen(self.engine, "connect", configure_sqlite_connection)
        self.session_factory = sessionmaker(
            bind=self.engine,
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
        )

    @contextmanager
    def session(self) -> Iterator[Session]:
        """提供带自动回滚保护的短事务会话上下文。"""
        db = self.session_factory()
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def verify_pragmas(self) -> dict[str, Any]:
        """读取并返回当前连接的真实 SQLite PRAGMA 状态。"""
        with self.engine.connect() as conn:
            journal_mode = conn.execute(text("PRAGMA journal_mode;")).scalar_one()
            synchronous = conn.execute(text("PRAGMA synchronous;")).scalar_one()
            foreign_keys = conn.execute(text("PRAGMA foreign_keys;")).scalar_one()
            busy_timeout = conn.execute(text("PRAGMA busy_timeout;")).scalar_one()
        return {
            "path": str(self.db_path),
            "journal_mode": str(journal_mode).lower(),
            "synchronous": int(synchronous),
            "foreign_keys": int(foreign_keys),
            "busy_timeout_ms": int(busy_timeout),
        }

    def inspect_schema_objects(self) -> dict[str, list[str]]:
        """统计 core.db 中已建立的业务表、虚表、视图与触发器。"""
        sql = text(
            """
            SELECT type, name
            FROM sqlite_master
            WHERE type IN ('table', 'view', 'trigger')
              AND name NOT LIKE 'sqlite_%'
              AND name NOT LIKE 'kb_chunks_fts_%'
            ORDER BY type, name
            """
        )
        with self.engine.connect() as conn:
            rows = conn.execute(sql).fetchall()
        return {
            "tables": [r[1] for r in rows if r[0] == "table"],
            "views": [r[1] for r in rows if r[0] == "view"],
            "triggers": [r[1] for r in rows if r[0] == "trigger"],
        }

    def dispose(self) -> None:
        self.engine.dispose()
