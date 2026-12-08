"""Notes and files sync (Obsidian, Notion, Google Drive): read-only, incremental by modified
time and content hash, removals followed, secrets encrypted, paths and ids checked."""

from __future__ import annotations

import contextlib
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.conftest import login, make_user
from vero.config import Settings
from vero.integrations.google import SCOPES
from vero.models import ConnectedAccount, Document, KnowledgeBase, SyncSource, User


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    v = tmp_path / "vault"
    (v / "Projects").mkdir(parents=True)
    (v / ".obsidian").mkdir()
    (v / "Inbox.md").write_text("# Inbox\nBuy seeds.\n", encoding="utf-8")
    (v / "Projects" / "Garden.md").write_text(
        "# Garden\nPlant tomatoes in May.\n", encoding="utf-8"
    )
    (v / ".obsidian" / "workspace.md").write_text("settings", encoding="utf-8")
    (v / "photo.png").write_bytes(b"\x89PNG")
    outside = tmp_path / "secret.md"
    outside.write_text("private server file", encoding="utf-8")
    with contextlib.suppress(OSError):  # no symlink rights here: the rest is still covered
        (v / "link.md").symlink_to(outside)
    return v


@pytest.fixture
def settings(settings: Settings, vault: Path) -> Settings:
    return settings.model_copy(update={"obsidian_vaults": {"notes": str(vault)}})


def _snapshot(vault: Path) -> dict[Path, bytes]:
    return {p: p.read_bytes() for p in vault.rglob("*") if p.is_file()}


def _docs(app: FastAPI, sid: str) -> dict[str, str]:
    with app.state.db.session() as db:
        src = db.get(SyncSource, sid)
        assert src is not None
        rows = db.scalars(
            select(Document).where(Document.knowledge_base_id == src.knowledge_base_id)
        )
        return {d.name: d.id for d in rows}


async def _sync(app: FastAPI, sid: str) -> dict[str, Any]:
    with app.state.db.session() as db:  # allow "sync now" again in tests
        src = db.get(SyncSource, sid)
        assert src is not None
        src.last_synced_at = None
        db.commit()
    assert await app.state.sync.run(sid)
    await app.state.knowledge.wait_idle()
    with app.state.db.session() as db:
        src = db.get(SyncSource, sid)
        assert src is not None
        return {"status": src.last_status, "error": src.last_error, **(src.last_result or {})}


# -- Obsidian ---------------------------------------------------------------------------------
async def test_obsidian_is_copied_incrementally_and_read_only(
    app: FastAPI, owner: TestClient, vault: Path
) -> None:
    before = _snapshot(vault)
    r = owner.post("/api/sync", json={"kind": "obsidian", "vault": "notes"})
    assert r.status_code == 201, r.text
    sid = r.json()["id"]
    first = await _sync(app, sid)
    assert first["status"] == "ok" and first["added"] == 2, first
    docs = _docs(app, sid)
    assert set(docs) == {"Inbox.md", "Projects - Garden.md"}  # no settings, image or link
    with app.state.db.session() as db:
        kb = db.scalars(select(KnowledgeBase)).one()
        assert kb.name == "Obsidian: notes" and "Read-only" in kb.description

    # Nothing changed: nothing downloaded again.
    again = await _sync(app, sid)
    assert again["unchanged"] == 2 and again["added"] == again["updated"] == 0
    assert _docs(app, sid) == docs
    # Saved again with the same text: kept as it is.
    inbox = vault / "Inbox.md"
    os.utime(inbox, ns=(inbox.stat().st_atime_ns, inbox.stat().st_mtime_ns + 5_000_000_000))
    assert (await _sync(app, sid))["unchanged"] == 2 and _docs(app, sid) == docs
    # Edited: replaced. Deleted: removed.
    garden = vault / "Projects" / "Garden.md"
    garden.write_text("# Garden\nPlant tomatoes in April.\n", encoding="utf-8")
    os.utime(garden, ns=(garden.stat().st_atime_ns, garden.stat().st_mtime_ns + 9_000_000_000))
    inbox.unlink()
    res = await _sync(app, sid)
    assert res["updated"] == 1 and res["removed"] == 1, res
    now = _docs(app, sid)
    assert (
        set(now) == {"Projects - Garden.md"}
        and now["Projects - Garden.md"] != docs["Projects - Garden.md"]
    )
    # The vault was only read.
    after = _snapshot(vault)
    assert set(after) == set(before) - {inbox}  # nothing added to the vault
    assert all(after[p] == before[p] for p in after if p != garden)  # nothing rewritten
    # Removing the source removes the copy, not the vault.
    assert owner.delete(f"/api/sync/{sid}").status_code == 204
    with app.state.db.session() as db:
        assert (
            db.scalars(select(Document)).all() == []
            and db.scalars(select(KnowledgeBase)).all() == []
        )
    assert garden.exists()


@pytest.mark.parametrize(
    ("body", "error"),
    [
        ({"kind": "obsidian", "vault": "notes", "folder": "../.."}, "outside the vault"),
        ({"kind": "obsidian", "vault": "notes", "folder": "Nope"}, "doesn't exist"),
        ({"kind": "obsidian", "vault": "other"}, "vaults the operator"),
        ({"kind": "obsidian", "vault": "notes", "interval_minutes": 5}, "every hour"),
        ({"kind": "notion", "token": "hello"}, "integration token"),
        ({"kind": "drive", "folder": "abc"}, "Connect Google"),
    ],
)
def test_bad_sources_are_refused(owner: TestClient, body: dict[str, Any], error: str) -> None:
    r = owner.post("/api/sync", json=body)
    assert r.status_code == 400 and error in r.json()["detail"], r.text


def test_only_the_owner_syncs_a_server_vault(app: FastAPI, owner: TestClient) -> None:
    make_user(app, "friend")
    friend = login(app, "friend")
    assert friend.get("/api/sync").json()["available"]["obsidian"] == []
    r = friend.post("/api/sync", json={"kind": "obsidian", "vault": "notes"})
    assert r.status_code == 400 and "Only the owner" in r.json()["detail"]
    sid = owner.post("/api/sync", json={"kind": "obsidian", "vault": "notes"}).json()["id"]
    assert friend.post(f"/api/sync/{sid}/run").status_code == 404
    assert friend.delete(f"/api/sync/{sid}").status_code == 404
    assert friend.get("/api/sync").json()["sources"] == []


async def test_sync_now_is_rate_limited(app: FastAPI, owner: TestClient) -> None:
    sid = owner.post("/api/sync", json={"kind": "obsidian", "vault": "notes"}).json()["id"]
    r = owner.post(f"/api/sync/{sid}/run")
    assert r.status_code == 200 and r.json()["items"] == 2
    assert owner.post(f"/api/sync/{sid}/run").status_code == 429


# -- Notion -----------------------------------------------------------------------------------
TOKEN = "ntn_" + "a" * 40


class FakeNotion:
    def __init__(self) -> None:
        self.edited = "2026-12-01T10:00:00.000Z"
        self.methods: list[str] = []

    def handler(self, req: httpx.Request) -> httpx.Response:
        self.methods.append(f"{req.method} {req.url.path}")
        if req.headers.get("authorization") != f"Bearer {TOKEN}":
            return httpx.Response(401)
        assert req.headers["notion-version"] == "2022-06-28"
        if req.url.path == "/v1/search":
            return httpx.Response(200, json={"results": [{
                "id": "page-1", "last_edited_time": self.edited,
                "properties": {"Name": {"type": "title",
                                        "title": [{"plain_text": "Reading list"}]}},
            }], "has_more": False})  # fmt: skip
        if req.url.path == "/v1/blocks/page-1/children":
            return httpx.Response(200, json={"results": [
                {"id": "b1", "type": "heading_2",
                 "heading_2": {"rich_text": [{"plain_text": "Books"}]}},
                {"id": "b2", "type": "bulleted_list_item",
                 "bulleted_list_item": {"rich_text": [{"plain_text": "Dune"}]}},
            ], "has_more": False})  # fmt: skip
        return httpx.Response(404)


async def test_notion_token_is_encrypted_and_pages_are_read(
    app: FastAPI, owner: TestClient
) -> None:
    fake = FakeNotion()
    app.state.sync.notion_transport = httpx.MockTransport(fake.handler)
    r = owner.post("/api/sync", json={"kind": "notion", "token": TOKEN})
    assert r.status_code == 201 and TOKEN not in r.text
    sid = r.json()["id"]
    assert TOKEN not in owner.get("/api/sync").text
    with app.state.db.session() as db:
        src = db.get(SyncSource, sid)
        assert src is not None and src.secret and TOKEN not in src.secret
    res = await _sync(app, sid)
    assert res["status"] == "ok" and res["added"] == 1
    with app.state.db.session() as db:
        doc = db.scalars(select(Document)).one()
        assert doc.name == "Reading list.md"
        text = app.state.knowledge.document_text(db, doc)
    assert "## Books" in text and "- Dune" in text
    assert all(
        m.startswith(("POST /v1/search", "GET /v1/blocks")) for m in fake.methods
    )  # reads only
    assert (await _sync(app, sid))["unchanged"] == 1


async def test_a_refused_notion_token_is_reported(app: FastAPI, owner: TestClient) -> None:
    app.state.sync.notion_transport = httpx.MockTransport(lambda req: httpx.Response(401))
    sid = owner.post("/api/sync", json={"kind": "notion", "token": TOKEN}).json()["id"]
    res = await _sync(app, sid)
    assert res["status"] == "error" and "refused the token" in res["error"]


# -- Google Drive -----------------------------------------------------------------------------
FOLDER = "1AbCdEfGhIjKlMnOp"


def _connect_drive(app: FastAPI) -> None:
    with app.state.db.session() as db:
        uid = db.scalar(select(User.id).where(User.username == "owner"))
        tokens = {"access_token": "ya29.d", "refresh_token": "1//r",
                  "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat()}  # fmt: skip
        db.add(ConnectedAccount(
            user_id=uid, provider="google", scopes=["openid", "email", *SCOPES["drive"]],
            tokens=app.state.secret_box.encrypt(json.dumps(tokens)),
        ))  # fmt: skip
        db.commit()


def _drive(req: httpx.Request) -> httpx.Response:
    assert req.headers["authorization"] == "Bearer ya29.d" and req.method == "GET"
    path, q = req.url.path, req.url.params.get("q", "")
    if path == "/drive/v3/files" and FOLDER in q:
        return httpx.Response(200, json={"files": [
            {"id": "doc0000000001", "name": "Plan", "modifiedTime": "2026-12-01T00:00:00Z",
             "mimeType": "application/vnd.google-apps.document"},
            {"id": "txt0000000001", "name": "notes.txt", "modifiedTime": "2026-12-02T00:00:00Z",
             "mimeType": "text/plain", "size": "20"},
            {"id": "img0000000001", "name": "pic.jpg", "modifiedTime": "2026-12-02T00:00:00Z",
             "mimeType": "image/jpeg", "size": "20"},
            {"id": "sub0000000001", "name": "Sub",
             "mimeType": "application/vnd.google-apps.folder"},
        ]})  # fmt: skip
    if path == "/drive/v3/files" and "sub0000000001" in q:
        return httpx.Response(200, json={"files": [
            {"id": "deep000000001", "name": "deep.md", "modifiedTime": "2026-12-03T00:00:00Z",
             "mimeType": "text/markdown", "size": "10"},
        ]})  # fmt: skip
    if path == "/drive/v3/files/doc0000000001/export":
        assert req.url.params["mimeType"] == "text/plain"
        return httpx.Response(200, content=b"The plan: ship it.")
    if path == "/drive/v3/files/txt0000000001":
        return httpx.Response(200, content=b"plain notes")
    if path == "/drive/v3/files/deep000000001":
        return httpx.Response(200, content=b"# Deep")
    return httpx.Response(404)


async def test_drive_folder_is_copied_read_only(app: FastAPI, owner: TestClient) -> None:
    _connect_drive(app)
    app.state.sync.google_transport = httpx.MockTransport(_drive)
    assert owner.get("/api/sync").json()["available"]["drive"] is True
    bad = owner.post("/api/sync", json={"kind": "drive", "folder": "x' or name contains '"})
    assert bad.status_code == 400 and "Drive folder id" in bad.json()["detail"]
    sid = owner.post("/api/sync", json={"kind": "drive", "folder": FOLDER, "name": "Work"}).json()[
        "id"
    ]
    res = await _sync(app, sid)
    assert res["status"] == "ok" and res["added"] == 3, res  # the photo is skipped
    assert set(_docs(app, sid)) == {"Plan.txt", "notes.txt", "Sub - deep.md"}
