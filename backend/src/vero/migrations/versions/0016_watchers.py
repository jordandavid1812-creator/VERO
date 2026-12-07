"""watchers: web pages checked on a timer, and what they noticed

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-08
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def _user() -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(
        "user_id", sa.String(32), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )


def upgrade() -> None:
    op.create_table(
        "watchers",
        sa.Column("id", sa.String(32), primary_key=True),
        _user(),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("url", sa.String(2048), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("threshold", sa.Float, nullable=True),
        sa.Column("keyword", sa.String(200), nullable=True),
        sa.Column("near", sa.String(200), nullable=True),
        sa.Column("interval_minutes", sa.Integer, nullable=False, server_default="60"),
        sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("next_check_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_hash", sa.String(64), nullable=True),
        sa.Column("last_value", sa.String(64), nullable=True),
        sa.Column("snapshot", sa.Text, nullable=True),
        sa.Column("last_status", sa.String(16), nullable=True),
        sa.Column("last_error", sa.String(300), nullable=True),
        sa.Column("failures", sa.Integer, nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_watchers_user_id", "watchers", ["user_id"])
    op.create_index("ix_watchers_next_check_at", "watchers", ["next_check_at"])
    op.create_table(
        "watch_events",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column(
            "watcher_id",
            sa.String(32),
            sa.ForeignKey("watchers.id", ondelete="CASCADE"),
            nullable=False,
        ),
        _user(),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("summary", sa.Text, nullable=False),
        sa.Column("value", sa.String(64), nullable=True),
        sa.Column("seen", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_watch_events_watcher_id", "watch_events", ["watcher_id"])
    op.create_index("ix_watch_events_user_id", "watch_events", ["user_id"])


def downgrade() -> None:
    op.drop_table("watch_events")
    op.drop_table("watchers")
