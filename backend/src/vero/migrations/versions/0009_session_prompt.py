"""session prompt: fingerprint of the system prompt each Agent SDK session started with

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-07
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Plain ADD COLUMN (not batch mode) so the message search triggers survive. Existing
    # sessions have no fingerprint, so each chat starts one fresh session (history replayed).
    op.add_column("conversations", sa.Column("sdk_prompt_hash", sa.String(64), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("conversations") as batch:
        batch.drop_column("sdk_prompt_hash")
