"""Alembic 迁移环境入口：与 CoreDatabaseManager 共享 WAL/FULL 连接配置。"""

from __future__ import annotations

import os
from pathlib import Path

from alembic import context
from sqlalchemy import engine_from_config, event, pool

from app.db.core import configure_sqlite_connection

config = context.config


def _resolve_db_url() -> str:
    configured = config.get_main_option("sqlalchemy.url")
    if configured and ":///../data/db/core.db" not in configured:
        return configured
    data_dir = os.environ.get("DAFEIYU_DATA_DIR")
    db_dir = os.environ.get("DAFEIYU_DB_DIR")
    if db_dir:
        db_path = Path(db_dir) / "core.db"
    elif data_dir:
        db_path = Path(data_dir) / "db" / "core.db"
    else:
        db_path = Path(__file__).resolve().parents[2] / "data" / "db" / "core.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    return f"sqlite+pysqlite:///{db_path.as_posix()}"


def run_migrations_offline() -> None:
    url = _resolve_db_url()
    context.configure(url=url, target_metadata=None, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    section = config.get_section(config.config_ini_section, {})
    section["sqlalchemy.url"] = _resolve_db_url()
    connectable = engine_from_config(section, prefix="sqlalchemy.", poolclass=pool.NullPool)
    event.listen(connectable, "connect", configure_sqlite_connection)

    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=None)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
