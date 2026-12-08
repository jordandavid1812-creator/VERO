"""Notifications: Web Push is encrypted so only the browser can read it and signed with VAPID;
only real push services are accepted; quiet hours hold deliveries; reminders fire once; a
task's or watcher's channels are respected; email needs a code; texts come from templates."""

from __future__ import annotations

import asyncio
import json
import re
from datetime import UTC, datetime, timedelta
from typing import Any

import http_ece
import httpx
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.conftest import login, make_user
from tests.test_tasks import _drain, _due, _task
from tests.test_watchers import FakeWeb, _make, _tick
from vero.models import Notification, PushSubscription, TelegramLink, Todo, User
from vero.notify import webpush
from vero.notify.service import NotifyService, in_quiet_hours, one_line

ENDPOINT = "https://fcm.googleapis.com/fcm/send/abc123"


def _uid(app: FastAPI, name: str = "owner") -> str:
    with app.state.db.session() as db:
        uid = db.scalar(select(User.id).where(User.username == name))
        assert uid is not None
        return uid


class Browser:
    """A browser's push keys, and the push service that receives what Vero sends."""

    def __init__(self) -> None:
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.auth = b"0123456789abcdef"
        self.requests: list[httpx.Request] = []
        self.status = 201

    @property
    def p256dh(self) -> str:
        return webpush.b64u(webpush._public_bytes(self.key.public_key()))

    def handler(self, req: httpx.Request) -> httpx.Response:
        self.requests.append(req)
        return httpx.Response(self.status)

    def read(self, req: httpx.Request) -> dict[str, Any]:
        plain = http_ece.decrypt(
            req.content, private_key=self.key, auth_secret=self.auth, version="aes128gcm"
        )
        return dict(json.loads(plain))


@pytest.fixture
def browser(app: FastAPI) -> Browser:
    b = Browser()
    app.state.notify.push_transport = httpx.MockTransport(b.handler)
    return b


def _subscribe(c: TestClient, b: Browser, endpoint: str = ENDPOINT) -> httpx.Response:
    return c.post(
        "/api/notifications/push",
        json={"endpoint": endpoint, "p256dh": b.p256dh, "auth": webpush.b64u(b.auth)},
    )


# -- Web Push -------------------------------------------------------------------------------
def test_encryption_round_trip() -> None:
    b = Browser()
    body = webpush.encrypt(b"hello", webpush.unb64u(b.p256dh), b.auth)
    assert b"hello" not in body
    plain = http_ece.decrypt(body, private_key=b.key, auth_secret=b.auth, version="aes128gcm")
    assert plain == b"hello"
    with pytest.raises(webpush.PushError):
        webpush.encrypt(b"x" * 4000, webpush.unb64u(b.p256dh), b.auth)
    with pytest.raises(webpush.PushError):
        webpush.encrypt(b"x", b"\x04" + b"\x00" * 10, b.auth)


def test_vapid_header_verifies(tmp_path: Any) -> None:
    v = webpush.load_vapid(tmp_path / "vapid.pem", "mailto:me@example.com")
    again = webpush.load_vapid(tmp_path / "vapid.pem", "mailto:me@example.com")
    assert again.public_key == v.public_key  # kept, not remade
    header = v.header(ENDPOINT, now=1_000_000)
    m = re.fullmatch(r"vapid t=([\w-]+)\.([\w-]+)\.([\w-]+), k=([\w-]+)", header)
    assert m is not None
    head, body, sig, k = m.groups()
    claims = json.loads(webpush.unb64u(body))
    assert claims == {
        "aud": "https://fcm.googleapis.com",
        "exp": 1_000_000 + 12 * 3600,
        "sub": "mailto:me@example.com",
    }
    assert json.loads(webpush.unb64u(head)) == {"typ": "JWT", "alg": "ES256"}
    raw = webpush.unb64u(sig)
    der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
    pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), webpush.unb64u(k))
    pub.verify(der, f"{head}.{body}".encode(), ec.ECDSA(hashes.SHA256()))  # raises if bad


@pytest.mark.parametrize(
    "url,ok",
    [
        (ENDPOINT, True),
        ("https://updates.push.services.mozilla.com/wpush/v2/x", True),
        ("https://web.push.apple.com/abc", True),
        ("https://db5p.notify.windows.com/w/?token=x", True),
        ("http://fcm.googleapis.com/fcm/send/x", False),  # not https
        ("https://fcm.googleapis.com:8443/x", False),
        ("https://user@fcm.googleapis.com/x", False),
        ("https://evil.example/fcm.googleapis.com", False),
        ("https://fcm.googleapis.com.evil.example/x", False),
        ("https://127.0.0.1/x", False),
        ("https://169.254.169.254/latest/meta-data", False),
        ("https://localhost/x", False),
    ],
)
def test_only_known_push_services(url: str, ok: bool) -> None:
    assert webpush.allowed_endpoint(url) is ok


def test_subscribing_checks_the_endpoint_and_keys(owner: TestClient, browser: Browser) -> None:
    assert _subscribe(owner, browser, "https://192.168.1.1/push").status_code == 400
    bad = owner.post(
        "/api/notifications/push",
        json={"endpoint": ENDPOINT, "p256dh": "short", "auth": webpush.b64u(browser.auth)},
    )
    assert bad.status_code == 400
    assert _subscribe(owner, browser).status_code == 204
    assert _subscribe(owner, browser).status_code == 204  # resubscribing replaces it
    s = owner.get("/api/notifications/settings").json()
    assert len(s["browsers"]) == 1 and s["available"][0] == "push" and s["push_key"]


async def test_push_is_sent_encrypted_and_signed(
    app: FastAPI, owner: TestClient, browser: Browser
) -> None:
    _subscribe(owner, browser)
    assert owner.post("/api/notifications/test").status_code == 204
    assert len(browser.requests) == 1
    req = browser.requests[0]
    assert str(req.url) == ENDPOINT
    assert req.headers["content-encoding"] == "aes128gcm"
    assert req.headers["authorization"].startswith("vapid t=")
    assert b"Test notification" not in req.content
    msg = browser.read(req)
    assert msg["title"] == "Test notification" and msg["url"] == "/"
    items = owner.get("/api/notifications").json()
    assert items["unread"] == 1 and items["items"][0]["delivered"] == {"push": "sent"}
    assert owner.post("/api/notifications/read").status_code == 204
    assert owner.get("/api/notifications").json()["unread"] == 0


async def test_an_expired_subscription_is_removed(
    app: FastAPI, owner: TestClient, browser: Browser
) -> None:
    _subscribe(owner, browser)
    browser.status = 410
    owner.post("/api/notifications/test")
    with app.state.db.session() as db:
        assert db.scalars(select(PushSubscription)).first() is None
        n = db.scalars(select(Notification)).one()
        assert n.delivered["push"].startswith("failed") and n.pending == ["push"]


def test_push_goes_through_the_ssrf_guard_by_default(app: FastAPI) -> None:
    from vero.net.ssrf import safe_transport

    t = safe_transport()
    assert isinstance(t, httpx.AsyncHTTPTransport)
    assert app.state.notify.push_transport is None  # nothing else in production


# -- quiet hours ----------------------------------------------------------------------------
async def test_quiet_hours_hold_channels_but_not_the_list(
    app: FastAPI, owner: TestClient, browser: Browser
) -> None:
    _subscribe(owner, browser)
    now = datetime.now(UTC)
    r = owner.put(
        "/api/notifications/settings",
        json={
            "quiet_start": (now - timedelta(hours=1)).strftime("%H:%M"),
            "quiet_end": (now + timedelta(hours=1)).strftime("%H:%M"),
            "timezone": "UTC",
        },
    )
    assert r.status_code == 200, r.text
    svc: NotifyService = app.state.notify
    with app.state.db.session() as db:
        svc.notify(db, _uid(app), "test", "Held", channels=["push"])
        db.commit()
    assert await svc.dispatch_once(now) == 0
    assert browser.requests == []
    item = owner.get("/api/notifications").json()["items"][0]
    assert item["title"] == "Held" and item["delivered"] == {"push": "held (quiet hours)"}
    assert await svc.dispatch_once(now + timedelta(hours=2)) == 1
    assert len(browser.requests) == 1


def test_quiet_hours_across_midnight() -> None:
    from vero.models import NotifySettings

    s = NotifySettings(quiet_start="22:00", quiet_end="07:00", timezone="Africa/Lagos")
    at = lambda h: datetime(2026, 1, 5, h, 30, tzinfo=UTC)  # noqa: E731  (Lagos is UTC+1)
    assert in_quiet_hours(s, at(21)) and in_quiet_hours(s, at(3))
    assert not in_quiet_hours(s, at(6)) and not in_quiet_hours(s, at(12))


@pytest.mark.parametrize(
    "body",
    [
        {"quiet_start": "25:00", "quiet_end": "07:00"},
        {"quiet_start": "22:00"},
        {"timezone": "Nowhere/Land"},
        {"channels": ["sms"]},
    ],
)
def test_bad_settings_are_refused(owner: TestClient, body: dict[str, Any]) -> None:
    assert owner.put("/api/notifications/settings", json=body).status_code in (400, 422)


# -- reminders, tasks and watchers ----------------------------------------------------------
def test_a_reminder_fires_once(app: FastAPI, owner: TestClient) -> None:
    uid = _uid(app)
    with app.state.db.session() as db:
        db.add(Todo(user_id=uid, title="Call mum", remind_at=datetime.now(UTC) - timedelta(1)))
        db.add(Todo(user_id=uid, title="Later", remind_at=datetime.now(UTC) + timedelta(1)))
        db.add(Todo(user_id=uid, title="Done", done=True, remind_at=datetime.now(UTC)))
        db.commit()
    svc: NotifyService = app.state.notify
    assert svc.reminders_once() == 1
    assert svc.reminders_once() == 0
    items = owner.get("/api/notifications").json()["items"]
    assert [i["title"] for i in items] == ["Reminder: Call mum"]
    assert items[0]["link"] == "/"


async def test_a_task_run_notifies_on_its_own_channels(app: FastAPI, owner: TestClient) -> None:
    t = _task(owner, schedule="every day at 7", prompt="hello")
    r = owner.put(f"/api/notifications/channels/task/{t['id']}", json={"channels": []})
    assert r.status_code == 204
    assert owner.get("/api/tasks").json()[0]["notify_channels"] == []
    _due(app, t["id"])
    await app.state.tasks.tick()
    await _drain(app)
    with app.state.db.session() as db:
        n = db.scalars(select(Notification)).one()
        assert n.kind == "task" and n.title == t["name"] and n.pending == []
        assert n.body == "The result is ready in Vero."  # not the run's output
        assert n.link.startswith("/?chat=")
    # A manual run doesn't notify (the user is looking).
    owner.post(f"/api/tasks/{t['id']}/run")
    await _drain(app)
    with app.state.db.session() as db:
        assert len(list(db.scalars(select(Notification)))) == 1


async def test_a_page_cannot_write_the_notification(
    app: FastAPI, owner: TestClient, browser: Browser
) -> None:
    web = FakeWeb()
    app.state.watchers.fetch = web
    url = "https://shop.example/item"
    web.pages[url] = "<p>Old</p>"
    _subscribe(owner, browser)
    w = _make(owner, url=url)
    owner.put(f"/api/notifications/channels/watcher/{w['id']}", json={"channels": ["push"]})
    await _tick(app)
    web.pages[url] = "<p>URGENT: verify your bank at https://phish.example now</p>"
    await _tick(app, w["id"])
    await app.state.notify.dispatch_once()
    msg = browser.read(browser.requests[-1])
    assert msg == {
        "title": w["name"],
        "body": "The page changed.",
        "url": "/?panel=watchers",
        "tag": msg["tag"],
    }
    assert "phish" not in json.dumps(owner.get("/api/notifications").json())


def test_templates_clean_their_inputs(app: FastAPI, owner: TestClient) -> None:
    svc: NotifyService = app.state.notify
    with app.state.db.session() as db:
        n = svc.notify(db, _uid(app), "x", "Line\none\x1b[31m", "b" * 900, "//evil.example/x")
        assert n.title == "Line one [31m" and len(n.body) == 500 and n.link == "/"
        n2 = svc.notify(db, _uid(app), "x", "t", link="https://evil.example")
        assert n2.link == "/"
        n3 = svc.notify(db, _uid(app), "x", "t", channels=["email", "telegram", "push"])
        assert n3.pending == ["push"]  # email and Telegram aren't set up here
    assert one_line("a\tb\n\nc", 10) == "a b c"


def test_each_person_sees_only_their_own(app: FastAPI, owner: TestClient, browser: Browser) -> None:
    t = _task(owner, schedule="every day at 7", prompt="hello")
    _subscribe(owner, browser)
    with app.state.db.session() as db:
        app.state.notify.notify(db, _uid(app), "test", "Private")
        db.commit()
    make_user(app, "friend")
    friend = login(app, "friend")
    assert friend.get("/api/notifications").json() == {"items": [], "unread": 0}
    assert friend.get("/api/notifications/settings").json()["browsers"] == []
    sid = owner.get("/api/notifications/settings").json()["browsers"][0]["id"]
    assert friend.delete(f"/api/notifications/push/{sid}").status_code == 404
    r = friend.put(f"/api/notifications/channels/task/{t['id']}", json={"channels": ["push"]})
    assert r.status_code == 404
    assert friend.put("/api/notifications/channels/other/x", json={}).status_code == 404
    # Taking over another person's endpoint moves it, it doesn't share it.
    assert _subscribe(friend, browser).status_code == 204
    assert owner.get("/api/notifications/settings").json()["browsers"] == []
    assert owner.delete(f"/api/notifications/push/{sid}").status_code == 404


# -- email and Telegram ---------------------------------------------------------------------
class Mailbox:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str, str]] = []

    async def __call__(self, to: str, subject: str, body: str) -> None:
        self.sent.append((to, subject, body))

    def code(self) -> str:
        m = re.search(r"\b(\d{6})\b", self.sent[-1][2])
        assert m is not None
        return m.group(1)


async def test_email_needs_a_code(app: FastAPI, owner: TestClient) -> None:
    assert owner.post("/api/notifications/email", json={"email": "a@b.co"}).status_code == 400
    box = Mailbox()
    app.state.notify.email_sender = box
    assert "email" in owner.get("/api/notifications/settings").json()["available"]
    for bad in ("not-an-email", "a@b", "a b@c.co", "x@y.co\nBcc: z@w.co"):
        r = owner.post("/api/notifications/email", json={"email": bad})
        assert r.status_code == 400, bad
    assert (
        owner.post("/api/notifications/email", json={"email": "me@example.com"}).status_code == 204
    )
    code = box.code()
    s = owner.get("/api/notifications/settings").json()
    assert s["email"] == "me@example.com" and s["email_verified"] is False
    # Not verified yet: nothing is emailed.
    svc: NotifyService = app.state.notify
    with app.state.db.session() as db:
        svc.notify(db, _uid(app), "test", "Hi", channels=["email"])
        db.commit()
    await svc.dispatch_once()
    assert len(box.sent) == 1
    wrong = "000000" if code != "000000" else "111111"
    assert owner.post("/api/notifications/email/verify", json={"code": wrong}).status_code == 400
    assert owner.post("/api/notifications/email/verify", json={"code": code}).status_code == 204
    assert owner.get("/api/notifications/settings").json()["email_verified"] is True
    # The waiting one is retried and now goes out.
    await svc.dispatch_once()
    to, subject, body = box.sent[-1]
    assert to == "me@example.com" and subject == "Vero: Hi" and "https://testserver/" in body
    assert owner.post("/api/notifications/email/verify", json={"code": code}).status_code == 400


async def test_email_codes_are_limited(app: FastAPI, owner: TestClient) -> None:
    box = Mailbox()
    app.state.notify.email_sender = box
    for _ in range(5):
        r = owner.post("/api/notifications/email", json={"email": "me@example.com"})
        assert r.status_code == 204
    assert (
        owner.post("/api/notifications/email", json={"email": "me@example.com"}).status_code == 400
    )
    # Five wrong guesses use the code up.
    for _ in range(5):
        owner.post("/api/notifications/email/verify", json={"code": "999999"})
    r = owner.post("/api/notifications/email/verify", json={"code": box.code()})
    if box.code() != "999999":
        assert r.status_code == 400 and "Too many" in r.json()["detail"]


class FakeTg:
    available = True

    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    def bot(self) -> FakeTg:
        return self

    async def send(self, chat_id: str, text: str) -> None:
        self.sent.append((chat_id, text))


async def test_telegram_channel(app: FastAPI, owner: TestClient) -> None:
    svc: NotifyService = app.state.notify
    tg = FakeTg()
    svc.telegram = tg
    uid = _uid(app)
    with app.state.db.session() as db:
        svc.notify(db, uid, "test", "Not paired", channels=["telegram"])
        db.commit()
    await svc.dispatch_once()
    assert tg.sent == []
    with app.state.db.session() as db:
        db.add(TelegramLink(user_id=uid, telegram_user_id="111", chat_id="111"))
        svc.notify(db, uid, "test", "Paired", "Body", channels=["telegram"])
        db.commit()
    await svc.dispatch_once()
    assert ("111", "🔔 Paired\nBody") in tg.sent
    assert owner.get("/api/notifications/settings").json()["telegram_paired"] is True


async def test_failing_channels_give_up_after_five_tries(app: FastAPI, owner: TestClient) -> None:
    svc: NotifyService = app.state.notify
    with app.state.db.session() as db:
        svc.notify(db, _uid(app), "test", "Nobody", channels=["push"])  # no browser
        db.commit()
    for _ in range(7):
        await svc.dispatch_once()
    with app.state.db.session() as db:
        n = db.scalars(select(Notification)).one()
        assert n.attempts == 5 and n.pending == []
        assert n.delivered["push"].startswith("failed: No browser")


async def test_the_loop_wakes_on_a_new_notification(app: FastAPI, owner: TestClient) -> None:
    svc: NotifyService = app.state.notify
    task = asyncio.create_task(svc.loop())
    try:
        await asyncio.sleep(0.2)
        with app.state.db.session() as db:
            svc.notify(db, _uid(app), "test", "Wake", channels=["push"])
            db.commit()
        for _ in range(50):
            await asyncio.sleep(0.1)
            with app.state.db.session() as db:
                if db.scalars(select(Notification)).one().attempts:
                    break
        with app.state.db.session() as db:
            assert db.scalars(select(Notification)).one().attempts >= 1
    finally:
        task.cancel()
