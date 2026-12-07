"""Temporary chats: no memory, hidden from the chat list and search, erased on expiry."""

from __future__ import annotations

from datetime import timedelta

from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.conftest import parse_sse
from tests.test_knowledge import attach, wait
from vero.models import Conversation, Document, utcnow
from vero.services.temporary import purge_expired_chats


def _send(c: TestClient, cid: str, text: str, model: str = "fake:echo") -> list:
    r = c.post(f"/api/chats/{cid}/messages", json={"content": text, "model": model})
    assert r.status_code == 200, r.text
    return parse_sse(r.text)


def test_temporary_chat_is_hidden_and_has_no_memory(owner: TestClient, app: FastAPI) -> None:
    fake = app.state.registry.resolve("fake:echo")[0]
    owner.post("/api/memory", json={"content": "Lives in Abuja"})
    normal = owner.post("/api/chats", json={}).json()
    temp = owner.post("/api/chats", json={"temporary": True}).json()
    assert normal["temporary"] is False and normal["expires_at"] is None
    assert temp["temporary"] is True and temp["expires_at"]
    cid = temp["id"]

    _send(owner, cid, "zanzibar pineapple question")
    # No memories reach the model in a temporary chat; they do in a normal one.
    assert fake.requests[-1].system_extra == ""
    _send(owner, normal["id"], "hello")
    assert "Lives in Abuja" in fake.requests[-1].system_extra
    # Memory tools are not offered either.
    events = _send(owner, cid, 'tool: memory_propose {"content": "Likes jazz"}', "fake:tools")
    end = next(d for k, d in events if k == "tool_end")
    assert end["status"] == "error" and "not available" in str(end["output"])

    # Not in the chat list or search, but still readable while open.
    ids = [c["id"] for c in owner.get("/api/chats").json()]
    assert cid not in ids and normal["id"] in ids
    assert owner.get("/api/search", params={"q": "zanzibar"}).json() == []
    assert owner.get(f"/api/chats/{cid}").json()["temporary"] is True
    # No generated title (that would mean another model call about its content).
    owner.portal.call(app.state.chat.wait_for_background)  # type: ignore[union-attr]
    assert owner.get(f"/api/chats/{cid}").json()["title"] == "New chat"
    # It can't be turned into a normal chat.
    assert owner.patch(f"/api/chats/{cid}", json={"temporary": False}).status_code == 422


def test_expired_temporary_chats_are_erased(owner: TestClient, app: FastAPI) -> None:
    temp = owner.post("/api/chats", json={"temporary": True}).json()["id"]
    keep = owner.post("/api/chats", json={"temporary": True}).json()["id"]
    normal = owner.post("/api/chats", json={}).json()["id"]
    doc = attach(owner, temp, "notes.txt", b"temporary notes").json()
    wait(owner)
    _send(owner, temp, "hello")
    svc = app.state.knowledge
    with app.state.db.session() as db:
        row = db.get(Document, doc["id"])
        assert row is not None
        path = svc.path_for(row)
        for cid in (temp, normal):
            conv = db.get(Conversation, cid)
            assert conv is not None
            conv.expires_at = utcnow() - timedelta(minutes=1)
        db.commit()
    assert path.exists()
    s = app.state.settings
    # A chat in the middle of a reply is left for the next sweep.
    assert purge_expired_chats(app.state.db, s, svc, frozenset({temp})) == 0
    assert purge_expired_chats(app.state.db, s, svc) == 1
    assert owner.get(f"/api/chats/{temp}").status_code == 404
    assert not path.exists()
    # Not yet expired, and normal chats (even with an old date), stay.
    assert owner.get(f"/api/chats/{keep}").status_code == 200
    assert owner.get(f"/api/chats/{normal}").status_code == 200
