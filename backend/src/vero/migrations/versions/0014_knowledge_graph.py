"""knowledge graph memory: entities and dated relations, per user, approved like memories

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-08
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def _common() -> list[sa.Column[Any]]:
    return [
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("flagged", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column(
            "conversation_id",
            sa.String(32),
            sa.ForeignKey("conversations.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    ]


def upgrade() -> None:
    op.create_table(
        "graph_entities",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column(
            "user_id", sa.String(32), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("description", sa.String(500), nullable=False, server_default=""),
        sa.Column("embedding", sa.LargeBinary, nullable=True),
        sa.Column("embedding_model", sa.String(200), nullable=True),
        *_common(),
    )
    op.create_index("ix_graph_entities_user_id", "graph_entities", ["user_id"])
    op.create_table(
        "graph_relations",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column(
            "user_id", sa.String(32), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column(
            "subject_id",
            sa.String(32),
            sa.ForeignKey("graph_entities.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("predicate", sa.String(16), nullable=False),
        sa.Column(
            "object_id",
            sa.String(32),
            sa.ForeignKey("graph_entities.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("value", sa.String(300), nullable=False, server_default=""),
        sa.Column("happened_at", sa.DateTime(timezone=True), nullable=True),
        *_common(),
    )
    op.create_index("ix_graph_relations_user_id", "graph_relations", ["user_id"])
    op.create_index("ix_graph_relations_subject_id", "graph_relations", ["subject_id"])
    op.create_index("ix_graph_relations_object_id", "graph_relations", ["object_id"])


def downgrade() -> None:
    op.drop_table("graph_relations")
    op.drop_table("graph_entities")
