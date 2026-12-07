"""self-check: each reply's review (status, issues, and the original if it was revised)

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-08
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Plain ADD COLUMN (not batch mode) so the search triggers on messages survive.
    op.add_column("messages", sa.Column("check", sa.JSON, nullable=True))


def downgrade() -> None:
    op.drop_column("messages", "check")
