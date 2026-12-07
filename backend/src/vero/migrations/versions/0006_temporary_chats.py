"""temporary chats: hidden from history, no memory, erased after expires_at

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-07
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Plain ADD COLUMN (not batch mode) so the messages FTS triggers survive.
    op.add_column(
        "conversations",
        sa.Column("temporary", sa.Boolean, nullable=False, server_default=sa.false()),
    )
    op.add_column(
        "conversations",
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_conversations_expires_at", "conversations", ["expires_at"])


def downgrade() -> None:
    op.drop_index("ix_conversations_expires_at", "conversations")
    op.drop_column("conversations", "expires_at")
    op.drop_column("conversations", "temporary")
