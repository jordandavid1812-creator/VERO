"""thinking modes: a mode per chat and per preset; each reply's mode and reasoning summary

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-08
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Plain ADD COLUMN (not batch mode) so the search triggers on messages survive.
    op.add_column(
        "conversations",
        sa.Column("mode", sa.String(8), nullable=False, server_default="think"),
    )
    op.add_column("presets", sa.Column("mode", sa.String(8), nullable=True))
    op.add_column("messages", sa.Column("mode", sa.String(8), nullable=True))
    op.add_column("messages", sa.Column("reasoning", sa.Text, nullable=True))


def downgrade() -> None:
    op.drop_column("messages", "reasoning")
    op.drop_column("messages", "mode")
    op.drop_column("presets", "mode")
    op.drop_column("conversations", "mode")
