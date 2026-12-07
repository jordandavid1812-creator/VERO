"""layered settings and share links: each person's own settings, the owner's workspace
layer, read-only share links (snapshots, hashed secrets)

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-08
"""

from __future__ import annotations

import json

import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Plain ADD COLUMN (not batch mode) so existing triggers survive.
    op.add_column("users", sa.Column("preferences", sa.JSON, nullable=False, server_default="{}"))
    # Carry over the two settings that existed before, where they differ from the default.
    conn = op.get_bind()
    rows = conn.execute(sa.text("SELECT id, permission_mode, memory_enabled FROM users"))
    for uid, mode, memory in rows.fetchall():
        prefs: dict[str, object] = {}
        if mode in ("read_only", "trusted"):
            prefs["tools.permission_mode"] = mode
        if memory is not None and not bool(memory):
            prefs["memory.enabled"] = False
        if prefs:
            conn.execute(
                sa.text("UPDATE users SET preferences = :p WHERE id = :id"),
                {"p": json.dumps(prefs), "id": uid},
            )
    op.create_table(
        "workspace_settings",
        sa.Column("key", sa.String(64), primary_key=True),
        sa.Column("value", sa.JSON, nullable=True),
        sa.Column("has_value", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("locked", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("max_value", sa.JSON, nullable=True),
        sa.Column(
            "updated_by",
            sa.String(32),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "share_links",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column(
            "user_id",
            sa.String(32),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "conversation_id",
            sa.String(32),
            sa.ForeignKey("conversations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("messages", sa.JSON, nullable=False),
        sa.Column("scope", sa.String(16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("views", sa.Integer, nullable=False, server_default="0"),
    )
    op.create_index("ix_share_links_token_hash", "share_links", ["token_hash"], unique=True)
    op.create_index("ix_share_links_user_id", "share_links", ["user_id"])
    op.create_index("ix_share_links_conversation_id", "share_links", ["conversation_id"])


def downgrade() -> None:
    op.drop_table("share_links")
    op.drop_table("workspace_settings")
    op.drop_column("users", "preferences")
