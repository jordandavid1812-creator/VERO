"""Read-only share links to a chat (M7).

Off unless the owner (or the server file) turns them on with the "sharing.links" setting:
"members" (only people signed in to this Vero can open a link) or "public" (anyone who
has the link). A link holds a copy of the chat's current messages, taken when it is made:
later messages, other branches, attachments' contents, tool steps, sources and memories
are never part of it. Only a SHA-256 hash of the link's secret is stored, so the link
can't be read back from the database; it expires, can be revoked, and stops working
everywhere at once if sharing is turned off (or narrowed from "public" to "members").
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from vero.models import Conversation, Message, ShareLink, User, utcnow
from vero.services.audit import audit
from vero.services.branches import path_to
from vero.services.prefs import Prefs

MAX_LINKS_PER_USER = 200
MAX_SNAPSHOT_CHARS = 2_000_000


class ShareError(Exception):
    """A link can't be made or opened (message shown to the person)."""


class ShareNotFound(ShareError):
    """No usable link: unknown, revoked, expired, or sharing is off (one answer for all)."""


class ShareNeedsSignIn(ShareError):
    """A members-only link opened without being signed in."""


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def snapshot(db: Session, conv: Conversation) -> list[dict[str, Any]]:
    """The chat's messages along the branch being shown, without anything private to the
    app (tool steps, sources, file contents)."""
    msgs = list(
        db.scalars(select(Message).where(Message.conversation_id == conv.id).order_by(Message.seq))
    )
    out: list[dict[str, Any]] = []
    used = 0
    for m in path_to(msgs, conv.leaf_id):
        if m.role not in ("user", "assistant") or m.status != "complete":
            continue
        used += len(m.content)
        if used > MAX_SNAPSHOT_CHARS:
            raise ShareError("This chat is too long to share.")
        out.append(
            {
                "role": m.role,
                "content": m.content,
                "created_at": _aware(m.created_at).isoformat(),
                "attachments": [
                    str(a.get("name", "file"))[:200]
                    for a in (m.attachments or [])
                    if isinstance(a, dict)
                ],
            }
        )
    return out


@dataclass
class Created:
    link: ShareLink
    token: str


def create(db: Session, prefs: Prefs, user: User, conv: Conversation, days: int | None) -> Created:
    scope = prefs.value(db, user, "sharing.links")
    if scope == "off":
        raise ShareError("Sharing is turned off on this server.")
    if conv.user_id != user.id:
        raise ShareNotFound("Chat not found")
    if conv.temporary:
        raise ShareError("Temporary chats can't be shared.")
    longest = int(prefs.value(db, user, "sharing.max_days"))
    days = min(days or longest, longest)
    count = len(list(db.scalars(select(ShareLink.id).where(ShareLink.user_id == user.id))))
    if count >= MAX_LINKS_PER_USER:
        raise ShareError(f"You can keep up to {MAX_LINKS_PER_USER} share links; revoke some.")
    messages = snapshot(db, conv)
    if not messages:
        raise ShareError("There is nothing in this chat to share yet.")
    token = secrets.token_urlsafe(32)
    now = utcnow()
    link = ShareLink(
        token_hash=_hash(token),
        user_id=user.id,
        conversation_id=conv.id,
        title=conv.title,
        messages=messages,
        scope=scope,
        created_at=now,
        expires_at=now + timedelta(days=days),
    )
    db.add(link)
    db.flush()
    audit(db, user.id, "share.created", share=link.id, chat=conv.id, scope=scope, days=days)
    return Created(link, token)


def open_link(db: Session, prefs: Prefs, token: str, viewer: User | None) -> ShareLink:
    """The link for a secret, if it may be opened now by this viewer."""
    if not token or len(token) > 100:
        raise ShareNotFound("Link not found")
    link = db.scalar(select(ShareLink).where(ShareLink.token_hash == _hash(token)))
    if link is None or link.revoked_at is not None or _aware(link.expires_at) <= utcnow():
        raise ShareNotFound("Link not found")
    # The setting as it is now, for the person who shared: turning sharing off (or down
    # to members only) applies to links that already exist.
    sharer = db.get(User, link.user_id)
    current = prefs.value(db, sharer, "sharing.links") if sharer is not None else "off"
    if current == "off":
        raise ShareNotFound("Link not found")
    members_only = link.scope == "members" or current == "members"
    if members_only and viewer is None:
        raise ShareNeedsSignIn("Sign in to open this link.")
    link.views = (link.views or 0) + 1
    return link


def revoke(db: Session, actor: User, link: ShareLink) -> None:
    if link.revoked_at is None:
        link.revoked_at = utcnow()
        audit(db, actor.id, "share.revoked", share=link.id, owner=link.user_id)
