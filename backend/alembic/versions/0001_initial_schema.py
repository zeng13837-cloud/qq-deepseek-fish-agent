"""初始化 V1.0 六大域 25 张核心表、虚表与门禁视图（同源执行 docs/schema.sql）。

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-11-26
"""

from __future__ import annotations

import os
from pathlib import Path

from alembic import context, op

from app.db.init_db import apply_schema_sql, resolve_schema_sql_path

revision = "0001_initial_schema"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    cfg = context.config
    explicit_path = cfg.attributes.get("schema_sql_path") or os.environ.get("DAFEIYU_DOCS_DIR")
    candidate = Path(explicit_path) if explicit_path else None
    if candidate and candidate.is_dir():
        candidate = candidate / "schema.sql"
    schema_path = resolve_schema_sql_path(candidate)

    bind = op.get_bind()
    raw_conn = bind.connection.driver_connection
    apply_schema_sql(raw_conn, schema_path)


def downgrade() -> None:
    raise NotImplementedError("创世基线迁移不支持自动回退销毁核心数据表")
