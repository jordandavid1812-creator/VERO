"""Connections: every integration that holds a credential, in one place.

Each one has its own credential (Google: the scopes the person ticked; Notion: one
integration token per source; Telegram: one paired account; a connection (MCP): its own
OAuth sign-in), an expiry and a last-used time. When the expiry passes, the credential is
refused at the point of use until the person connects again; reconnecting renews it, a
background token refresh never does. Revoking removes the credential at once (and, for
Google, revokes it at Google too).

Operator-level keys (the model API key, search and embedding keys, the Telegram bot token)
live in the server's environment, not here: they are changed by the operator, not in the app.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from vero.config import Settings
from vero.models import ConnectedAccount, McpCredential, SyncSource, TelegramLink, utcnow

TOUCH_EVERY = timedelta(minutes=1)  # last-used is written at most this often


class ConnectionExpiredError(Exception):
    """The credential is past its expiry: connect again."""


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def new_expiry(settings: Settings, now: datetime | None = None) -> datetime | None:
    if settings.connection_max_days <= 0:
        return None
    return (now or utcnow()) + timedelta(days=settings.connection_max_days)


def expiry_of(row: Any, settings: Settings) -> datetime | None:
    """When this credential stops working. Rows from before expiries existed count from
    when they were made."""
    if getattr(row, "expires_at", None) is not None:
        return _aware(row.expires_at)
    if settings.connection_max_days <= 0:
        return None
    since = _aware(getattr(row, "created_at", None) or getattr(row, "updated_at", None))
    return since + timedelta(days=settings.connection_max_days) if since else None


def is_expired(row: Any, settings: Settings, now: datetime | None = None) -> bool:
    end = expiry_of(row, settings)
    return end is not None and end <= (now or utcnow())


def check(row: Any, settings: Settings, what: str) -> None:
    """Refuse an expired credential; note that it was used (call inside a session that
    commits)."""
    now = utcnow()
    if is_expired(row, settings, now):
        raise ConnectionExpiredError(
            f"Access to {what} expired. Connect it again in Settings → Connections."
        )
    last = _aware(getattr(row, "last_used_at", None))
    if last is None or now - last >= TOUCH_EVERY:
        row.last_used_at = now


@dataclass
class Connection:
    kind: str  # google | notion | telegram | mcp
    id: str
    name: str
    scopes: list[str]
    created_at: datetime | None
    last_used_at: datetime | None
    expires_at: datetime | None
    status: str  # active | expired | revoked
    owner_only: bool = False


GOOGLE_SCOPES = {
    "email": "Gmail: read, search and save drafts; send only after you approve",
    "calendar": "Calendar: read and create events (creating asks you)",
    "drive": "Drive: read files in the folder you pick",
}


def list_for(
    db: Session, settings: Settings, user_id: str, *, owner: bool, mcp_scopes: dict[str, str]
) -> list[Connection]:
    """This person's connections; for the owner also the server's connection sign-ins."""
    from vero.integrations.google import services_of

    now = utcnow()
    out: list[Connection] = []

    def status(row: Any) -> str:
        return "expired" if is_expired(row, settings, now) else "active"

    for acc in db.scalars(select(ConnectedAccount).where(ConnectedAccount.user_id == user_id)):
        if not acc.tokens:
            continue
        out.append(
            Connection(
                kind="google",
                id=acc.id,
                name=f"Google ({acc.email})" if acc.email else "Google",
                scopes=[GOOGLE_SCOPES.get(s, s) for s in services_of(list(acc.scopes or []))],
                created_at=_aware(acc.created_at),
                last_used_at=_aware(acc.last_used_at),
                expires_at=expiry_of(acc, settings),
                status=status(acc),
            )
        )
    for src in db.scalars(
        select(SyncSource).where(SyncSource.user_id == user_id, SyncSource.kind == "notion")
    ):
        out.append(
            Connection(
                kind="notion",
                id=src.id,
                name=f"Notion: {src.name}",
                scopes=["Read the pages shared with this integration (read-only copy)"],
                created_at=_aware(src.created_at),
                last_used_at=_aware(src.last_used_at),
                expires_at=expiry_of(src, settings),
                status="revoked" if not src.secret else status(src),
            )
        )
    link = db.scalar(select(TelegramLink).where(TelegramLink.user_id == user_id))
    if link is not None:
        out.append(
            Connection(
                kind="telegram",
                id=link.id,
                name=f"Telegram (@{link.username})" if link.username else "Telegram",
                scopes=["Chat with Vero; approve notes and to-dos with a button"],
                created_at=_aware(link.created_at),
                last_used_at=_aware(link.last_used_at),
                expires_at=expiry_of(link, settings),
                status=status(link),
            )
        )
    if owner:
        for cred in db.scalars(select(McpCredential)):
            if not cred.tokens:
                continue
            scope = mcp_scopes.get(cred.server)
            out.append(
                Connection(
                    kind="mcp",
                    id=cred.server,
                    name=f"Connection: {cred.server}",
                    scopes=scope.split() if scope else ["What the connection's sign-in granted"],
                    created_at=None,
                    last_used_at=_aware(cred.last_used_at),
                    expires_at=expiry_of(cred, settings),
                    status=status(cred),
                    owner_only=True,
                )
            )
    return out
