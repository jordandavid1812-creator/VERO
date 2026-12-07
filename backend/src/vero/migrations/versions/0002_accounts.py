"""accounts: invites, TOTP 2FA, MFA challenges, persistent rate limits

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-07
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

TZ = sa.DateTime(timezone=True)


def upgrade() -> None:
    with op.batch_alter_table("users") as b:
        b.add_column(sa.Column("totp_secret_enc", sa.Text, nullable=True))
        b.add_column(sa.Column("totp_pending_enc", sa.Text, nullable=True))
        b.add_column(sa.Column("totp_last_step", sa.Integer, nullable=True))
        b.add_column(
            sa.Column("recovery_codes", sa.JSON, nullable=False, server_default=sa.text("'[]'"))
        )

    op.create_table(
        "invites",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column(
            "created_by",
            sa.String(32),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("created_at", TZ, nullable=False),
        sa.Column("expires_at", TZ, nullable=False),
        sa.Column("used_at", TZ, nullable=True),
        sa.Column(
            "used_by", sa.String(32), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True
        ),
    )
    op.create_index("ix_invites_token_hash", "invites", ["token_hash"], unique=True)
    op.create_index("ix_invites_created_by", "invites", ["created_by"])

    op.create_table(
        "mfa_challenges",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column(
            "user_id", sa.String(32), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("expires_at", TZ, nullable=False),
        sa.Column("attempts", sa.Integer, nullable=False),
    )
    op.create_index("ix_mfa_challenges_token_hash", "mfa_challenges", ["token_hash"], unique=True)
    op.create_index("ix_mfa_challenges_user_id", "mfa_challenges", ["user_id"])

    op.create_table(
        "rate_events",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("key_hash", sa.String(64), nullable=False),
        sa.Column("ts", sa.Float, nullable=False),
    )
    op.create_index("ix_rate_events_key_hash", "rate_events", ["key_hash"])
    op.create_index("ix_rate_events_ts", "rate_events", ["ts"])


def downgrade() -> None:
    op.drop_table("rate_events")
    op.drop_table("mfa_challenges")
    op.drop_table("invites")
    with op.batch_alter_table("users") as b:
        for col in ("recovery_codes", "totp_last_step", "totp_pending_enc", "totp_secret_enc"):
            b.drop_column(col)
