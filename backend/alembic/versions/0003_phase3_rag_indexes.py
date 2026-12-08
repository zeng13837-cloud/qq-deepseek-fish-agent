"""补齐 Phase 3 待审聚簇、回收站巡检及单作用域活跃向量索引的守卫索引。

Revision ID: 0003_phase3_rag_indexes
Revises: 0002_raw_msg_dedup_index
Create Date: 2026-11-27
"""

from __future__ import annotations

from alembic import op

revision = "0003_phase3_rag_indexes"
down_revision = "0002_raw_msg_dedup_index"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_vec_reg_active_scope "
        "ON vector_index_registry(visibility_scope) WHERE status = 'ACTIVE'"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_raw_msg_scope_status_time "
        "ON raw_messages(visibility_scope, status, msg_timestamp)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_kb_docs_recycle_purge "
        "ON kb_documents(status, purge_after_at) WHERE status = 'RECYCLE_BIN'"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_kb_docs_recycle_purge")
    op.execute("DROP INDEX IF EXISTS idx_raw_msg_scope_status_time")
    op.execute("DROP INDEX IF EXISTS uq_vec_reg_active_scope")
