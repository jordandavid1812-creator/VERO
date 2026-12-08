"""Notifications: tell the user that a task ran, a watcher saw something, or a reminder is due.

Every notification goes to the in-app list. It is also sent on the channels chosen for that
task or watcher (or the user's defaults): Web Push to their browsers, email to an address
they verified with a code, or the Telegram account they paired. During quiet hours those are
held and sent when the quiet hours end; the in-app list still gets it at once.

What is sent is written by Vero's own templates (a task's name, "3 actions wait for your
approval", a watcher's kind): never text from a web page, an email or the model, so an
outside page can't put a message (or a phishing link) on the user's phone. The details stay
in Vero, behind the login. Sending to the user's own verified channels is not an action on
their behalf, so it needs no approval; it can't reach anyone else.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import re
import secrets
import smtplib
import ssl
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, time, timedelta
from email.message import EmailMessage
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from vero.config import Settings
from vero.db import Database
from vero.models import (
    Notification,
    NotifySettings,
    PushSubscription,
    ScheduledTask,
    TelegramLink,
    Todo,
    Watcher,
)
from vero.net.ssrf import safe_transport
from vero.notify import webpush
from vero.security.redact import redact

log = logging.getLogger("vero.notify")

CHANNELS = ("push", "email", "telegram")
MAX_ATTEMPTS = 5
KEEP_DAYS = 30
CODE_MINUTES = 15
CODES_PER_HOUR = 5
EMAIL_RE = re.compile(r"^[^@\s\"<>,;]{1,64}@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$")
HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")

EmailSender = Callable[[str, str, str], Awaitable[None]]


class NotifyError(ValueError):
    """Shown to the user."""


def one_line(text: str, limit: int) -> str:
    return " ".join("".join(c if c.isprintable() else " " for c in text).split())[:limit]


def in_quiet_hours(s: NotifySettings, now: datetime) -> bool:
    if not s.quiet_start or not s.quiet_end or s.quiet_start == s.quiet_end:
        return False
    try:
        tz = ZoneInfo(s.timezone)
    except (ZoneInfoNotFoundError, ValueError):
        tz = ZoneInfo("UTC")
    local = now.astimezone(tz).time()
    start = time.fromisoformat(s.quiet_start)
    end = time.fromisoformat(s.quiet_end)
    return start <= local < end if start < end else (local >= start or local < end)


def _hash(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


def smtp_sender(settings: Settings) -> EmailSender | None:
    if not settings.smtp_host or not settings.smtp_from:
        return None

    def send_sync(to: str, subject: str, body: str) -> None:
        msg = EmailMessage()
        msg["From"] = settings.smtp_from
        msg["To"] = to
        msg["Subject"] = subject
        msg.set_content(body)
        ctx = ssl.create_default_context()
        password = settings.smtp_password.get_secret_value() if settings.smtp_password else None
        host = settings.smtp_host or ""
        if settings.smtp_security == "ssl":
            with smtplib.SMTP_SSL(host, settings.smtp_port, context=ctx, timeout=20) as s:
                if settings.smtp_username and password:
                    s.login(settings.smtp_username, password)
                s.send_message(msg)
            return
        with smtplib.SMTP(host, settings.smtp_port, timeout=20) as s:
            if settings.smtp_security == "starttls":
                s.starttls(context=ctx)
            if settings.smtp_username and password:
                s.login(settings.smtp_username, password)
            s.send_message(msg)

    async def send(to: str, subject: str, body: str) -> None:
        try:
            await asyncio.to_thread(send_sync, to, subject, body)
        except (OSError, smtplib.SMTPException) as exc:
            raise NotifyError(f"Email not sent ({type(exc).__name__})") from None

    return send


class NotifyService:
    def __init__(
        self,
        db: Database,
        settings: Settings,
        telegram: Any = None,
        push_transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.db, self.settings, self.telegram = db, settings, telegram
        self.push_transport = push_transport  # tests; None: the SSRF-safe transport
        self.email_sender: EmailSender | None = smtp_sender(settings)
        self._vapid: webpush.Vapid | None = None
        self._wake = asyncio.Event()

    # -- what is available ----------------------------------------------------------------
    @property
    def vapid(self) -> webpush.Vapid:
        if self._vapid is None:
            subject = self.settings.vapid_subject or self.settings.public_origin
            if not subject.startswith(("mailto:", "https://")):
                subject = "mailto:vero@localhost"
            self._vapid = webpush.load_vapid(self.settings.data_dir / "vapid_private.pem", subject)
        return self._vapid

    def channels_available(self) -> list[str]:
        out = ["push"]
        if self.email_sender is not None:
            out.append("email")
        if self.telegram is not None and getattr(self.telegram, "available", False):
            out.append("telegram")
        return out

    def prefs(self, db: Session, user_id: str) -> NotifySettings:
        s = db.get(NotifySettings, user_id)
        if s is None:
            s = NotifySettings(
                user_id=user_id,
                channels=["push"],
                timezone="UTC",
                email_verified=False,
                code_attempts=0,
                codes_sent=0,
            )
            db.add(s)
            db.flush()
        return s

    # -- making one -------------------------------------------------------------------------
    def notify(
        self,
        db: Session,
        user_id: str,
        kind: str,
        title: str,
        body: str = "",
        link: str = "/",
        channels: list[str] | None = None,
    ) -> Notification:
        """Adds a notification (the caller commits) and wakes the sender."""
        s = self.prefs(db, user_id)
        wanted = s.channels if channels is None else channels
        pending = [c for c in dict.fromkeys(wanted) if c in self.channels_available()]
        if not link.startswith("/") or link.startswith("//"):
            link = "/"
        n = Notification(
            user_id=user_id,
            kind=kind,
            title=one_line(title, 200),
            body=one_line(body, 500),
            link=link[:200],
            pending=pending,
            delivered={},
            attempts=0,
        )
        db.add(n)
        db.flush()
        self._wake.set()
        return n

    def task_ran(self, db: Session, task: ScheduledTask, ok: bool, actions: int) -> None:
        if ok and actions:
            body = f"{actions} action{'s' if actions != 1 else ''} wait for your approval."
        elif ok:
            body = "The result is ready in Vero."
        else:
            body = "The run failed. Open Vero to see why."
        link = f"/?chat={task.conversation_id}" if task.conversation_id else "/?panel=tasks"
        self.notify(
            db, task.user_id, "task", f"{task.name}", body, link, channels=task.notify_channels
        )

    def watcher_saw(self, db: Session, w: Watcher, kind: str) -> None:
        body = {
            "changed": "The page changed.",
            "price": "The price dropped below your limit.",
            "keyword": f'"{one_line(w.keyword or "", 60)}" appeared on the page.',
            "paused": "Paused after checks failed.",
        }.get(kind, "Something changed.")
        self.notify(
            db, w.user_id, "watcher", w.name, body, "/?panel=watchers", channels=w.notify_channels
        )

    # -- email address --------------------------------------------------------------------
    async def start_email(self, user_id: str, address: str) -> None:
        address = address.strip()
        if not EMAIL_RE.fullmatch(address) or len(address) > 254:
            raise NotifyError("That doesn't look like an email address")
        if self.email_sender is None:
            raise NotifyError("Email isn't set up on this server")
        now = datetime.now(UTC)
        code = f"{secrets.randbelow(1_000_000):06d}"
        with self.db.session() as db:
            s = self.prefs(db, user_id)
            window = s.codes_window
            if window is None or now - _aware(window) > timedelta(hours=1):
                s.codes_window, s.codes_sent = now, 0
            if s.codes_sent >= CODES_PER_HOUR:
                raise NotifyError("Too many codes sent; try again in an hour")
            s.codes_sent += 1
            s.email, s.email_verified = address, False
            s.code_hash = _hash(code)
            s.code_expires_at = now + timedelta(minutes=CODE_MINUTES)
            s.code_attempts = 0
            db.commit()
        await self.email_sender(
            address,
            "Your Vero confirmation code",
            f"Your code is {code}. It works for {CODE_MINUTES} minutes.\n\n"
            "If you didn't ask for it, ignore this email.",
        )

    def verify_email(self, db: Session, user_id: str, code: str) -> None:
        s = self.prefs(db, user_id)
        now = datetime.now(UTC)
        if not s.code_hash or not s.code_expires_at or now > _aware(s.code_expires_at):
            raise NotifyError("No code is waiting; send a new one")
        if s.code_attempts >= 5:
            raise NotifyError("Too many wrong codes; send a new one")
        s.code_attempts += 1
        if not hmac.compare_digest(s.code_hash, _hash(code.strip())):
            raise NotifyError("Wrong code")
        s.email_verified, s.code_hash, s.code_expires_at = True, None, None

    # -- sending ----------------------------------------------------------------------------
    async def _push(self, db: Session, n: Notification) -> None:
        subs = list(
            db.scalars(select(PushSubscription).where(PushSubscription.user_id == n.user_id))
        )
        if not subs:
            raise NotifyError("No browser is subscribed")
        payload = {"title": n.title, "body": n.body, "url": n.link, "tag": n.id}
        sent = 0
        for sub in subs:
            try:
                await webpush.send(
                    self.vapid,
                    sub.endpoint,
                    sub.p256dh,
                    sub.auth,
                    payload,
                    self.push_transport or safe_transport(),
                )
                sent += 1
            except webpush.SubscriptionGone:
                db.delete(sub)
            except webpush.PushError as exc:
                log.warning("push failed: %s", redact(str(exc)))
        if not sent:
            raise NotifyError("No browser accepted it")

    async def _email(self, db: Session, n: Notification) -> None:
        s = self.prefs(db, n.user_id)
        if self.email_sender is None or not s.email or not s.email_verified:
            raise NotifyError("No verified email address")
        url = f"{self.settings.public_origin}{n.link}"
        text = f"{n.title}\n{n.body}\n\nOpen Vero: {url}\n"
        await self.email_sender(s.email, f"Vero: {n.title}", text)

    async def _telegram(self, db: Session, n: Notification) -> None:
        link = db.scalar(select(TelegramLink).where(TelegramLink.user_id == n.user_id))
        if link is None or self.telegram is None or not self.telegram.available:
            raise NotifyError("Telegram isn't paired")
        await self.telegram.bot().send(link.chat_id, f"🔔 {n.title}\n{n.body}")

    async def dispatch_once(self, now: datetime | None = None) -> int:
        """Sends what is waiting (outside quiet hours). Returns how many were sent."""
        now = now or datetime.now(UTC)
        sent = 0
        with self.db.session() as db:
            waiting = list(
                db.scalars(
                    select(Notification)
                    .where(Notification.attempts < MAX_ATTEMPTS)
                    .where(Notification.created_at > now - timedelta(days=3))
                    .order_by(Notification.created_at)
                    .limit(200)
                )
            )
            for n in waiting:
                if not n.pending:
                    continue
                if in_quiet_hours(self.prefs(db, n.user_id), now):
                    n.delivered = {**n.delivered, **{c: "held (quiet hours)" for c in n.pending}}
                    continue
                left: list[str] = []
                senders = {"push": self._push, "email": self._email, "telegram": self._telegram}
                done = dict(n.delivered)
                for ch in n.pending:
                    send = senders[ch]
                    try:
                        await send(db, n)
                        done[ch] = "sent"
                        sent += 1
                    except Exception as exc:  # one channel failing must not stop the others
                        done[ch] = f"failed: {redact(str(exc))[:120]}"
                        left.append(ch)
                n.attempts += 1
                n.delivered = done
                n.pending = left if n.attempts < MAX_ATTEMPTS else []
            db.commit()
        return sent

    def reminders_once(self, now: datetime | None = None) -> int:
        now = now or datetime.now(UTC)
        with self.db.session() as db:
            due = list(
                db.scalars(
                    select(Todo).where(
                        Todo.done.is_(False),
                        Todo.remind_at.is_not(None),
                        Todo.remind_at <= now,
                        Todo.reminded_at.is_(None),
                    )
                )
            )
            for t in due:
                t.reminded_at = now
                late = now - _aware(t.remind_at or now) > timedelta(days=1)
                self.notify(
                    db,
                    t.user_id,
                    "reminder",
                    f"Reminder: {t.title}",
                    "This was due a while ago." if late else "",
                    "/",
                )
            # The in-app list keeps a month.
            for old in db.scalars(
                select(Notification).where(
                    Notification.created_at < now - timedelta(days=KEEP_DAYS)
                )
            ):
                db.delete(old)
            db.commit()
            return len(due)

    async def loop(self) -> None:
        while True:
            try:
                self.reminders_once()
                await self.dispatch_once()
            except Exception:
                log.exception("notification round failed")
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=30)
                await asyncio.sleep(1)  # let the commit that woke us land
            except TimeoutError:
                pass


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def valid_hhmm(value: str | None) -> str | None:
    if value in (None, ""):
        return None
    if not HHMM.fullmatch(value or ""):
        raise NotifyError("Use a time like 22:00")
    return value
