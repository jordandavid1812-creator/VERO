"""M7: layered settings (default, server file, workspace, you) with provenance, locks and
limits; and read-only share links."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from alembic import command
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.conftest import login, make_user
from tests.test_chat import new_chat, send
from vero.config import Settings
from vero.migrate import alembic_config
from vero.models import Message, ShareLink, User, utcnow
from vero.services.prefs import (
    REGISTRY,
    PrefError,
    ServerLayer,
    WorkspaceEntry,
    parse_server_file,
    resolve_all,
    validate,
)


def item(c: TestClient, key: str) -> dict[str, Any]:
    data = c.get("/api/settings").json()
    return next(i for i in data["items"] if i["key"] == key)


def write_settings(settings: Settings, data: Any) -> None:
    path = settings.settings_file_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data) if not isinstance(data, str) else data, encoding="utf-8")


# -- the resolution rules ------------------------------------------------------------------
def test_layers_resolve_with_provenance() -> None:
    key = "appearance.accent"
    r = resolve_all(ServerLayer(), {}, {})[key]
    assert (r.value, r.source, r.locked_by) == ("night", "default", None)
    server = ServerLayer(defaults={key: "ocean"})
    assert resolve_all(server, {}, {})[key].source == "server"
    ws = {key: WorkspaceEntry(value="dusk", has_value=True)}
    assert resolve_all(server, ws, {})[key].value == "dusk"
    r = resolve_all(server, ws, {key: "ember"})[key]
    assert (r.value, r.source) == ("ember", "you")
    # A workspace lock beats your choice; a server lock beats the workspace.
    ws[key].locked = True
    r = resolve_all(server, ws, {key: "ember"})[key]
    assert (r.value, r.source, r.locked_by) == ("dusk", "workspace", "workspace")
    server.locked[key] = "ocean"
    r = resolve_all(server, ws, {key: "ember"})[key]
    assert (r.value, r.locked_by) == ("ocean", "server")


def test_limits_on_ordered_settings() -> None:
    key = "tools.permission_mode"
    ws = {key: WorkspaceEntry(max="ask")}
    r = resolve_all(ServerLayer(), ws, {key: "trusted"})[key]
    assert (r.value, r.max, r.max_by) == ("ask", "ask", "workspace")
    # Stricter choices are fine.
    assert resolve_all(ServerLayer(), ws, {key: "read_only"})[key].value == "read_only"
    # The strictest limit wins, wherever it comes from.
    server = ServerLayer(maxima={key: "read_only"})
    r = resolve_all(server, ws, {key: "ask"})[key]
    assert (r.value, r.max_by) == ("read_only", "server")
    # Personal choices don't apply to workspace-only settings.
    r = resolve_all(ServerLayer(), {}, {"sharing.links": "public"})["sharing.links"]
    assert r.value == "off"


def test_server_file_rules() -> None:
    layer = parse_server_file(
        {"defaults": {"appearance.accent": "ocean"}, "max": {"sharing.links": "members"}}
    )
    assert layer.defaults == {"appearance.accent": "ocean"}
    for bad, msg in [
        ([], "object"),
        ({"other": {}}, "unknown section"),
        ({"defaults": {"nope": 1}}, "unknown setting"),
        ({"locked": {"appearance.accent": "pink"}}, "choose one of"),
        ({"max": {"appearance.accent": "ocean"}}, "no order"),
    ]:
        with pytest.raises(PrefError, match=msg):
            parse_server_file(bad)


def test_value_checks() -> None:
    keys = REGISTRY["shortcuts.keys"]
    out = validate(keys, {"new_chat": "Mod+Shift+J", "help": ""})
    assert out["new_chat"] == "Mod+Shift+J" and out["help"] == "" and out["search"] == "Mod+K"
    for bad, msg in [
        ({"new_chat": "Mod+W"}, "browser"),
        ({"new_chat": "Mod+K"}, "two actions"),
        ({"launch": "Mod+J"}, "Unknown shortcut"),
        ({"new_chat": "Ctrl+Hyper+?"}, "understands"),
    ]:
        with pytest.raises(PrefError, match=msg):
            validate(keys, bad)
    with pytest.raises(PrefError, match="whole number"):
        validate(REGISTRY["sharing.max_days"], True)
    with pytest.raises(PrefError, match="not available"):
        validate(REGISTRY["chat.default_model"], "fake:echo", models=["claude:x"])
    assert validate(REGISTRY["chat.default_model"], None) is None


# -- the API -------------------------------------------------------------------------------
def test_people_change_their_own_layer(owner: TestClient) -> None:
    accent = item(owner, "appearance.accent")
    assert accent["value"] == "night" and accent["source"] == "default"
    assert accent["choices"] == ["night", "ocean", "dusk", "ember"]
    r = owner.put("/api/settings/appearance.accent", json={"value": "ocean"})
    assert r.status_code == 200, r.text
    accent = item(owner, "appearance.accent")
    assert (accent["value"], accent["source"], accent["mine"]) == ("ocean", "you", True)
    assert owner.put("/api/settings/appearance.accent", json={"value": "pink"}).status_code == 400
    assert owner.put("/api/settings/nope", json={"value": 1}).status_code == 400
    # Workspace-only settings can't be set personally.
    r = owner.put("/api/settings/sharing.links", json={"value": "public"})
    assert r.status_code == 400 and "owner" in r.json()["detail"]
    r = owner.put("/api/settings/chat.default_model", json={"value": "fake:echo"})
    assert r.status_code == 200 and item(owner, "chat.default_model")["value"] == "fake:echo"
    assert owner.delete("/api/settings/appearance.accent").status_code == 200
    assert item(owner, "appearance.accent")["source"] == "default"


def test_owner_sets_defaults_locks_and_limits(app: FastAPI, owner: TestClient) -> None:
    make_user(app, "member")
    m = login(app, "member")
    assert m.get("/api/settings").json()["server"] is None  # owner-only view
    r = m.put("/api/settings/workspace/appearance.accent", json={"value": "ocean"})
    assert r.status_code == 403

    r = owner.put("/api/settings/workspace/appearance.accent", json={"value": "dusk"})
    assert r.status_code == 200, r.text
    assert item(m, "appearance.accent")["source"] == "workspace"
    m.put("/api/settings/appearance.accent", json={"value": "ember"})
    assert item(m, "appearance.accent")["value"] == "ember"
    # Locked: the member's own choice no longer applies and can't be changed.
    owner.put("/api/settings/workspace/appearance.accent", json={"value": "dusk", "locked": True})
    got = item(m, "appearance.accent")
    assert (got["value"], got["locked_by"]) == ("dusk", "workspace")
    r = m.put("/api/settings/appearance.accent", json={"value": "night"})
    assert r.status_code == 403 and "locked by the owner" in r.json()["detail"]

    # A limit on permission mode: "ask" at most.
    m.put("/api/tools/mode", json={"mode": "trusted"})
    r = owner.put(
        "/api/settings/workspace/tools.permission_mode",
        json={"has_value": False, "max": "ask"},
    )
    assert r.status_code == 200, r.text
    assert m.get("/api/tools").json()["mode"] == "ask"
    got = item(m, "tools.permission_mode")
    assert (got["max"], got["max_by"]) == ("ask", "workspace")
    r = m.put("/api/tools/mode", json={"mode": "trusted"})
    assert r.status_code == 400 and "most allowed" in r.json()["detail"]
    assert m.put("/api/tools/mode", json={"mode": "read_only"}).status_code == 204
    # Removing the workspace entry gives everyone their own choice back.
    owner.delete("/api/settings/workspace/appearance.accent")
    assert item(m, "appearance.accent")["value"] == "ember"
    # A default looser than its own limit is refused; locking needs a value.
    r = owner.put(
        "/api/settings/workspace/sharing.links", json={"value": "public", "max": "members"}
    )
    assert r.status_code == 400
    r = owner.put(
        "/api/settings/workspace/sharing.links", json={"has_value": False, "locked": True}
    )
    assert r.status_code == 400


def test_server_file_is_applied_live_and_fails_closed(
    app: FastAPI, owner: TestClient, settings: Settings
) -> None:
    owner.put("/api/settings/appearance.accent", json={"value": "ocean"})
    write_settings(
        settings,
        {"defaults": {"appearance.text_size": "large"}, "locked": {"appearance.accent": "dusk"}},
    )
    got = item(owner, "appearance.accent")
    assert (got["value"], got["locked_by"]) == ("dusk", "server")
    assert item(owner, "appearance.text_size")["source"] == "server"
    # The owner can't override what the file locks.
    r = owner.put("/api/settings/workspace/appearance.accent", json={"value": "night"})
    assert r.status_code == 403 and "server" in r.json()["detail"]
    data = owner.get("/api/settings").json()["server"]
    assert data["error"] is None and data["locked"] == {"appearance.accent": "dusk"}

    # A broken file: every setting locked at its safe default, and the owner sees why.
    write_settings(settings, "{broken")
    data = owner.get("/api/settings").json()
    assert data["server"]["error"] and "settings.json" in data["server"]["error"]
    assert all(i["locked_by"] == "server" for i in data["items"])
    accent = next(i for i in data["items"] if i["key"] == "appearance.accent")
    assert accent["value"] == "night"
    assert item(owner, "tools.permission_mode")["value"] == "ask"
    settings.settings_file_path.unlink()
    assert item(owner, "appearance.accent")["value"] == "ocean"


def test_memory_switch_goes_through_settings(owner: TestClient) -> None:
    assert owner.put("/api/memory/settings", json={"enabled": False}).status_code == 204
    assert owner.get("/api/memory").json()["enabled"] is False
    got = item(owner, "memory.enabled")
    assert (got["value"], got["source"]) == (False, "you")


def test_existing_settings_are_carried_over(settings: Settings) -> None:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    url = settings.resolved_database_url
    cfg = alembic_config(url)
    command.upgrade(cfg, "0010")
    engine = sa.create_engine(url)
    with engine.begin() as conn:
        for uid, mode, memory in [("a" * 32, "trusted", 1), ("b" * 32, "ask", 0)]:
            conn.execute(
                sa.text(
                    "INSERT INTO users (id, username, password_hash, role, created_at, "
                    "recovery_codes, permission_mode, memory_enabled, disabled_skills) "
                    "VALUES (:id, :u, 'x', 'user', CURRENT_TIMESTAMP, '[]', :m, :mem, '[]')"
                ),
                {"id": uid, "u": uid[:5], "m": mode, "mem": memory},
            )
    command.upgrade(cfg, "head")
    with engine.begin() as conn:
        rows = dict(conn.execute(sa.text("SELECT id, preferences FROM users")).fetchall())
    engine.dispose()
    assert json.loads(rows["a" * 32]) == {"tools.permission_mode": "trusted"}
    assert json.loads(rows["b" * 32]) == {"memory.enabled": False}


# -- share links -----------------------------------------------------------------------------
def enable_sharing(owner: TestClient, scope: str = "members") -> None:
    r = owner.put("/api/settings/workspace/sharing.links", json={"value": scope})
    assert r.status_code == 200, r.text


def chat_with_messages(c: TestClient) -> str:
    cid = new_chat(c, model="fake:echo")
    send(c, cid, "Plan a picnic for Saturday")
    return cid


def token_of(url: str) -> str:
    return url.rsplit("/share/", 1)[1]


def test_sharing_is_off_until_the_owner_turns_it_on(owner: TestClient) -> None:
    cid = chat_with_messages(owner)
    r = owner.post(f"/api/chats/{cid}/shares", json={})
    assert r.status_code == 400 and "turned off" in r.json()["detail"]


def test_members_only_share_link(app: FastAPI, owner: TestClient) -> None:
    enable_sharing(owner)
    cid = chat_with_messages(owner)
    r = owner.post(f"/api/chats/{cid}/shares", json={"days": 7})
    assert r.status_code == 201, r.text
    link = r.json()
    assert link["scope"] == "members" and link["url"].startswith("http")
    token = token_of(link["url"])
    # Only a hash is stored.
    with app.state.db.session() as db:
        row = db.scalars(select(ShareLink)).one()
        assert token not in row.token_hash and len(row.token_hash) == 64
        assert (row.expires_at - row.created_at).days == 7
    # A later message is not part of the copy.
    send(owner, cid, "Also bring lemonade")

    anon = TestClient(app, base_url="https://testserver")
    r = anon.get(f"/api/share/{token}")
    assert r.status_code == 401
    assert "noindex" in r.headers["x-robots-tag"]
    make_user(app, "friend")
    friend = login(app, "friend")
    r = friend.get(f"/api/share/{token}")
    assert r.status_code == 200, r.text
    shared = r.json()
    assert shared["shared_by"] == "owner"
    text = " ".join(m["content"] for m in shared["messages"])
    assert "Plan a picnic" in text and "lemonade" not in text
    # The reply's reasoning summary stays private to its owner.
    assert "Considered:" not in r.text and all("reasoning" not in m for m in shared["messages"])
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["referrer-policy"] == "no-referrer"
    # Someone else can't share your chat, or revoke your link.
    assert friend.post(f"/api/chats/{cid}/shares", json={}).status_code == 404
    assert friend.delete(f"/api/shares/{link['id']}").status_code == 404
    assert friend.get("/api/shares").json() == []
    mine = owner.get("/api/shares").json()
    assert mine[0]["views"] == 1 and mine[0]["url"] is None
    # Revoked: gone.
    assert owner.delete(f"/api/shares/{link['id']}").status_code == 204
    assert friend.get(f"/api/share/{token}").status_code == 404


def test_public_links_expiry_and_turning_sharing_off(app: FastAPI, owner: TestClient) -> None:
    enable_sharing(owner, "public")
    owner.put("/api/settings/workspace/sharing.max_days", json={"value": 3})
    cid = chat_with_messages(owner)
    link = owner.post(f"/api/chats/{cid}/shares", json={"days": 30}).json()
    token = token_of(link["url"])
    anon = TestClient(app, base_url="https://testserver")
    assert anon.get(f"/api/share/{token}").status_code == 200
    with app.state.db.session() as db:
        row = db.scalars(select(ShareLink)).one()
        assert (row.expires_at - row.created_at).days == 3  # capped by the owner's limit
    # Narrowed to members: the existing public link now needs a sign-in.
    enable_sharing(owner, "members")
    assert anon.get(f"/api/share/{token}").status_code == 401
    # Turned off: every link stops working.
    enable_sharing(owner, "off")
    assert owner.get(f"/api/share/{token}").status_code == 404
    enable_sharing(owner, "public")
    # Expired.
    with app.state.db.session() as db:
        row = db.scalars(select(ShareLink)).one()
        row.expires_at = utcnow() - timedelta(minutes=1)
        db.commit()
    assert anon.get(f"/api/share/{token}").status_code == 404
    assert anon.get("/api/share/not-a-real-token").status_code == 404


def test_what_a_share_contains(app: FastAPI, owner: TestClient) -> None:
    enable_sharing(owner)
    cid = new_chat(owner, model="fake:tools")
    send(owner, cid, 'tool: calculator {"expression": "2+2"}')
    link = owner.post(f"/api/chats/{cid}/shares", json={}).json()
    shared = owner.get(f"/api/share/{token_of(link['url'])}").json()
    for m in shared["messages"]:
        assert set(m) == {"role", "content", "created_at", "attachments"}
    with app.state.db.session() as db:
        steps = db.scalars(select(Message.tool_steps).where(Message.role == "assistant")).one()
        assert steps  # the chat had tool steps; the share doesn't carry them
    # Temporary chats can't be shared.
    tmp = owner.post("/api/chats", json={"temporary": True}).json()["id"]
    send(owner, tmp, "secret plan")
    r = owner.post(f"/api/chats/{tmp}/shares", json={})
    assert r.status_code == 400 and "Temporary" in r.json()["detail"]


def test_owner_sees_and_revokes_everyones_links(app: FastAPI, owner: TestClient) -> None:
    enable_sharing(owner)
    make_user(app, "member")
    m = login(app, "member")
    cid = chat_with_messages(m)
    link = m.post(f"/api/chats/{cid}/shares", json={}).json()
    assert owner.get("/api/shares").json() == []
    everyone = owner.get("/api/shares?all=true").json()
    assert [(x["owner"], x["id"]) for x in everyone] == [("member", link["id"])]
    assert m.get("/api/shares?all=true").json()[0]["owner"] == "member"  # only their own
    assert owner.delete(f"/api/shares/{link['id']}").status_code == 204
    assert m.get(f"/api/share/{token_of(link['url'])}").status_code == 404
    with app.state.db.session() as db:
        assert db.scalars(select(User).where(User.username == "member")).one()


def test_deleting_a_chat_removes_its_links(app: FastAPI, owner: TestClient) -> None:
    enable_sharing(owner)
    cid = chat_with_messages(owner)
    link = owner.post(f"/api/chats/{cid}/shares", json={}).json()
    assert owner.delete(f"/api/chats/{cid}").status_code == 204
    assert owner.get(f"/api/share/{token_of(link['url'])}").status_code == 404
    assert owner.get("/api/shares").json() == []


def test_export_lists_share_links(owner: TestClient) -> None:
    enable_sharing(owner)
    cid = chat_with_messages(owner)
    owner.post(f"/api/chats/{cid}/shares", json={})
    owner.put("/api/settings/appearance.accent", json={"value": "ocean"})
    exp = owner.post("/api/account/export").json()
    assert exp["share_links"][0]["chat_id"] == cid
    assert exp["user"]["preferences"] == {"appearance.accent": "ocean"}
    assert "token" not in json.dumps(exp["share_links"])


def test_settings_file_path(tmp_path: Path) -> None:
    s = Settings(data_dir=tmp_path)
    assert s.settings_file_path == (tmp_path / "settings.json").resolve()


def test_a_mode_limit_switches_off_allow_rules(app: FastAPI, owner: TestClient) -> None:
    """An "allow all tools" rule would be Trusted mode under another name, so while the
    owner keeps someone's mode below Trusted their own allow rules don't count."""
    make_user(app, "member")
    m = login(app, "member")
    r = m.post("/api/tools/rules", json={"effect": "allow", "tool": "*"})
    assert r.status_code == 201
    cid = new_chat(m, model="fake:tools")
    chat = app.state.chat

    def effects() -> list[str]:
        with app.state.db.session() as db:
            uid = db.scalars(select(User.id).where(User.username == "member")).one()
            rt = chat._runtime(db, uid, cid, None)
            assert rt is not None
            return [r.effect for r in rt.rules]

    assert effects() == ["allow"] and m.get("/api/tools").json()["allow_rules"] is True
    owner.put(
        "/api/settings/workspace/tools.permission_mode", json={"has_value": False, "max": "ask"}
    )
    assert effects() == []
    assert m.get("/api/tools").json()["allow_rules"] is False
    r = m.post("/api/tools/rules", json={"effect": "allow", "tool": "notes_create"})
    assert r.status_code == 403 and "allow rules are switched off" in r.json()["detail"]
    # Stricter rules still work.
    r = m.post("/api/tools/rules", json={"effect": "deny", "tool": "web_fetch"})
    assert r.status_code == 201
    assert effects() == ["deny"]
    # A lock at Trusted leaves them on; removing the limit brings them back.
    owner.put(
        "/api/settings/workspace/tools.permission_mode", json={"value": "trusted", "locked": True}
    )
    assert sorted(effects()) == ["allow", "deny"]
    owner.delete("/api/settings/workspace/tools.permission_mode")
    assert sorted(effects()) == ["allow", "deny"]
