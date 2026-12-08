"""修正 raw_messages 去重唯一索引，使实时采集(QQ_GROUP)与断连补拉(BACKFILL)天然幂等去重。

Revision ID: 0002_raw_msg_dedup_index
Revises: 0001_initial_schema
Create Date: 2026-11-26
"""

from __future__ import annotations

from alembic import op

revision = "0002_raw_msg_dedup_index"
down_revision = "0001_initial_schema"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("DROP INDEX IF EXISTS uq_raw_msg_dedup")
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_raw_msg_dedup "
        "ON raw_messages(visibility_scope, group_id, onebot_message_id) "
        "WHERE onebot_message_id IS NOT NULL"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS uq_raw_msg_dedup")
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_raw_msg_dedup "
        "ON raw_messages(source_type, group_id, onebot_message_id) "
        "WHERE onebot_message_id IS NOT NULL"
    )
