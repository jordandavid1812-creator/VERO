"""Email (Gmail) and calendar (Google Calendar) tools.

Reading is "safe" (it only calls the user's own Google account at fixed addresses, so nothing
can be carried out through it) but marks the turn as holding outside content: mail and
invites are written by other people. Drafting is a "write". Sending mail and creating events are
`always_ask`: the user approves each one, seeing the exact message or event, in every mode
(Trusted included), and a scheduled run can only queue them for approval.
"""

from __future__ import annotations

import base64
import re
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from typing import Any

from pydantic import Field, field_validator, model_validator

from vero.agent.tools.base import ToolArgs, ToolContext, ToolError, ToolSpec
from vero.integrations.google import CALENDAR, GMAIL, Google, GoogleError
from vero.security.crypto import load_secret_box

_EMAIL = re.compile(r"^[^@\s<>,;\"]{1,64}@[A-Za-z0-9.-]{1,253}\.[A-Za-z]{2,63}$")
_ID = r"^[A-Za-z0-9_-]{6,128}$"
BODY_MAX = 20_000
LIST_MAX = 20


def _google(ctx: ToolContext) -> Google:
    return Google(
        ctx.db, ctx.settings, load_secret_box(ctx.settings), ctx.user_id,
        transport=ctx.google_transport,
    )  # fmt: skip


async def _call(ctx: ToolContext, need: str, method: str, url: str, **kw: Any) -> dict[str, Any]:
    try:
        return await _google(ctx).call(need, method, url, **kw)
    except GoogleError as exc:
        raise ToolError(str(exc)) from exc


def _one_line(v: str) -> str:
    if "\r" in v or "\n" in v:
        raise ValueError("must be one line")
    return v


class Addresses(ToolArgs):
    to: list[str] = Field(min_length=1, max_length=20, description="Recipient addresses")
    cc: list[str] = Field(default_factory=list, max_length=20)
    subject: str = Field(min_length=1, max_length=300)
    body: str = Field(min_length=1, max_length=BODY_MAX, description="Plain text")

    @field_validator("to", "cc")
    @classmethod
    def _emails(cls, v: list[str]) -> list[str]:
        for a in v:
            if not _EMAIL.match(a):
                raise ValueError(f"not an email address: {a[:80]}")
        return v

    @field_validator("subject")
    @classmethod
    def _subject(cls, v: str) -> str:
        return _one_line(v)


def _raw(a: Addresses) -> str:
    msg = EmailMessage()
    msg["To"] = ", ".join(a.to)
    if a.cc:
        msg["Cc"] = ", ".join(a.cc)
    msg["Subject"] = a.subject
    msg.set_content(a.body)
    return base64.urlsafe_b64encode(msg.as_bytes()).decode()


# -- email ------------------------------------------------------------------------------------
class SearchArgs(ToolArgs):
    query: str = Field(
        min_length=1, max_length=300, description='Gmail search, e.g. "from:ada newer_than:7d"'
    )
    count: int = Field(default=10, ge=1, le=LIST_MAX)


def _headers(msg: dict[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for h in (msg.get("payload") or {}).get("headers") or []:
        name = str(h.get("name", "")).lower()
        if name in ("from", "to", "cc", "subject", "date"):
            out[name] = str(h.get("value", ""))[:300]
    return out


async def _search(ctx: ToolContext, a: SearchArgs) -> str:
    found = await _call(
        ctx, "email", "GET", f"{GMAIL}/messages", params={"q": a.query, "maxResults": a.count}
    )
    ids = [m["id"] for m in found.get("messages") or [] if isinstance(m.get("id"), str)]
    if not ids:
        return "No messages found."
    lines = []
    for mid in ids[: a.count]:
        m = await _call(
            ctx, "email", "GET", f"{GMAIL}/messages/{mid}",
            params={"format": "metadata", "metadataHeaders": ["From", "Subject", "Date"]},
        )  # fmt: skip
        h = _headers(m)
        snippet = str(m.get("snippet") or "")[:200]
        lines.append(
            f"- id {mid} | {h.get('date', '')} | from {h.get('from', '')} | "
            f"{h.get('subject', '(no subject)')}\n  {snippet}"
        )
    return "\n".join(lines)


class ReadArgs(ToolArgs):
    id: str = Field(pattern=_ID, description="Message id from email_search")


def _text_of(part: dict[str, Any]) -> str:
    mime = part.get("mimeType", "")
    data = (part.get("body") or {}).get("data")
    if mime == "text/plain" and data:
        return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode(errors="replace")
    for p in part.get("parts") or []:
        text = _text_of(p)
        if text:
            return text
    if mime == "text/html" and data:
        from vero.net.html_text import html_to_text

        raw = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode(errors="replace")
        return html_to_text(raw)[1]
    return ""


async def _read(ctx: ToolContext, a: ReadArgs) -> str:
    m = await _call(ctx, "email", "GET", f"{GMAIL}/messages/{a.id}", params={"format": "full"})
    h = _headers(m)
    body = _text_of(m.get("payload") or {}) or str(m.get("snippet") or "")
    clipped = len(body) > BODY_MAX
    head = "\n".join(f"{k.title()}: {v}" for k, v in h.items())
    return f"{head}\n\n{body[:BODY_MAX]}" + ("\n[truncated]" if clipped else "")


async def _draft(ctx: ToolContext, a: Addresses) -> str:
    d = await _call(ctx, "email", "POST", f"{GMAIL}/drafts", json={"message": {"raw": _raw(a)}})
    return f"Draft saved in Gmail (id {d.get('id', '?')}). Nothing was sent."


async def _send(ctx: ToolContext, a: Addresses) -> str:
    m = await _call(ctx, "email", "POST", f"{GMAIL}/messages/send", json={"raw": _raw(a)})
    return f"Sent to {', '.join(a.to)} (message id {m.get('id', '?')})."


# -- calendar ---------------------------------------------------------------------------------
class ListArgs(ToolArgs):
    days: int = Field(default=7, ge=1, le=60, description="How many days ahead")
    start: str | None = Field(default=None, max_length=10, description="YYYY-MM-DD, default today")


def _when(ev: dict[str, Any], key: str) -> str:
    v = ev.get(key) or {}
    return str(v.get("dateTime") or v.get("date") or "")


async def _list(ctx: ToolContext, a: ListArgs) -> str:
    if a.start:
        try:
            begin = datetime.fromisoformat(a.start).replace(tzinfo=UTC)
        except ValueError:
            raise ToolError("start must be YYYY-MM-DD") from None
    else:
        begin = datetime.now(UTC)
    got = await _call(
        ctx, "calendar", "GET", f"{CALENDAR}/events",
        params={
            "timeMin": begin.isoformat(), "timeMax": (begin + timedelta(days=a.days)).isoformat(),
            "singleEvents": "true", "orderBy": "startTime", "maxResults": 50,
        },
    )  # fmt: skip
    items = got.get("items") or []
    if not items:
        return "No events."
    lines = []
    for ev in items:
        where = f" @ {str(ev['location'])[:120]}" if ev.get("location") else ""
        lines.append(
            f"- {_when(ev, 'start')} to {_when(ev, 'end')}: "
            f"{str(ev.get('summary') or '(no title)')[:200]}{where}"
        )
    return "\n".join(lines)


class EventArgs(ToolArgs):
    title: str = Field(min_length=1, max_length=300)
    start: datetime = Field(description="ISO date-time with offset, e.g. 2026-12-09T15:00:00+01:00")
    end: datetime
    timezone: str | None = Field(default=None, max_length=64, description="IANA zone")
    location: str | None = Field(default=None, max_length=300)
    description: str | None = Field(default=None, max_length=5000)
    attendees: list[str] = Field(
        default_factory=list, max_length=20, description="Invited by email when created"
    )

    @field_validator("attendees")
    @classmethod
    def _emails(cls, v: list[str]) -> list[str]:
        for a in v:
            if not _EMAIL.match(a):
                raise ValueError(f"not an email address: {a[:80]}")
        return v

    @field_validator("title", "location")
    @classmethod
    def _line(cls, v: str | None) -> str | None:
        return _one_line(v) if v is not None else v

    @field_validator("start", "end")
    @classmethod
    def _zoned(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            raise ValueError("give a time zone offset, e.g. +01:00")
        return v

    @model_validator(mode="after")
    def _order(self) -> EventArgs:
        if self.end <= self.start:
            raise ValueError("the event must end after it starts")
        return self


async def _create(ctx: ToolContext, a: EventArgs) -> str:
    if a.start.tzinfo is None or a.end.tzinfo is None:
        raise ToolError("Give start and end with a time zone offset.")
    if a.end <= a.start:
        raise ToolError("The event must end after it starts.")
    body: dict[str, Any] = {
        "summary": a.title,
        "start": {"dateTime": a.start.isoformat()},
        "end": {"dateTime": a.end.isoformat()},
    }
    if a.timezone:
        body["start"]["timeZone"] = body["end"]["timeZone"] = a.timezone
    if a.location:
        body["location"] = a.location
    if a.description:
        body["description"] = a.description
    if a.attendees:
        body["attendees"] = [{"email": e} for e in a.attendees]
    await _call(
        ctx, "calendar", "POST", f"{CALENDAR}/events",
        params={"sendUpdates": "all" if a.attendees else "none"}, json=body,
    )  # fmt: skip
    invited = f" Invitations sent to {', '.join(a.attendees)}." if a.attendees else ""
    return f"Event created: {a.title} ({a.start.isoformat()}).{invited}"


EMAIL_SEARCH = ToolSpec(
    "email_search", "Search the user's Gmail. Returns ids, senders, subjects and snippets.",
    SearchArgs, "safe", _search, external_content=True,
)  # fmt: skip
EMAIL_READ = ToolSpec(
    "email_read", "Read one email by id (from email_search).",
    ReadArgs, "safe", _read, external_content=True,
)  # fmt: skip
EMAIL_DRAFT = ToolSpec(
    "email_draft", "Save an email as a Gmail draft (does not send).", Addresses, "write", _draft,
)  # fmt: skip
EMAIL_SEND = ToolSpec(
    "email_send", "Send an email from the user's Gmail. The user approves every send.",
    Addresses, "write", _send, always_ask=True,
)  # fmt: skip
CALENDAR_LIST = ToolSpec(
    "calendar_list", "List events on the user's main Google Calendar.",
    ListArgs, "safe", _list, external_content=True,
)  # fmt: skip
CALENDAR_CREATE = ToolSpec(
    "calendar_create",
    "Create an event on the user's main Google Calendar (invites attendees by email). "
    "The user approves every event.",
    EventArgs, "write", _create, always_ask=True,
)  # fmt: skip


def account_tools(db: Any, user_id: str) -> dict[str, ToolSpec]:
    """The email and calendar tools this user's connected Google account allows."""
    from vero.integrations.google import get_account, services_of

    with db.session() as s:
        account = get_account(s, user_id)
        scopes = list(account.scopes or []) if account is not None else []
    return {t.name: t for svc in services_of(scopes) for t in BY_SERVICE.get(svc, ())}


BY_SERVICE = {
    "email": (EMAIL_SEARCH, EMAIL_READ, EMAIL_DRAFT, EMAIL_SEND),
    "calendar": (CALENDAR_LIST, CALENDAR_CREATE),
}
NAMES = {t.name for group in BY_SERVICE.values() for t in group}
