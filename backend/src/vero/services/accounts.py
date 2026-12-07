"""Account operations shared by the auth, account and admin APIs."""

from __future__ import annotations

import logging
import secrets
import shutil
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from vero.config import Settings
from vero.models import (
    AuditLog,
    Chunk,
    Conversation,
    Document,
    GraphEntity,
    GraphRelation,
    KnowledgeBase,
    Memory,
    Message,
    Preset,
    ShareLink,
    Skill,
    User,
)
from vero.security import totp
from vero.security.crypto import DecryptionError, SecretBox
from vero.services.transcripts import purge_user

log = logging.getLogger("vero.accounts")

EXPORT_FORMAT = "vero-export"
EXPORT_VERSION = 5


def totp_enabled(user: User) -> bool:
    return user.totp_secret_enc is not None


def check_second_factor(box: SecretBox, user: User, code: str) -> str | None:
    """Verify a TOTP or recovery code for a user with 2FA enabled.

    On success, records what was consumed on `user` (caller commits) and returns
    "totp" or "recovery". Returns None when the code is wrong or replayed.
    """
    if user.totp_secret_enc is None:
        return None
    try:
        secret: str | None = box.decrypt(user.totp_secret_enc)
    except DecryptionError:
        # Key lost or rotated: authenticator codes cannot be checked, but recovery
        # codes (stored as hashes) still work, so the user is not locked out.
        log.error("cannot decrypt 2FA secret for user %s; only recovery codes work", user.id)
        secret = None
    step = totp.verify(secret, code, last_used_step=user.totp_last_step) if secret else None
    if step is not None:
        user.totp_last_step = step
        return "totp"
    remaining = totp.use_recovery_code(list(user.recovery_codes or []), code)
    if remaining is not None:
        user.recovery_codes = remaining
        return "recovery"
    return None


def user_count(db: Session) -> int:
    return int(db.scalar(select(func.count()).select_from(User)) or 0)


def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=UTC)).isoformat()


def export_user(db: Session, user: User) -> dict[str, Any]:
    """Everything Vero stores about a user, minus credentials (password hash, TOTP
    secret, recovery-code hashes, session tokens)."""
    presets = db.scalars(
        select(Preset).where(Preset.user_id == user.id).order_by(Preset.created_at)
    )
    convs = list(
        db.scalars(
            select(Conversation)
            .where(Conversation.user_id == user.id)
            .order_by(Conversation.created_at)
        )
    )
    msgs: dict[str, list[dict[str, Any]]] = {c.id: [] for c in convs}
    for m in db.scalars(select(Message).where(Message.user_id == user.id).order_by(Message.seq)):
        msgs.setdefault(m.conversation_id, []).append(
            {
                "id": m.id,
                "parent_id": m.parent_id,
                "seq": m.seq,
                "role": m.role,
                "content": m.content,
                "model": m.model,
                "mode": m.mode,
                "reasoning": m.reasoning,
                "check": m.check,
                "status": m.status,
                "cost_usd": m.cost_usd,
                "attachments": m.attachments or [],
                "sources": m.sources or [],
                "created_at": _iso(m.created_at),
            }
        )
    kbs = list(
        db.scalars(
            select(KnowledgeBase)
            .where(KnowledgeBase.user_id == user.id)
            .order_by(KnowledgeBase.created_at)
        )
    )
    docs = list(
        db.scalars(
            select(Document).where(Document.user_id == user.id).order_by(Document.created_at)
        )
    )
    memories = db.scalars(
        select(Memory).where(Memory.user_id == user.id).order_by(Memory.created_at)
    )
    skills = db.scalars(select(Skill).where(Skill.user_id == user.id).order_by(Skill.name))
    entities = db.scalars(
        select(GraphEntity).where(GraphEntity.user_id == user.id).order_by(GraphEntity.name)
    )
    relations = db.scalars(
        select(GraphRelation)
        .where(GraphRelation.user_id == user.id)
        .order_by(GraphRelation.created_at)
    )
    links = db.scalars(
        select(ShareLink).where(ShareLink.user_id == user.id).order_by(ShareLink.created_at)
    )
    audit = db.scalars(select(AuditLog).where(AuditLog.user_id == user.id).order_by(AuditLog.id))
    return {
        "format": EXPORT_FORMAT,
        "version": EXPORT_VERSION,
        "exported_at": datetime.now(UTC).isoformat(),
        "user": {
            "id": user.id,
            "username": user.username,
            "role": user.role,
            "created_at": _iso(user.created_at),
            "totp_enabled": totp_enabled(user),
            "memory_enabled": bool((user.preferences or {}).get("memory.enabled", True)),
            "preferences": dict(user.preferences or {}),
        },
        "presets": [
            {
                "id": p.id,
                "name": p.name,
                "system_prompt": p.system_prompt,
                "model": p.model,
                "mode": p.mode,
                "tools": p.tools,
                "knowledge": p.knowledge,
                "created_at": _iso(p.created_at),
                "updated_at": _iso(p.updated_at),
            }
            for p in presets
        ],
        "conversations": [
            {
                "id": c.id,
                "title": c.title,
                "model": c.model,
                "mode": c.mode,
                "preset_id": c.preset_id,
                "total_cost_usd": c.total_cost_usd,
                "created_at": _iso(c.created_at),
                "updated_at": _iso(c.updated_at),
                "temporary": bool(c.temporary),
                "forked_from": c.forked_from,
                # Messages form a tree (edits and retries); leaf_id ends the branch shown.
                "leaf_id": c.leaf_id,
                "summary": c.summary,
                "summary_upto_id": c.summary_upto_id,
                "messages": msgs.get(c.id, []),
            }
            for c in convs
        ],
        "knowledge_bases": [
            {
                "id": k.id,
                "name": k.name,
                "description": k.description,
                "created_at": _iso(k.created_at),
            }
            for k in kbs
        ],
        # Extracted text is included; original files are not (download them in the app).
        "documents": [
            {
                "id": d.id,
                "name": d.name,
                "kind": d.kind,
                "knowledge_base_id": d.knowledge_base_id,
                "conversation_id": d.conversation_id,
                "size_bytes": d.size_bytes,
                "sha256": d.sha256,
                "status": d.status,
                "created_at": _iso(d.created_at),
                "text": "\n\n".join(
                    db.scalars(
                        select(Chunk.text).where(Chunk.document_id == d.id).order_by(Chunk.ord)
                    )
                ),
            }
            for d in docs
        ],
        "memories": [
            {
                "id": m.id,
                "content": m.content,
                "status": m.status,
                "source": m.source,
                "flagged": m.flagged,
                "conversation_id": m.conversation_id,
                "created_at": _iso(m.created_at),
                "updated_at": _iso(m.updated_at),
            }
            for m in memories
        ],
        "knowledge_graph": {
            "entities": [
                {
                    "id": e.id,
                    "name": e.name,
                    "kind": e.kind,
                    "description": e.description,
                    "status": e.status,
                    "source": e.source,
                    "created_at": _iso(e.created_at),
                }
                for e in entities
            ],
            "relations": [
                {
                    "id": r.id,
                    "subject_id": r.subject_id,
                    "predicate": r.predicate,
                    "object_id": r.object_id,
                    "value": r.value,
                    "happened_at": _iso(r.happened_at) if r.happened_at else None,
                    "status": r.status,
                    "source": r.source,
                    "conversation_id": r.conversation_id,
                    "created_at": _iso(r.created_at),
                }
                for r in relations
            ],
        },
        "skills": [
            {
                "name": s.name,
                "description": s.description,
                "instructions": s.instructions,
                "enabled": s.enabled,
                "created_at": _iso(s.created_at),
                "updated_at": _iso(s.updated_at),
            }
            for s in skills
        ],
        # The links' secrets are not stored, so they can't be exported.
        "share_links": [
            {
                "chat_id": link.conversation_id,
                "title": link.title,
                "scope": link.scope,
                "created_at": _iso(link.created_at),
                "expires_at": _iso(link.expires_at),
                "revoked": link.revoked_at is not None,
                "views": link.views,
            }
            for link in links
        ],
        "audit_log": [
            {"action": a.action, "detail": a.detail, "created_at": _iso(a.created_at)}
            for a in audit
        ],
    }


def delete_user(db: Session, settings: Settings, user: User) -> None:
    """Erase a user and everything that belongs to them.

    Database rows go through ON DELETE CASCADE (sessions, presets, conversations,
    messages and their search index, invites they created, MFA challenges). The user's
    own audit entries are deleted too; the caller records an anonymous tombstone.
    The Agent SDK's on-disk transcripts are removed as well.
    """
    uid = user.id
    db.execute(delete(AuditLog).where(AuditLog.user_id == uid))
    db.delete(user)
    db.commit()
    purge_user(settings.claude_home, settings.claude_cwd, uid)
    # Uploaded files (rows went by cascade above).
    uploads = (settings.uploads_dir / uid).resolve()
    if uploads.parent == settings.uploads_dir and uploads.is_dir():
        shutil.rmtree(uploads, ignore_errors=True)


def issue_setup_token(settings: Settings) -> str:
    """Setup code for creating the owner while no user exists (logged once)."""
    if settings.setup_token:
        return settings.setup_token.get_secret_value()
    token = secrets.token_urlsafe(18)
    # Phrased without "token:" so the log redaction filter leaves it readable.
    log.warning("FIRST-RUN SETUP CODE (needed to create the owner account) >>> %s", token)
    return token
