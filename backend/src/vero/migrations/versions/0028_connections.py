"""connections: last-used time and expiry for every stored credential

Revision ID: 0028
Revises: 0027
Create Date: 2026-12-08
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None

TABLES = ("connected_accounts", "sync_sources", "mcp_credentials", "telegram_links")


def upgrade() -> None:
    for table in TABLES:
        op.add_column(table, sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True))
        op.add_column(table, sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    for table in TABLES:
        with op.batch_alter_table(table) as b:
            b.drop_column("expires_at")
            b.drop_column("last_used_at")
