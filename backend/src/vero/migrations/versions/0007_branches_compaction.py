"""branches and compaction: message tree, current branch, conversation summaries, forks

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-07
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Plain ADD COLUMN (not batch mode) so the messages FTS triggers survive.
    op.add_column("messages", sa.Column("parent_id", sa.Integer, nullable=True))
    op.create_index("ix_messages_parent_id", "messages", ["parent_id"])
    op.add_column("conversations", sa.Column("leaf_id", sa.Integer, nullable=True))
    op.add_column("conversations", sa.Column("sdk_leaf_id", sa.Integer, nullable=True))
    op.add_column("conversations", sa.Column("summary", sa.Text, nullable=True))
    op.add_column("conversations", sa.Column("summary_upto_id", sa.Integer, nullable=True))
    op.add_column("conversations", sa.Column("forked_from", sa.String(32), nullable=True))

    # Existing chats are a single line: each message's parent is the one before it,
    # and the current branch ends at the last message.
    conn = op.get_bind()
    rows = conn.execute(
        sa.text("SELECT id, conversation_id, seq FROM messages ORDER BY conversation_id, seq")
    ).fetchall()
    prev: dict[str, tuple[int, int]] = {}
    by_seq: dict[tuple[str, int], int] = {}
    for mid, cid, seq in rows:
        if cid in prev:
            conn.execute(
                sa.text("UPDATE messages SET parent_id = :p WHERE id = :i"),
                {"p": prev[cid][0], "i": mid},
            )
        prev[cid] = (mid, seq)
        by_seq[(cid, seq)] = mid
    for cid, (last_id, _seq) in prev.items():
        conn.execute(
            sa.text("UPDATE conversations SET leaf_id = :l WHERE id = :c"),
            {"l": last_id, "c": cid},
        )
    # The SDK session marker moves from a sequence number to a message id.
    for cid, last_seq in conn.execute(
        sa.text("SELECT id, sdk_last_seq FROM conversations WHERE sdk_last_seq IS NOT NULL")
    ).fetchall():
        mid = by_seq.get((cid, last_seq))
        conn.execute(
            sa.text("UPDATE conversations SET sdk_leaf_id = :m WHERE id = :c"),
            {"m": mid, "c": cid},
        )


def downgrade() -> None:
    op.drop_column("conversations", "forked_from")
    op.drop_column("conversations", "summary_upto_id")
    op.drop_column("conversations", "summary")
    op.drop_column("conversations", "sdk_leaf_id")
    op.drop_column("conversations", "leaf_id")
    op.drop_index("ix_messages_parent_id", "messages")
    op.drop_column("messages", "parent_id")
