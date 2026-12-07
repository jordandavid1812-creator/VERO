"""tools: notes, todos, permission rules, permission mode, tool steps

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-07
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

TZ = sa.DateTime(timezone=True)


def _owner() -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(
        "user_id", sa.String(32), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )


def upgrade() -> None:
    # Plain ADD COLUMN, not batch mode: on SQLite batch mode rebuilds the table, which
    # would drop the FTS triggers on messages (see 0001).
    op.add_column(
        "users",
        sa.Column("permission_mode", sa.String(16), nullable=False, server_default="ask"),
    )
    op.add_column(
        "messages",
        sa.Column("tool_steps", sa.JSON, nullable=False, server_default=sa.text("'[]'")),
    )

    op.create_table(
        "permission_rules",
        sa.Column("id", sa.String(32), primary_key=True),
        _owner(),
        sa.Column("effect", sa.String(8), nullable=False),
        sa.Column("tool", sa.String(64), nullable=False),
        sa.Column("domain", sa.String(253), nullable=True),
        sa.Column("created_at", TZ, nullable=False),
    )
    op.create_index("ix_permission_rules_user_id", "permission_rules", ["user_id"])

    op.create_table(
        "notes",
        sa.Column("id", sa.String(32), primary_key=True),
        _owner(),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("content", sa.Text, nullable=False),
        sa.Column("created_at", TZ, nullable=False),
        sa.Column("updated_at", TZ, nullable=False),
    )
    op.create_index("ix_notes_user_id", "notes", ["user_id"])

    op.create_table(
        "todos",
        sa.Column("id", sa.String(32), primary_key=True),
        _owner(),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("done", sa.Boolean, nullable=False),
        sa.Column("remind_at", TZ, nullable=True),
        sa.Column("created_at", TZ, nullable=False),
        sa.Column("done_at", TZ, nullable=True),
    )
    op.create_index("ix_todos_user_id", "todos", ["user_id"])


def downgrade() -> None:
    for t in ("todos", "notes", "permission_rules"):
        op.drop_table(t)
    with op.batch_alter_table("messages") as b:
        b.drop_column("tool_steps")
    with op.batch_alter_table("users") as b:
        b.drop_column("permission_mode")
