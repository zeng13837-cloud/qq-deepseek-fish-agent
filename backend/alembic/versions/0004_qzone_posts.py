"""新增 QQ 空间图文说说发布台账表 qzone_posts（支持权限分级、#Qxx 确认与失败人工兜底）。

Revision ID: 0004_qzone_posts
Revises: 0003_phase3_rag_indexes
Create Date: 2026-12-02
"""

from __future__ import annotations

from alembic import op

revision = "0004_qzone_posts"
down_revision = "0003_phase3_rag_indexes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS qzone_posts (
            id               TEXT PRIMARY KEY,
            agent_id         TEXT NOT NULL REFERENCES agents(id),
            profile_id       TEXT NOT NULL REFERENCES group_profiles(id),
            confirm_code     TEXT NOT NULL,
            source_channel   TEXT NOT NULL CHECK (source_channel IN ('QQ_PRIVATE', 'WEB_ADMIN')),
            source_prompt    TEXT NOT NULL DEFAULT '',
            content_text     TEXT NOT NULL DEFAULT '',
            media_paths_json TEXT NOT NULL DEFAULT '[]',
            visibility_mode  TEXT NOT NULL DEFAULT 'SELF_ONLY' CHECK (visibility_mode IN ('SELF_ONLY', 'FRIENDS_ALL')),
            freedom_mode     TEXT NOT NULL CHECK (freedom_mode IN ('DISABLED', 'CONFIRM_REQUIRED', 'OWNER_DIRECT_ALLOWED')),
            ai_rewritten     INTEGER NOT NULL DEFAULT 0 CHECK (ai_rewritten IN (0, 1)),
            status           TEXT NOT NULL DEFAULT 'PENDING_CONFIRM' CHECK (status IN (
                'DRAFT', 'PENDING_CONFIRM', 'PUBLISHING', 'PUBLISHED', 'FALLBACK_MANUAL', 'EXPIRED', 'CANCELLED', 'FAILED'
            )),
            qzone_tid        TEXT NOT NULL DEFAULT '',
            error_message    TEXT,
            expires_at       TEXT,
            published_at     TEXT,
            created_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+08:00', 'now', '+8 hours')),
            updated_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+08:00', 'now', '+8 hours'))
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_qzone_posts_confirm ON qzone_posts(confirm_code, status, expires_at)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_qzone_posts_status_time ON qzone_posts(status, created_at)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_qzone_posts_status_time")
    op.execute("DROP INDEX IF EXISTS idx_qzone_posts_confirm")
    op.execute("DROP TABLE IF EXISTS qzone_posts")
