"""Search across a user's chats: FTS5 on SQLite, LIKE elsewhere. Always user-scoped."""

from __future__ import annotations

import re
from dataclasses import dataclass

from sqlalchemy import or_, select, text
from sqlalchemy.orm import Session

from vero.models import Conversation, Message

MAX_TERMS = 8


@dataclass
class SearchHit:
    conversation_id: str
    title: str
    message_id: int | None
    snippet: str


def fts_query(raw: str) -> str | None:
    """Turn free text into a safe FTS5 query: each word quoted, prefix-matched, ANDed.

    Quoting every term means user input can never use FTS5 operators or column
    filters (NEAR, OR, ^, col:...), so it cannot cause syntax errors either.
    """
    terms = re.findall(r"\w+", raw, flags=re.UNICODE)[:MAX_TERMS]
    if not terms:
        return None
    return " ".join(f'"{t.replace(chr(34), chr(34) * 2)}"*' for t in terms)


def search_chats(
    db: Session, user_id: str, raw: str, is_sqlite: bool, limit: int = 30
) -> list[SearchHit]:
    raw = raw.strip()[:200]
    if not raw:
        return []
    hits: list[SearchHit] = []
    seen: set[str] = set()

    # Title matches first.
    like = f"%{raw.replace('%', '').replace('_', '')}%"
    for conv in db.scalars(
        select(Conversation)
        .where(
            Conversation.user_id == user_id,
            Conversation.temporary.is_(False),
            Conversation.title.ilike(like),
        )
        .order_by(Conversation.updated_at.desc())
        .limit(limit)
    ):
        hits.append(SearchHit(conv.id, conv.title, None, conv.title))
        seen.add(conv.id)

    if is_sqlite:
        q = fts_query(raw)
        if q is None:
            return hits
        rows = db.execute(
            text(
                "SELECT m.id, m.conversation_id, c.title, "
                "snippet(messages_fts, 0, '[', ']', '…', 12) AS snip "
                "FROM messages_fts JOIN messages m ON m.id = messages_fts.rowid "
                "JOIN conversations c ON c.id = m.conversation_id "
                "WHERE messages_fts MATCH :q AND m.user_id = :uid AND c.user_id = :uid "
                "AND c.temporary = 0 "
                "ORDER BY rank LIMIT :lim"
            ),
            {"q": q, "uid": user_id, "lim": limit},
        ).all()
        for mid, cid, title, snip in rows:
            if cid in seen:
                continue
            seen.add(cid)
            hits.append(SearchHit(cid, title, mid, snip))
    else:
        terms = re.findall(r"\w+", raw)[:MAX_TERMS]
        cond = [Message.content.ilike(f"%{t}%") for t in terms]
        for msg, title in db.execute(
            select(Message, Conversation.title)
            .join(Conversation, Conversation.id == Message.conversation_id)
            .where(
                Message.user_id == user_id,
                Conversation.user_id == user_id,
                Conversation.temporary.is_(False),
                or_(*cond),
            )
            .limit(limit)
        ):
            if msg.conversation_id in seen:
                continue
            seen.add(msg.conversation_id)
            hits.append(SearchHit(msg.conversation_id, title, msg.id, msg.content[:160]))
    return hits[:limit]
