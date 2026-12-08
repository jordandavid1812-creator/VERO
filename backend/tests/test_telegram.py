"""Telegram: the webhook secret is checked, unpaired accounts are ignored, pairing codes are
one-use, a Telegram turn can only read, and buttons approve only Vero-internal writes."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select

from tests.conftest import BASE, login, make_user
from vero.config import Settings
from vero.integrations.telegram import TelegramBot, TelegramError, chunks
from vero.models import Conversation, Note, PendingAction, TelegramLink, TelegramPairing
from vero.security.redact import redact

TOKEN = "123456789:" + "A" * 35
SECRET = "s3cret_" + "x" * 33
HEADER = "X-Telegram-Bot-Api-Secret-Token"


@pytest.fixture
def settings(settings: Settings) -> Settings:
    return settings.model_copy(
        update={
            "telegram_bot_token": SecretStr(TOKEN),
            "telegram_webhook_secret": SecretStr(SECRET),
            "telegram_bot_username": "vero_test_bot",
            "default_model": "fake:tools",  # so a Telegram message can call tools
        }
    )


class FakeTelegram:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def handler(self, req: httpx.Request) -> httpx.Response:
        assert req.url.host == "api.telegram.org" and req.url.path.startswith(f"/bot{TOKEN}/")
        method = req.url.path.rsplit("/", 1)[1]
        self.calls.append((method, json.loads(req.content)))
        return httpx.Response(200, json={"ok": True, "result": True})

    def sent(self) -> list[dict[str, Any]]:
        return [p for m, p in self.calls if m == "sendMessage"]

    def method(self, name: str) -> list[dict[str, Any]]:
        return [p for m, p in self.calls if m == name]


@pytest.fixture
def tg(app: FastAPI) -> FakeTelegram:
    fake = FakeTelegram()
    app.state.telegram.transport = httpx.MockTransport(fake.handler)
    app.state.telegram.inline = True
    return fake


_ids = iter(range(1, 10_000))


def _post(app: FastAPI, update: dict[str, Any], secret: str | None = SECRET) -> httpx.Response:
    # A bare client: no session cookie and no CSRF token, like Telegram.
    headers = {HEADER: secret} if secret is not None else {}
    with TestClient(app, base_url=BASE) as c:
        return c.post(
            "/api/telegram/webhook", json={"update_id": next(_ids), **update}, headers=headers
        )


def _msg(app: FastAPI, text: str, user: int = 111, chat_type: str = "private") -> httpx.Response:
    chat_id = user if chat_type == "private" else -99
    return _post(app, {"message": {
        "message_id": next(_ids), "text": text,
        "from": {"id": user, "is_bot": False, "username": f"user{user}"},
        "chat": {"id": chat_id, "type": chat_type},
    }})  # fmt: skip


def _press(app: FastAPI, data: str, user: int = 111) -> httpx.Response:
    return _post(app, {"callback_query": {
        "id": f"cb{next(_ids)}", "data": data, "from": {"id": user, "is_bot": False},
        "message": {"message_id": 77, "chat": {"id": user, "type": "private"}},
    }})  # fmt: skip


def _pair(app: FastAPI, client: TestClient, user: int = 111) -> None:
    code = client.post("/api/telegram/pair").json()["code"]
    assert _msg(app, f"/start {code}", user).status_code == 200


def _tool(name: str, **args: Any) -> str:
    return f"tool: {name} {json.dumps(args)}"


# -- the webhook ------------------------------------------------------------------------------
def test_webhook_secret_is_verified(app: FastAPI, tg: FakeTelegram) -> None:
    for bad in (None, "", "wrong", SECRET[:-1], SECRET + "x"):
        assert _post(app, {"message": {}}, secret=bad).status_code == 401, bad
    assert _post(app, {"message": {}}).status_code == 200  # no CSRF token needed, only the secret
    with TestClient(app, base_url=BASE) as c:
        assert c.get("/api/telegram/webhook").status_code == 405
        r = c.post("/api/telegram/webhook", content=b"x" * 1_000_001, headers={HEADER: SECRET})
        assert r.status_code == 413
        # Other API posts still need the CSRF token: the exemption is that one path only.
        assert c.post("/api/telegram/webhook/", headers={HEADER: SECRET}).status_code == 403
        assert c.post("/api/telegram/pair", headers={HEADER: SECRET}).status_code == 403
    assert tg.calls == []


def test_off_without_a_good_secret(app: FastAPI, settings: Settings) -> None:
    for secret in (None, "short", "has spaces in it but is long enough!!!!"):
        app.state.settings.telegram_webhook_secret = SecretStr(secret) if secret else None
        app.state.telegram.settings = app.state.settings
        assert _post(app, {"message": {}}, secret=secret or "x").status_code == 404


def test_repeated_updates_are_handled_once(
    app: FastAPI, owner: TestClient, tg: FakeTelegram
) -> None:
    _pair(app, owner)
    update = {"update_id": 5000, "message": {"message_id": 1, "text": "/help",
              "from": {"id": 111}, "chat": {"id": 111, "type": "private"}}}  # fmt: skip
    with TestClient(app, base_url=BASE) as c:
        for _ in range(3):
            assert (
                c.post("/api/telegram/webhook", json=update, headers={HEADER: SECRET}).status_code
                == 200
            )
    assert sum("/new starts" in p["text"] for p in tg.sent()) == 2  # pairing reply + one /help


# -- pairing ----------------------------------------------------------------------------------
def test_unpaired_accounts_are_ignored(app: FastAPI, owner: TestClient, tg: FakeTelegram) -> None:
    provider, _ = app.state.chat.registry.resolve("fake:tools")
    before = len(provider.requests)
    for text in ("hello", "/help", "/new", _tool("notes_create", title="x", content="y")):
        assert _msg(app, text, user=222).status_code == 200
    assert tg.calls == []  # no reply at all
    assert len(provider.requests) == before  # and no model call
    with app.state.db.session() as db:
        assert db.scalars(select(Conversation)).all() == []
        assert db.scalars(select(Note)).all() == []
    # A pairing code sent in a group is ignored too.
    code = owner.post("/api/telegram/pair").json()["code"]
    _msg(app, f"/start {code}", user=222, chat_type="group")
    assert tg.calls == [] and owner.get("/api/telegram").json()["paired"] is False
    # A button press from an unpaired account does nothing.
    with app.state.db.session() as db:
        uid = db.scalar(select(Conversation.user_id))  # none yet
    assert uid is None
    _press(app, "ok:" + "a" * 32, user=222)
    assert [m for m, _ in tg.calls] == ["answerCallbackQuery"]


def test_pairing_code_is_one_use_hashed_and_expires(
    app: FastAPI, owner: TestClient, tg: FakeTelegram
) -> None:
    assert owner.get("/api/telegram").json() == {
        "available": True, "bot_username": "vero_test_bot", "paired": False,
        "username": None, "paired_at": None,
    }  # fmt: skip
    r = owner.post("/api/telegram/pair").json()
    code = r["code"]
    assert len(code) == 8 and r["link"] == f"https://t.me/vero_test_bot?start={code}"
    with app.state.db.session() as db:
        row = db.scalars(select(TelegramPairing)).one()
        assert row.id == hashlib.sha256(code.encode()).hexdigest()  # only the hash is kept
    _msg(app, f"/start {code.lower()}", user=111)
    assert "Paired with Vero" in tg.sent()[-1]["text"]
    st = owner.get("/api/telegram").json()
    assert st["paired"] is True and st["username"] == "user111"
    # Used once only.
    _msg(app, f"/start {code}", user=333)
    assert "isn't valid" in tg.sent()[-1]["text"]
    with app.state.db.session() as db:
        assert db.scalar(select(TelegramLink.telegram_user_id)) == "111"
    # A new code that has expired doesn't work.
    code2 = owner.post("/api/telegram/pair").json()["code"]
    with app.state.db.session() as db:
        db.scalars(select(TelegramPairing)).one().expires_at = datetime.now(UTC) - timedelta(
            seconds=1
        )
        db.commit()
    _msg(app, f"/pair {code2}", user=333)
    assert "isn't valid" in tg.sent()[-1]["text"]
    # Unpairing stops the account at once.
    assert owner.delete("/api/telegram").status_code == 204
    n = len(tg.calls)
    _msg(app, "hello", user=111)
    assert len(tg.calls) == n


def test_wrong_codes_are_rate_limited(app: FastAPI, owner: TestClient, tg: FakeTelegram) -> None:
    for _ in range(5):
        _msg(app, "/start ZZZZZZZZ", user=444)
    assert len(tg.sent()) == 5
    code = owner.post("/api/telegram/pair").json()["code"]
    _msg(app, f"/start {code}", user=444)  # even the right code: ignored for a while
    assert len(tg.sent()) == 5 and owner.get("/api/telegram").json()["paired"] is False


def test_an_account_paired_elsewhere_is_refused(
    app: FastAPI, owner: TestClient, tg: FakeTelegram
) -> None:
    _pair(app, owner, user=111)
    make_user(app, "friend")
    friend = login(app, "friend")
    _pair(app, friend, user=111)
    assert "another Vero user" in tg.sent()[-1]["text"]
    assert friend.get("/api/telegram").json()["paired"] is False
    assert owner.get("/api/telegram").json()["paired"] is True


# -- chatting and approving -------------------------------------------------------------------
def test_a_telegram_turn_reads_and_queues_the_rest(
    app: FastAPI, owner: TestClient, tg: FakeTelegram
) -> None:
    owner.put("/api/tools/mode", json={"mode": "trusted"})  # still no exceptions
    _pair(app, owner)
    text = "\n".join([
        _tool("calculator", expression="6*7"),
        _tool("notes_create", title="From Telegram", content="buy milk"),
        _tool("notes_delete", id="b" * 32),
    ])  # fmt: skip
    _msg(app, text)
    sent = tg.sent()
    reply = next(p for p in sent if "calculator" in p["text"])
    assert "6*7 = 42" in reply["text"] and "approve" in reply["text"]
    for p in sent:  # plain text, no link previews
        assert "parse_mode" not in p and p["link_preview_options"] == {"is_disabled": True}
    with app.state.db.session() as db:
        assert db.scalars(select(Note)).all() == []  # nothing written yet
        acts = {a.tool: a.id for a in db.scalars(select(PendingAction))}
    assert set(acts) == {"notes_create", "notes_delete"}
    create = next(p for p in sent if "notes_create" in p["text"] and "Approval needed" in p["text"])
    buttons = create["reply_markup"]["inline_keyboard"][0]
    assert [b["callback_data"] for b in buttons] == [
        f"ok:{acts['notes_create']}",
        f"no:{acts['notes_create']}",
    ]
    delete = next(p for p in sent if p["text"].startswith("Approval needed: notes_delete"))
    assert "reply_markup" not in delete and "web app" in delete["text"]

    # A delete can't be approved from Telegram, even by forging the button.
    _press(app, f"ok:{acts['notes_delete']}")
    assert "web app" in tg.method("answerCallbackQuery")[-1]["text"]
    assert owner.get("/api/actions").json()[0]["status"] == "pending"
    # The note can.
    _press(app, f"ok:{acts['notes_create']}")
    assert tg.method("answerCallbackQuery")[-1]["text"] == "Done."
    assert "Approved" in tg.method("editMessageText")[-1]["text"]
    with app.state.db.session() as db:
        assert db.scalars(select(Note)).one().content == "buy milk"
    _press(app, f"ok:{acts['notes_create']}")
    assert tg.method("answerCallbackQuery")[-1]["text"] == "Already decided."
    # Deny works for anything.
    _press(app, f"no:{acts['notes_delete']}")
    assert tg.method("answerCallbackQuery")[-1]["text"] == "Denied."
    assert owner.get("/api/actions").json() == []
    # The chat is a normal Vero chat.
    with app.state.db.session() as db:
        conv = db.scalars(select(Conversation)).one()
        assert conv.title.startswith("Telegram")


def test_buttons_only_for_this_users_safe_untainted_actions(
    app: FastAPI, owner: TestClient, tg: FakeTelegram
) -> None:
    _pair(app, owner, user=111)
    make_user(app, "friend")
    friend = login(app, "friend")
    _pair(app, friend, user=555)
    _msg(app, _tool("todo_add", title="call mum"), user=111)
    with app.state.db.session() as db:
        a = db.scalars(select(PendingAction)).one()
        aid = a.id
    # Someone else's paired account can't decide it.
    _press(app, f"ok:{aid}", user=555)
    assert tg.method("answerCallbackQuery")[-1]["text"] == "Not found."
    # Garbage and other verbs are refused.
    for data in (f"yes:{aid}", f"ok:{aid}; DROP", "ok:" + "Z" * 32):
        _press(app, data, user=111)
        assert tg.method("answerCallbackQuery")[-1]["text"] in ("Not available.", "Not found.")
    # After outside content was read, a write needs the web app.
    with app.state.db.session() as db:
        db.get(PendingAction, aid).tainted = True  # type: ignore[union-attr]
        db.commit()
    _press(app, f"ok:{aid}", user=111)
    assert "web app" in tg.method("answerCallbackQuery")[-1]["text"]
    assert owner.get("/api/actions").json()[0]["status"] == "pending"


def test_new_chat_and_busy(app: FastAPI, owner: TestClient, tg: FakeTelegram) -> None:
    _pair(app, owner)
    _msg(app, "first")
    _msg(app, "/new")
    assert tg.sent()[-1]["text"] == "Started a new chat."
    _msg(app, "second")
    with app.state.db.session() as db:
        assert len(db.scalars(select(Conversation)).all()) == 2


# -- setup and secrets ------------------------------------------------------------------------
def test_owner_sets_the_webhook_with_the_secret(
    app: FastAPI, owner: TestClient, tg: FakeTelegram
) -> None:
    r = owner.post("/api/telegram/setup")
    assert r.status_code == 200, r.text
    hook = tg.method("setWebhook")[0]
    assert hook["url"] == f"{BASE}/api/telegram/webhook" and hook["secret_token"] == SECRET
    assert hook["allowed_updates"] == ["message", "callback_query"]
    make_user(app, "friend")
    assert login(app, "friend").post("/api/telegram/setup").status_code == 403


async def test_the_bot_token_never_shows_in_errors_or_logs() -> None:
    def boom(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"failed {req.url}", request=req)

    with pytest.raises(TelegramError) as err:
        await TelegramBot(TOKEN, httpx.MockTransport(boom)).send("1", "hi")
    assert TOKEN not in str(err.value) and "A" * 35 not in str(err.value)
    line = f"POST https://api.telegram.org/bot{TOKEN}/sendMessage"
    assert "A" * 35 not in redact(line)
    assert "A" * 35 not in redact(f"token {TOKEN}")


def test_long_replies_are_split() -> None:
    parts = chunks(("line\n" * 2000).strip())
    assert len(parts) == 3 and all(len(p) <= 4000 for p in parts)
