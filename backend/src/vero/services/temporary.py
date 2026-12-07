"""Erasing chats: on request, and automatically for expired temporary chats."""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from vero.config import Settings
from vero.db import Database
from vero.models import Conversation, Document, utcnow
from vero.services.transcripts import purge_conversation

log = logging.getLogger("vero.chats")

SWEEP_SECONDS = 15 * 60


def erase_conversation(db: Session, settings: Settings, knowledge: Any, conv: Conversation) -> None:
    """Delete a chat with everything it left behind: messages and their search index,
    attached files on disk, and the Agent SDK's transcripts. Commits."""
    user_id, cid = conv.user_id, conv.id
    files = list(db.scalars(select(Document).where(Document.conversation_id == cid)))
    knowledge.remove_files_for(files)
    db.delete(conv)  # attached documents and their passages go by cascade
    db.commit()
    purge_conversation(settings.claude_home, settings.claude_cwd, user_id, cid)


def purge_expired_chats(
    database: Database, settings: Settings, knowledge: Any, busy: frozenset[str] = frozenset()
) -> int:
    """Erase temporary chats past their expiry (skipping any mid-reply). Returns count."""
    n = 0
    with database.session() as db:
        expired = list(
            db.scalars(
                select(Conversation).where(
                    Conversation.temporary.is_(True), Conversation.expires_at <= utcnow()
                )
            )
        )
        for conv in expired:
            if conv.id in busy:
                continue
            try:
                erase_conversation(db, settings, knowledge, conv)
                n += 1
            except Exception:
                db.rollback()
                log.exception("could not erase expired temporary chat %s", conv.id)
    if n:
        log.info("erased %d expired temporary chats", n)
    return n
