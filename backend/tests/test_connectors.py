"""Connections (Ops 5): one list of every stored credential, with last use, expiry and
revoke. A revoked or expired credential can no longer be used."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select

from tests.conftest import login, make_user
from tests.test_google import FakeGoogle, connect
from tests.test_sync import TOKEN as NOTION_TOKEN
from tests.test_sync import FakeNotion
from tests.test_telegram import SECRET as TG_SECRET
from tests.test_telegram import TOKEN as TG_TOKEN
from tests.test_telegram import FakeTelegram, _msg, _pair
from vero.config import Settings
from vero.integrations.google import Google, NotConnectedError
from vero.mcp.oauth import DbTokenStorage
from vero.models import (
    AuditLog,
    ConnectedAccount,
    McpCredential,
    SyncSource,
    TelegramLink,
    User,
    utcnow,
)


@pytest.fixture
def settings(settings: Settings) -> Settings:
    return settings.model_copy(
        update={
            "google_client_id": "client-123",
            "google_client_secret": SecretStr("shh-secret"),
            "telegram_bot_token": SecretStr(TG_TOKEN),
            "telegram_webhook_secret": SecretStr(TG_SECRET),
            "telegram_bot_username": "vero_test_bot",
            "connection_max_days": 30,
        }
    )


@pytest.fixture
def fake(app: FastAPI) -> FakeGoogle:
    f = FakeGoogle()
    transport = httpx.MockTransport(f.handler)
    app.state.google_transport = transport
    app.state.chat.tool_context_overrides["google_transport"] = transport
    return f


@pytest.fixture
def tg(app: FastAPI) -> FakeTelegram:
    f = FakeTelegram()
    app.state.telegram.transport = httpx.MockTransport(f.handler)
    app.state.telegram.inline = True
    return f


def _uid(app: FastAPI, name: str = "owner") -> str:
    with app.state.db.session() as db:
        uid = db.scalar(select(User.id).where(User.username == name))
    assert uid
    return uid


def _google(app: FastAPI) -> Google:
    return Google(
        app.state.db,
        app.state.settings,
        app.state.secret_box,
        _uid(app),
        app.state.google_transport,
    )


def _list(c: TestClient) -> dict[str, dict[str, Any]]:
    r = c.get("/api/security/connections")
    assert r.status_code == 200, r.text
    return {row["kind"]: row for row in r.json()}


async def test_google_lists_tracks_use_and_revoke_stops_it(
    app: FastAPI, owner: TestClient, fake: FakeGoogle
) -> None:
    connect(owner, fake, ["email"])
    row = _list(owner)["google"]
    assert row["status"] == "active" and row["last_used_at"] is None
    assert any("Gmail" in s for s in row["scopes"])
    # 30 days from now (the setting), renewed by connecting again.
    with app.state.db.session() as db:
        acc = db.scalars(select(ConnectedAccount)).one()
        left = acc.expires_at.replace(tzinfo=None) - utcnow().replace(tzinfo=None)
        assert timedelta(days=29) < left <= timedelta(days=30)
    await _google(app).call(
        "email", "GET", "https://gmail.googleapis.com/gmail/v1/users/me/messages"
    )
    assert _list(owner)["google"]["last_used_at"] is not None

    r = owner.delete(f"/api/security/connections/google/{row['id']}")
    assert r.status_code == 204
    assert fake.revoked  # revoked at Google too
    assert "google" not in _list(owner)
    with pytest.raises(NotConnectedError):
        await _google(app).call("email", "GET", "https://gmail.googleapis.com/x")
    with app.state.db.session() as db:
        a = db.scalars(select(AuditLog).where(AuditLog.action == "connector.revoked")).one()
        assert a.detail["kind"] == "google"


async def test_an_expired_google_grant_is_refused(
    app: FastAPI, owner: TestClient, fake: FakeGoogle
) -> None:
    connect(owner, fake, ["email"])
    with app.state.db.session() as db:
        acc = db.scalars(select(ConnectedAccount)).one()
        acc.expires_at = utcnow() - timedelta(minutes=1)
        db.commit()
    assert _list(owner)["google"]["status"] == "expired"
    with pytest.raises(NotConnectedError, match="expired"):
        await _google(app).call("email", "GET", "https://gmail.googleapis.com/x")
    # Connecting again renews it.
    connect(owner, fake, ["email"])
    assert _list(owner)["google"]["status"] == "active"
    await _google(app).call(
        "email", "GET", "https://gmail.googleapis.com/gmail/v1/users/me/messages"
    )


async def test_a_revoked_notion_token_can_no_longer_sync(app: FastAPI, owner: TestClient) -> None:
    notion = FakeNotion()
    app.state.sync.notion_transport = httpx.MockTransport(notion.handler)
    sid = owner.post("/api/sync", json={"kind": "notion", "token": NOTION_TOKEN}).json()["id"]
    assert await app.state.sync.run(sid)
    await app.state.knowledge.wait_idle()  # let the copied page finish processing
    row = _list(owner)["notion"]
    assert row["status"] == "active" and row["last_used_at"] is not None
    calls = len(notion.methods)

    assert owner.delete(f"/api/security/connections/notion/{sid}").status_code == 204
    with app.state.db.session() as db:
        src = db.get(SyncSource, sid)
        assert src is not None and src.secret is None and not src.enabled
        src.last_synced_at = None
        db.commit()
    assert await app.state.sync.run(sid)
    assert len(notion.methods) == calls  # Notion was not called again
    with app.state.db.session() as db:
        src = db.get(SyncSource, sid)
        assert src is not None and src.last_status == "error"
        assert "revoked" in (src.last_error or "")
    assert _list(owner)["notion"]["status"] == "revoked"


async def test_an_expired_notion_token_is_refused(app: FastAPI, owner: TestClient) -> None:
    notion = FakeNotion()
    app.state.sync.notion_transport = httpx.MockTransport(notion.handler)
    sid = owner.post("/api/sync", json={"kind": "notion", "token": NOTION_TOKEN}).json()["id"]
    with app.state.db.session() as db:
        src = db.get(SyncSource, sid)
        assert src is not None
        src.expires_at = utcnow() - timedelta(seconds=1)
        db.commit()
    assert await app.state.sync.run(sid)
    assert notion.methods == []
    with app.state.db.session() as db:
        src = db.get(SyncSource, sid)
        assert src is not None and "expired" in (src.last_error or "")


def test_a_revoked_telegram_pairing_is_ignored(
    app: FastAPI, owner: TestClient, tg: FakeTelegram
) -> None:
    _pair(app, owner)
    row = _list(owner)["telegram"]
    assert row["status"] == "active"
    _msg(app, "hello")
    assert _list(owner)["telegram"]["last_used_at"] is not None
    before = len(tg.sent())
    assert owner.delete(f"/api/security/connections/telegram/{row['id']}").status_code == 204
    _msg(app, "hello again")
    assert len(tg.sent()) == before  # unpaired: ignored, no reply, no model call


def test_an_expired_telegram_pairing_is_refused(
    app: FastAPI, owner: TestClient, tg: FakeTelegram
) -> None:
    _pair(app, owner)
    with app.state.db.session() as db:
        link = db.scalars(select(TelegramLink)).one()
        link.expires_at = utcnow() - timedelta(seconds=1)
        db.commit()
    _msg(app, "hello")
    assert "expired" in tg.sent()[-1]["text"]
    with app.state.db.session() as db:
        assert db.scalars(select(AuditLog).where(AuditLog.action == "chat.message")).all() == []


async def test_mcp_sign_in_revoke_and_expiry(app: FastAPI, owner: TestClient) -> None:
    storage = DbTokenStorage(app.state.db, app.state.secret_box, "files", app.state.settings)

    class Tok:
        def model_dump_json(self) -> str:
            return json.dumps(
                {"access_token": "at-1", "token_type": "Bearer", "scope": "files.read"}
            )

    await storage.set_tokens(Tok())
    assert (await storage.get_tokens()).access_token == "at-1"
    row = _list(owner)["mcp"]
    assert row["owner_only"] and row["scopes"] == ["files.read"] and row["last_used_at"]
    # Expired: the stored token reads as "not signed in".
    with app.state.db.session() as db:
        cred = db.get(McpCredential, "files")
        assert cred is not None and cred.expires_at is not None
        keep = cred.expires_at
        cred.expires_at = utcnow() - timedelta(seconds=1)
        db.commit()
    assert await storage.get_tokens() is None
    # A token refresh doesn't renew the expiry (only signing in again does).
    await storage.set_tokens(Tok())
    with app.state.db.session() as db:
        cred = db.get(McpCredential, "files")
        assert cred is not None and cred.expires_at.replace(tzinfo=None) < keep.replace(tzinfo=None)
        cred.expires_at = keep
        db.commit()
    # Members can't see or revoke it; the owner can.
    make_user(app, "member")
    m = login(app, "member")
    assert "mcp" not in _list(m)
    assert m.delete("/api/security/connections/mcp/files").status_code == 403
    assert owner.delete("/api/security/connections/mcp/files").status_code == 204
    assert await storage.get_tokens() is None
    assert "mcp" not in _list(owner)


def test_only_your_own_connections(app: FastAPI, owner: TestClient, fake: FakeGoogle) -> None:
    connect(owner, fake, ["email"])
    gid = _list(owner)["google"]["id"]
    make_user(app, "member")
    m = login(app, "member")
    assert _list(m) == {}
    assert m.delete(f"/api/security/connections/google/{gid}").status_code == 404
    assert owner.get("/api/security/connections").json()[0]["id"] == gid
    assert owner.delete("/api/security/connections/google/" + "f" * 32).status_code == 404
