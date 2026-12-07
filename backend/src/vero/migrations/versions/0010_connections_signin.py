"""connections sign-in and skill switches: encrypted OAuth tokens for MCP connections,
and the operator skills each user has switched off

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-07
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "mcp_credentials",
        sa.Column("server", sa.String(32), primary_key=True),
        # Fernet-encrypted JSON (VERO_SECRET_KEY); never returned by the API.
        sa.Column("tokens", sa.Text, nullable=True),
        sa.Column("client_info", sa.Text, nullable=True),
        sa.Column(
            "signed_in_by",
            sa.String(32),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    # Plain ADD COLUMN (not batch mode) so existing triggers survive.
    op.add_column(
        "users",
        sa.Column("disabled_skills", sa.JSON, nullable=False, server_default="[]"),
    )


def downgrade() -> None:
    with op.batch_alter_table("users") as batch:
        batch.drop_column("disabled_skills")
    op.drop_table("mcp_credentials")
