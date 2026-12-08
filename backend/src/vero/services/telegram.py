"""Chat with Vero from Telegram.

Security:
- Webhook calls must carry the secret Telegram was given (X-Telegram-Bot-Api-Secret-Token),
  compared in constant time; anything else is refused before the body is read.
- Pairing: the signed-in user asks for a one-time code (8 characters, 10 minutes, stored as a
  SHA-256 hash) and sends it to the bot. Wrong codes are rate-limited per Telegram account and
  overall. Only private chats are used; groups are ignored.
- Messages from Telegram accounts that aren't paired are ignored: no reply, no model call.
- A Telegram turn runs like a scheduled run (agent/runtime.py, unattended): reading tools
  work, anything else is queued as a PendingAction. Only a short list of Vero-internal writes
  (adding or updating notes and to-dos) may be approved with a Telegram button; everything
  that sends, deletes, books, pays, runs code, uses a connection, or follows outside content
  must be confirmed in the web app. Button presses are re-checked: the presser must be the
  paired account, the action must be theirs and still pending, and its tool must be on the list.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import logging
import re
import secrets
from collections import deque
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import httpx
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from vero.agent.runtime import Unattended, summarize_input, urls_in
from vero.config import Settings
from vero.db import Database
from vero.integrations.telegram import TelegramBot, TelegramError
from vero.models import (
    Conversation,
    PendingAction,
    TelegramLink,
    TelegramPairing,
    User,
)
from vero.security.ratelimit import RateLimiter
from vero.services import connectors
from vero.services.audit import audit

if TYPE_CHECKING:
    from vero.services.chat import ChatService

log = logging.getLogger("vero.telegram")

CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I
CODE_LENGTH = 8
CODE_TTL = timedelta(minutes=10)
SECRET_SHAPE = re.compile(r"^[A-Za-z0-9_-]{32,256}$")
PAIR_COMMAND = re.compile(r"^/(?:start|pair)(?:@\w+)?\s+([A-Za-z0-9]{6,12})\s*$")
CALLBACK = re.compile(r"^(ok|no):([0-9a-f]{32})$")
# Writes that only touch Vero's own notes and to-dos: the only ones a button may approve.
BUTTON_TOOLS = frozenset({"notes_create", "notes_update", "todo_add", "todo_complete"})
TURN_TIMEOUT = 300.0
MAX_MESSAGE = 4000
QUEUED_MESSAGE = (
    "Not done yet: the user is chatting from Telegram, so this was saved for them to approve. "
    "Tell them briefly what is waiting for their approval."
)
BAD_CODE = "That code isn't valid. Get a new one in Vero: Settings → Connected accounts."
WEB_ONLY = "Confirm or deny this in the Vero web app (Scheduled tasks → Waiting for approval)."


def configured(settings: Settings) -> bool:
    token, secret = settings.telegram_bot_token, settings.telegram_webhook_secret
    return bool(
        token
        and token.get_secret_value()
        and secret
        and SECRET_SHAPE.match(secret.get_secret_value())
    )


def _hash(code: str) -> str:
    return hashlib.sha256(code.strip().upper().encode()).hexdigest()


def get_link(db: Session, user_id: str) -> TelegramLink | None:
    return db.scalar(select(TelegramLink).where(TelegramLink.user_id == user_id))


def new_code(db: Session, user: User) -> tuple[str, datetime]:
    """A fresh one-time code (any earlier code for this user stops working)."""
    db.execute(delete(TelegramPairing).where(TelegramPairing.user_id == user.id))
    code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
    expires = datetime.now(UTC) + CODE_TTL
    db.add(TelegramPairing(id=_hash(code), user_id=user.id, expires_at=expires))
    audit(db, user.id, "telegram.code_created")
    return code, expires


def unpair(db: Session, user_id: str) -> bool:
    link = get_link(db, user_id)
    db.execute(delete(TelegramPairing).where(TelegramPairing.user_id == user_id))
    if link is None:
        return False
    db.delete(link)
    audit(db, user_id, "telegram.unpaired")
    return True


def button_ok(a: PendingAction) -> bool:
    """May this action be approved with a Telegram button (rather than in the web app)?"""
    return a.tool in BUTTON_TOOLS and a.risk == "write" and not a.tainted


def describe(a: PendingAction) -> str:
    return f"Approval needed: {a.tool}\n{summarize_input(a.input, 600)}"


class TelegramService:
    def __init__(
        self,
        db: Database,
        settings: Settings,
        chat: ChatService,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.db, self.settings, self.chat = db, settings, chat
        self.transport = transport  # tests
        self.inline = False  # tests: handle each update within the webhook request
        self._seen: deque[int] = deque(maxlen=2000)  # update ids already handled
        self._pair_tries = RateLimiter(5, 600)  # wrong codes per Telegram account
        self._pair_all = RateLimiter(50, 600)  # wrong codes overall
        self._jobs: set[asyncio.Task[Any]] = set()

    # -- plumbing ---------------------------------------------------------------------------
    @property
    def available(self) -> bool:
        return configured(self.settings)

    def bot(self) -> TelegramBot:
        token = self.settings.telegram_bot_token
        assert token is not None
        return TelegramBot(token.get_secret_value(), self.transport)

    def verify(self, header: str | None) -> bool:
        secret = self.settings.telegram_webhook_secret
        if not self.available or secret is None or not header:
            return False
        return hmac.compare_digest(header.encode(), secret.get_secret_value().encode())

    async def accept(self, update: dict[str, Any]) -> bool:
        """Takes a verified update; handled in the background so Telegram gets its answer
        at once (Telegram sends an update again if it isn't answered). False if a repeat."""
        uid = update.get("update_id")
        if isinstance(uid, int):
            if uid in self._seen:
                return False
            self._seen.append(uid)
        if self.inline:
            await self._handle(update)
            return True
        job = asyncio.create_task(self._handle(update))
        self._jobs.add(job)
        job.add_done_callback(self._jobs.discard)
        return True

    async def wait_idle(self) -> None:
        while self._jobs:
            await asyncio.gather(*list(self._jobs), return_exceptions=True)

    async def _handle(self, update: dict[str, Any]) -> None:
        try:
            if isinstance(update.get("message"), dict):
                await self._message(update["message"])
            elif isinstance(update.get("callback_query"), dict):
                await self._callback(update["callback_query"])
        except TelegramError as exc:
            log.warning("telegram: %s", exc)
        except Exception:
            log.exception("telegram update failed")

    def _link_for(self, db: Session, telegram_user_id: str) -> TelegramLink | None:
        return db.scalar(
            select(TelegramLink).where(TelegramLink.telegram_user_id == telegram_user_id)
        )

    # -- messages ---------------------------------------------------------------------------
    async def _message(self, msg: dict[str, Any]) -> None:
        chat, sender = msg.get("chat") or {}, msg.get("from") or {}
        if chat.get("type") != "private" or sender.get("is_bot") or "id" not in sender:
            return  # groups, channels and bots are ignored
        tg_user, chat_id = str(sender["id"]), str(chat.get("id"))
        text = msg.get("text")
        if not isinstance(text, str) or not text.strip():
            return
        pair = PAIR_COMMAND.match(text.strip())
        expired = False
        with self.db.session() as db:
            link = self._link_for(db, tg_user)
            user_id = link.user_id if link else None
            linked_chat = link.chat_id if link else None
            if link is not None and not pair:
                try:
                    connectors.check(link, self.settings, "Telegram")
                    db.commit()
                except connectors.ConnectionExpiredError:
                    expired = True
        if expired and linked_chat == chat_id:
            await self.bot().send(
                chat_id, "This pairing has expired. Pair again from Settings in Vero."
            )
            return
        if pair:
            await self._pair(tg_user, chat_id, sender.get("username"), pair.group(1))
            return
        if user_id is None or linked_chat != chat_id:
            return  # not paired: ignored, no reply, no model call
        text = text.strip()
        if text in ("/new", "/start"):
            with self.db.session() as db:
                link = self._link_for(db, tg_user)
                if link is not None:
                    link.conversation_id = None
                    db.commit()
            await self.bot().send(chat_id, "Started a new chat.")
            return
        if text == "/help":
            await self.bot().send(
                chat_id,
                "Write to me as in the web app. I can read and look things up; anything that "
                "would act waits for your approval. /new starts a new chat.",
            )
            return
        await self._turn(user_id, tg_user, chat_id, text[:MAX_MESSAGE])

    async def _pair(self, tg_user: str, chat_id: str, username: Any, code: str) -> None:
        key = f"tg:{tg_user}"
        if self._pair_tries.retry_after(key) or self._pair_all.retry_after("all"):
            return  # too many wrong codes: ignored
        now = datetime.now(UTC)
        reply: str
        with self.db.session() as db:
            row = db.get(TelegramPairing, _hash(code))
            expires = row.expires_at if row else None
            if expires is not None and expires.tzinfo is None:
                expires = expires.replace(tzinfo=UTC)
            if row is None or expires is None or expires < now:
                self._pair_tries.hit(key)
                self._pair_all.hit("all")
                if row is not None:
                    db.delete(row)
                    db.commit()
                reply = BAD_CODE
            elif (other := self._link_for(db, tg_user)) and other.user_id != row.user_id:
                db.delete(row)
                db.commit()
                reply = "This Telegram account is already paired with another Vero user."
            else:
                user_id = row.user_id
                db.delete(row)
                old = get_link(db, user_id)
                if old is not None:
                    db.delete(old)
                    db.flush()
                name = str(username)[:64] if isinstance(username, str) else None
                db.add(TelegramLink(
                    user_id=user_id, telegram_user_id=tg_user, chat_id=chat_id, username=name,
                    expires_at=connectors.new_expiry(self.settings),
                ))  # fmt: skip
                audit(db, user_id, "telegram.paired", username=name)
                db.commit()
                reply = (
                    "Paired with Vero. Write to me here; anything that would act waits for your "
                    "approval. /new starts a new chat, /help explains."
                )
        await self.bot().send(chat_id, reply)

    def _conversation(self, db: Session, link: TelegramLink) -> str:
        conv = db.get(Conversation, link.conversation_id) if link.conversation_id else None
        if conv is None or conv.user_id != link.user_id:
            conv = Conversation(
                user_id=link.user_id,
                model=self.settings.default_model,
                title=f"Telegram {datetime.now(UTC):%d %b %Y}",
                title_generated=True,
            )
            db.add(conv)
            db.flush()
            link.conversation_id = conv.id
        return conv.id

    async def _turn(self, user_id: str, tg_user: str, chat_id: str, text: str) -> None:
        from vero.services.chat import ConversationBusyError

        with self.db.session() as db:
            link = self._link_for(db, tg_user)
            if link is None:
                return
            cid = self._conversation(db, link)
            db.commit()
        unattended = Unattended(None, None, allowed_urls=urls_in(text))
        unattended.queued_message = QUEUED_MESSAGE
        parts: list[str] = []
        error: str | None = None
        try:
            gen = await self.chat.run_turn(user_id, cid, text, None, unattended=unattended)

            async def consume() -> None:
                nonlocal error
                async for ev in gen:
                    if ev["event"] == "delta":
                        parts.append(ev["data"]["text"])
                    elif ev["event"] == "checked":
                        parts[:] = [ev["data"]["text"]]
                    elif ev["event"] == "error":
                        error = str(ev["data"].get("message") or "failed")

            await asyncio.wait_for(consume(), timeout=TURN_TIMEOUT)
        except ConversationBusyError:
            error = "I'm still working on your last message."
        except TimeoutError:
            error = "That took too long and was stopped."
        except Exception as exc:
            log.warning("telegram turn failed: %s", type(exc).__name__)
            error = "Something went wrong. Try again, or use the web app."
        bot = self.bot()
        reply = "".join(parts).strip()
        if reply:
            await bot.send(chat_id, reply)
        if error:
            await bot.send(chat_id, error)
        for aid in unattended.queued:
            await self._offer(bot, chat_id, aid)

    async def _offer(self, bot: TelegramBot, chat_id: str, action_id: str) -> None:
        with self.db.session() as db:
            a = db.get(PendingAction, action_id)
            if a is None or a.status != "pending":
                return
            text, ok = describe(a), button_ok(a)
        if ok:
            await bot.send(chat_id, text, [[
                {"text": "Approve", "callback_data": f"ok:{action_id}"},
                {"text": "Deny", "callback_data": f"no:{action_id}"},
            ]])  # fmt: skip
        else:
            await bot.send(chat_id, f"{text}\n\n{WEB_ONLY}")

    # -- button presses ---------------------------------------------------------------------
    async def _callback(self, cb: dict[str, Any]) -> None:
        from vero.services.tasks import TaskError, carry_out, deny_action

        cb_id = str(cb.get("id", ""))
        sender = cb.get("from") or {}
        message = cb.get("message") or {}
        chat_id = str((message.get("chat") or {}).get("id"))
        bot = self.bot()
        with self.db.session() as db:
            link = self._link_for(db, str(sender.get("id")))
            user_id = link.user_id if link and link.chat_id == chat_id else None
        m = CALLBACK.match(str(cb.get("data", "")))
        if user_id is None or m is None:
            await bot.answer(cb_id, "Not available.")
            return
        verb, aid = m.groups()
        with self.db.session() as db:
            a = db.get(PendingAction, aid)
            if a is None or a.user_id != user_id:
                await bot.answer(cb_id, "Not found.")
                return
            if a.status != "pending":
                await bot.answer(cb_id, "Already decided.")
                return
            allowed = button_ok(a)
            label = describe(a)
            if verb == "no":
                deny_action(db, user_id, aid)
                db.commit()
        if verb == "no":
            await bot.answer(cb_id, "Denied.")
            await self._edit(bot, chat_id, message, f"{label}\n\nDenied.")
            return
        if not allowed:  # never trust the button: re-checked here
            await bot.answer(cb_id, "Confirm this one in the Vero web app.")
            return
        try:
            done = await carry_out(self.chat, user_id, aid)
        except TaskError as exc:
            await bot.answer(cb_id, str(exc))
            return
        outcome = "Done." if done.status == "done" else f"Failed: {done.result or ''}"
        await bot.answer(cb_id, outcome[:190])
        await self._edit(bot, chat_id, message, f"{label}\n\nApproved. {outcome}")

    async def _edit(
        self, bot: TelegramBot, chat_id: str, message: dict[str, Any], text: str
    ) -> None:
        mid = message.get("message_id")
        if isinstance(mid, int):
            with contextlib.suppress(TelegramError):  # the note is a courtesy
                await bot.edit(chat_id, mid, text)
