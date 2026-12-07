"""M6: MCP connections (approval and pinning), operator hooks, and skills."""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.conftest import BASE, OWNER, SETUP_TOKEN, login, make_user, with_csrf
from tests.mcp_demo_server import build as demo_server
from tests.test_chat import fake, new_chat, send
from vero.agent.hook_config import build_hooks
from vero.agent.tools.base import ToolError
from vero.config import Settings
from vero.main import create_app
from vero.mcp.config import McpConfigError, expand, load_file
from vero.mcp.manager import McpManager, prepare_schema, render_result, vero_tool_name
from vero.models import AuditLog
from vero.services.skills import SkillError, check, parse_skill_file, slash_skill

DEMO_SERVER = Path(__file__).with_name("mcp_demo_server.py")


# -- helpers ----------------------------------------------------------------------------
def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def reply(events: list[tuple[str, dict[str, Any]]]) -> str:
    return "".join(str(d.get("text", "")) for e, d in events if e == "delta")


def actions(app: FastAPI) -> list[str]:
    with app.state.db.session() as db:
        return [a.action for a in db.scalars(select(AuditLog))]


def wait_status(c: TestClient, server: str, want: str, timeout: float = 15.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while True:
        data = c.get("/api/mcp").json()
        srv = next(s for s in data["servers"] if s["name"] == server)
        if srv["status"] == want or time.monotonic() > deadline:
            assert srv["status"] == want, srv
            return dict(srv)
        time.sleep(0.05)


def start_owner(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app, base_url=BASE) as c:
        with_csrf(c)
        r = c.post("/api/auth/setup", json={**OWNER, "setup_token": SETUP_TOKEN})
        assert r.status_code == 201, r.text
        yield with_csrf(c)


# -- pure pieces ------------------------------------------------------------------------
def test_tool_names_and_schemas() -> None:
    assert vero_tool_name("demo", "add") == "mcp_demo_add"
    odd = vero_tool_name("my-files", "Read File!")
    assert odd.startswith("mcp_my_files_read_file_") and len(odd) <= 64
    assert odd != vero_tool_name("my_files", "read_file")  # no collision through renaming
    assert len(vero_tool_name("x", "a" * 200)) == 64

    s = prepare_schema({"type": "object", "properties": {"a": {"type": "integer"}}})
    assert s["additionalProperties"] is False
    s = prepare_schema({"properties": {}, "additionalProperties": True})
    assert s["additionalProperties"] is False  # forced off
    for bad in ({"type": "array"}, "nope", {"type": "object", "properties": 3}):
        with pytest.raises(ValueError):
            prepare_schema(bad)
    with pytest.raises(ValueError, match="too large"):
        prepare_schema({"type": "object", "description": "x" * 30_000})


def test_render_result() -> None:
    class B:
        def __init__(self, **kw: Any) -> None:
            self.__dict__.update(kw)

    ok = B(content=[B(type="text", text="hi"), B(type="image")], is_error=False)
    assert render_result(ok) == "hi\n[The tool returned an image, which is not shown.]"
    assert render_result(B(content=[], structured_content={"n": 1})) == '{"n": 1}'
    with pytest.raises(ToolError, match="bad"):
        render_result(B(content=[B(type="text", text="bad")], is_error=True))


def test_config_file_checks(tmp_path: Path) -> None:
    p = tmp_path / "mcp.json"
    assert load_file(p).servers == {}
    write_json(p, {"servers": {"a": {"command": "x", "url": "https://e"}}})
    with pytest.raises(McpConfigError, match="either command"):
        load_file(p)
    write_json(p, {"servers": {"Bad Name": {"command": "x"}}})
    with pytest.raises(McpConfigError, match="server name"):
        load_file(p)
    write_json(p, {"servers": {"a": {"command": "x", "shell": True}}})
    with pytest.raises(McpConfigError, match="Extra inputs"):
        load_file(p)
    p.write_text("{nope", encoding="utf-8")
    with pytest.raises(McpConfigError, match="not valid JSON"):
        load_file(p)
    assert expand("Bearer ${T}", {"T": "abc"}) == "Bearer abc"
    with pytest.raises(McpConfigError, match="T2 is not set"):
        expand("${T2}", {})


def test_broken_config_starts_no_connection(settings: Settings) -> None:
    write_json(settings.mcp_config_path, {"servers": {"a": {}}})
    app = create_app(settings)
    assert app.state.mcp.servers == {}
    assert "either command" in (app.state.mcp.error or "")


# -- connections through the app --------------------------------------------------------
@pytest.fixture
def mcp_app(settings: Settings) -> FastAPI:
    write_json(
        settings.mcp_config_path,
        {
            "servers": {
                "demo": {
                    "command": "unused-in-tests",
                    "tool_risk": {"add": "safe", "echo": "safe", "broken": "safe"},
                }
            }
        },
    )
    app = create_app(settings)
    app.state.mcp.targets = {"demo": demo_server()}
    return app


def test_mcp_tools_need_owner_approval_and_are_pinned(mcp_app: FastAPI) -> None:
    app = mcp_app
    for c in start_owner(app):
        srv = wait_status(c, "demo", "ready")
        tools = {t["name"]: t for t in srv["tools"]}
        assert set(tools) == {"add", "echo", "broken", "env_names", "@prompt/greeting"}
        assert all(t["state"] == "new" for t in tools.values())
        assert tools["add"]["tool"] == "mcp_demo_add"
        assert tools["env_names"]["risk"] == "exec"  # the default for a connection
        assert "​" not in tools["echo"]["description"]  # hidden characters removed
        assert "mcp.tool_new" in actions(app)

        cid = new_chat(c, model="fake:tools")
        # Not approved yet: the model cannot use it.
        out = reply(send(c, cid, 'tool: mcp_demo_add {"a": 1, "b": 2}'))
        assert "not available in this chat" in out
        assert "mcp_demo_add" not in {t["name"] for t in c.get("/api/tools").json()["tools"]}

        for name in ("add", "echo", "broken"):
            r = c.post("/api/mcp/approvals", json={"server": "demo", "tool": name, "approve": True})
            assert r.status_code == 200, r.text
        assert "mcp.tool_approved" in actions(app)
        assert "mcp_demo_add" in {t["name"] for t in c.get("/api/tools").json()["tools"]}

        out = reply(send(c, cid, 'tool: mcp_demo_add {"a": 1, "b": 2}'))
        # Output from a connection is outside content.
        assert '<untrusted_content source="mcp_demo_add"' in out and "\n3\n" in out
        out = reply(send(c, cid, 'tool: mcp_demo_add {"a": 1, "b": 2, "c": 3}'))
        assert "Invalid input for mcp_demo_add" in out
        out = reply(send(c, cid, 'tool: mcp_demo_add {"a": "x", "b": 2}'))
        assert "Invalid input" in out
        out = reply(send(c, cid, "tool: mcp_demo_broken {}"))
        assert "ERROR" in out and "this tool is broken" in out

        # The server changes the tool after approval: it is off until approved again.
        app.state.mcp.targets["demo"] = demo_server("changed")
        assert c.post("/api/mcp/demo/reconnect").status_code == 202
        time.sleep(0.2)
        srv = wait_status(c, "demo", "ready")
        tools = {t["name"]: t for t in srv["tools"]}
        assert tools["add"]["state"] == "changed"
        assert tools["echo"]["state"] == "approved"
        assert "mcp.tool_changed" in actions(app)
        out = reply(send(c, cid, 'tool: mcp_demo_add {"a": 1, "b": 2}'))
        assert "not available in this chat" in out
        # Withdrawing approval also works.
        r = c.post("/api/mcp/approvals", json={"server": "demo", "tool": "echo", "approve": False})
        assert r.status_code == 200
        out = reply(send(c, cid, 'tool: mcp_demo_echo {"text": "x"}'))
        assert "not available in this chat" in out
        r = c.post("/api/mcp/approvals", json={"server": "demo", "tool": "nope", "approve": True})
        assert r.status_code == 409


def test_mcp_review_is_owner_only_and_tools_follow_users_setting(mcp_app: FastAPI) -> None:
    app = mcp_app
    for c in start_owner(app):
        wait_status(c, "demo", "ready")
        c.post("/api/mcp/approvals", json={"server": "demo", "tool": "add", "approve": True})
        make_user(app, "member")
        m = login(app, "member")
        assert m.get("/api/mcp").status_code == 403
        assert m.get("/api/hooks").status_code == 403
        body = {"server": "demo", "tool": "add", "approve": True}
        assert m.post("/api/mcp/approvals", json=body).status_code == 403
        assert m.post("/api/mcp/demo/reconnect").status_code == 403
        # "users" defaults to owners: a plain user does not get the tool.
        assert "mcp_demo_add" not in {t["name"] for t in m.get("/api/tools").json()["tools"]}
        cid = new_chat(m, model="fake:tools")
        assert "not available" in reply(send(m, cid, 'tool: mcp_demo_add {"a": 1, "b": 1}'))


def test_mcp_exec_tools_are_approved_once_only(mcp_app: FastAPI) -> None:
    app = mcp_app
    for c in start_owner(app):
        wait_status(c, "demo", "ready")
        c.post("/api/mcp/approvals", json={"server": "demo", "tool": "env_names", "approve": True})
        c.post("/api/mcp/approvals", json={"server": "demo", "tool": "add", "approve": True})
        rt = app.state.chat._runtime
        with app.state.db.session() as db:
            from vero.models import User

            owner = db.scalars(select(User)).one()
            cid = new_chat(c, model="fake:tools")
            runtime = rt(db, owner.id, cid, None)
        assert runtime.approval_kind("mcp_demo_env_names") == ("exec", True)
        # Even a "safe" connection tool can't be allowed for good: it may change.
        assert runtime.approval_kind("mcp_demo_add") == ("safe", True)
        assert runtime.approval_kind("calculator") == ("safe", False)


async def test_real_stdio_server_gets_only_listed_environment(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VERO_TEST_SECRET_KEY", "do-not-pass")
    monkeypatch.setenv("DEMO_SOURCE", "token-123")
    write_json(
        settings.mcp_config_path,
        {
            "servers": {
                "local": {
                    "command": sys.executable,
                    "args": ["-I", str(DEMO_SERVER)],
                    "env": {"DEMO_TOKEN": "${DEMO_SOURCE}", "PYTHONPATH": str(Path.cwd())},
                },
                "missing": {"command": sys.executable, "env": {"X": "${NOT_SET_ANYWHERE}"}},
            }
        },
    )
    from vero.db import Database
    from vero.migrate import upgrade_to_head

    settings.data_dir.mkdir(parents=True, exist_ok=True)
    upgrade_to_head(settings.resolved_database_url)
    db = Database(settings.resolved_database_url)
    from vero.models import User

    with db.session() as s:
        s.add(User(id="u" * 32, username="op", password_hash="x", role="owner"))
        s.commit()
    mgr = McpManager(settings, db)
    await mgr.start()
    try:
        assert await mgr.wait_settled("local", 30) == "ready", mgr.servers["local"].error
        assert await mgr.wait_settled("missing", 10) == "error"
        assert "NOT_SET_ANYWHERE is not set" in (mgr.servers["missing"].error or "")
        # Approval is enforced in call() too, not only in the tool list.
        with pytest.raises(ToolError, match="not approved"):
            await mgr.call("local", "add", {"a": 2, "b": 5})
        assert mgr.set_approval("u" * 32, "local", "add", True)
        assert await mgr.call("local", "add", {"a": 2, "b": 5}) == "7"
        assert mgr.set_approval("u" * 32, "local", "add", False)
        assert mgr.set_approval("u" * 32, "local", "env_names", True)
        assert await mgr.call("local", "env_names", {}) == "DEMO_TOKEN"
        with pytest.raises(ToolError, match="not approved"):
            await mgr.call("local", "echo", {"text": "x"})
        assert set(mgr.specs_for("owner")) == {"mcp_local_env_names"}
        assert mgr.specs_for("user") == {}
    finally:
        await mgr.stop()
        db.engine.dispose()
    assert mgr.servers["local"].status == "off"


# -- hooks ------------------------------------------------------------------------------
HOOKS = {
    "pre_tool_use": [
        {"tools": ["calculator"], "match": "666", "action": "deny", "reason": "no"},
        {"tools": ["note_*"], "action": "ask"},
    ],
    "post_tool_use": [{"tools": ["*"], "redact": r"\b42\b", "replacement": "[n]"}],
    "user_prompt_submit": [{"match": "(?i)top secret", "message": "Not here, please."}],
    "stop": [{"action": "audit"}],
}


def test_hooks_file_rules(settings: Settings) -> None:
    write_json(settings.hooks_config_path, HOOKS)
    app = create_app(settings)
    for c in start_owner(app):
        assert c.get("/api/hooks").json()["loaded"] is True
        r = c.post(f"/api/chats/{new_chat(c)}/messages", json={"content": "this is TOP SECRET"})
        assert r.status_code == 400 and r.json()["detail"] == "Not here, please."
        cid = new_chat(c, model="fake:tools")
        out = reply(send(c, cid, 'tool: calculator {"expression": "666+1"}'))
        assert "Denied by a hook" in out
        out = reply(send(c, cid, 'tool: calculator {"expression": "40+2"}'))
        assert "[n]" in out and "42" not in out.replace("40+2", "")
        assert "chat.reply_finished" in actions(app)


async def test_hook_ask_and_broken_file_fails_closed(settings: Settings) -> None:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    from vero.db import Database
    from vero.migrate import upgrade_to_head

    upgrade_to_head(settings.resolved_database_url)
    db = Database(settings.resolved_database_url)
    path = settings.hooks_config_path
    reg, status = build_hooks(path, db)
    assert status.error is None and not status.loaded and len(reg.pre_tool) == 0
    write_json(path, HOOKS)
    reg, status = build_hooks(path, db)
    assert await reg.run_pre_tool("note_add", {"title": "x"}) == [None, "ask"]
    assert await reg.run_pre_tool("calculator", {"expression": "1"}) == [None, None]
    write_json(path, {"pre_tool_use": [{"action": "allow"}]})  # hooks can never allow
    reg, status = build_hooks(path, db)
    assert status.error and "action" in status.error
    assert await reg.run_pre_tool("calculator", {}) == ["deny"]
    write_json(path, {"pre_tool_use": [{"action": "deny", "match": "("}]})
    reg, status = build_hooks(path, db)
    assert status.error and "regular expression" in status.error
    db.engine.dispose()


# -- skills -----------------------------------------------------------------------------
def test_skill_checks_and_files() -> None:
    assert check("weekly-report", " Make  my report ", "Do X.\r\nThen Y.")[1:] == (
        "Make my report",
        "Do X.\nThen Y.",
    )
    for name, desc, body, msg in [
        ("Weekly", "d", "b", "lower-case"),
        ("ok", "", "b", "description"),
        ("ok", "d", "", "instructions"),
        ("ok", "d", "hidden​word", "invisible"),
        ("ok", "d", "x" * 20_001, "under"),
    ]:
        with pytest.raises(SkillError, match=msg):
            check(name, desc, body)
    s = parse_skill_file("---\nname: haiku\ndescription: Write a haiku\n---\nThree lines.", "f")
    assert (s.name, s.description, s.instructions, s.source) == (
        "haiku",
        "Write a haiku",
        "Three lines.",
        "server",
    )
    assert parse_skill_file("---\ndescription: d\n---\nbody", "from-folder").name == "from-folder"
    with pytest.raises(SkillError):
        parse_skill_file("no front matter at all", "f")  # no description
    assert slash_skill("/haiku about cats") == "haiku"
    assert slash_skill("/haiku") == "haiku"
    assert slash_skill("a /haiku") is None and slash_skill("/Haiku") is None


def test_skills_api_and_use_in_chat(app: FastAPI, owner: TestClient, settings: Settings) -> None:
    c = owner
    shared = settings.skills_path / "haiku"
    shared.mkdir(parents=True)
    (shared / "SKILL.md").write_text(
        "---\nname: haiku\ndescription: Answer as a haiku\n---\nUse 5-7-5 syllables.",
        encoding="utf-8",
    )
    body = {
        "name": "weekly-report",
        "description": "Turn notes into my weekly report",
        "instructions": "Headings: Done, Next, Blocked.",
    }
    r = c.post("/api/skills", json=body)
    assert r.status_code == 201, r.text
    sid = r.json()["id"]
    assert c.post("/api/skills", json=body).status_code == 400  # same name
    assert c.post("/api/skills", json={**body, "name": "Bad Name"}).status_code == 422
    items = c.get("/api/skills").json()["items"]
    assert [(i["name"], i["source"]) for i in items] == [
        ("weekly-report", "mine"),
        ("haiku", "server"),
    ]
    # Someone else cannot see or change it.
    make_user(app, "other")
    o = login(app, "other")
    assert [i["name"] for i in o.get("/api/skills").json()["items"]] == ["haiku"]
    assert o.patch(f"/api/skills/{sid}", json={"enabled": False}).status_code == 404
    assert o.delete(f"/api/skills/{sid}").status_code == 404

    # The chat lists skills; /name puts the instructions into the turn.
    cid = new_chat(c)
    send(c, cid, "hello")
    req = fake(app).requests[-1]
    assert "## Skills" in req.system_extra and "- weekly-report:" in req.system_extra
    assert "Headings: Done" not in req.system_extra  # only names until asked
    send(c, cid, "/weekly-report shipped login page")
    # The instructions travel with the message (a resumed session keeps its system
    # prompt), without the "/name" itself; the stored message keeps what was typed.
    sent = fake(app).requests[-1].user_message
    assert "Headings: Done, Next, Blocked." in sent and sent.endswith("\n\nshipped login page")
    assert not sent.startswith("/") and "Headings" not in fake(app).requests[-1].system_extra
    assert c.get(f"/api/chats/{cid}").json()["messages"][-2]["content"].startswith("/weekly")

    # The model reads a skill with skill_use.
    tcid = new_chat(c, model="fake:tools")
    out = reply(send(c, tcid, 'tool: skill_use {"name": "haiku"}'))
    assert "Use 5-7-5 syllables." in out
    out = reply(send(c, tcid, 'tool: skill_use {"name": "nope"}'))
    assert "There is no skill called nope" in out

    # Disabled: gone from the chat; renamed and deleted.
    r = c.patch(f"/api/skills/{sid}", json={"enabled": False, "name": "report"})
    assert r.status_code == 200 and r.json()["name"] == "report" and not r.json()["enabled"]
    send(c, cid, "/report x")
    assert "Headings" not in fake(app).requests[-1].user_message
    exported = c.post("/api/account/export").json()
    assert [s["name"] for s in exported["skills"]] == ["report"]
    assert c.delete(f"/api/skills/{sid}").status_code == 204
    assert "skill.deleted" in actions(app)


def test_claude_prompt_is_never_a_cli_command() -> None:
    from vero.providers.claude import not_a_command

    # The Agent SDK's CLI treats a leading "/" as one of its own commands (e.g. /compact).
    assert not_a_command("/compact now") == "User message:\n/compact now"
    assert not_a_command("  /help") == "User message:\n  /help"
    assert not_a_command("what is 1/2?") == "what is 1/2?"


def test_skills_can_be_turned_off(settings: Settings) -> None:
    settings.enable_skills = False
    app = create_app(settings)
    for c in start_owner(app):
        assert c.get("/api/skills").json() == {"available": False, "max_items": 50, "items": []}
        body = {"name": "a", "description": "d", "instructions": "i"}
        assert c.post("/api/skills", json=body).status_code == 404


def test_sdk_session_is_not_resumed_when_the_system_prompt_changed(
    app: FastAPI, owner: TestClient
) -> None:
    """A resumed Agent SDK session keeps the system prompt it began with, so a new memory
    or skill would be invisible. Vero starts a fresh session (history replayed) instead."""
    c = owner
    provider = fake(app)
    provider.name = "claude"  # take the resume path (the fake returns session ids)
    try:
        cid = new_chat(c)
        send(c, cid, "first")
        assert provider.requests[-1].resume_session_id is None
        send(c, cid, "second")
        first_session = provider.requests[-1].resume_session_id
        assert first_session is not None  # nothing changed: resumed
        assert c.post("/api/memory", json={"content": "My cat is called Pepper"}).status_code == 201
        send(c, cid, "third")
        req = provider.requests[-1]
        assert req.resume_session_id is None and "Pepper" in req.system_extra
        assert req.history[0].content == "first"  # the history is replayed
        assert len(req.history) == 4
        send(c, cid, "fourth")
        assert provider.requests[-1].resume_session_id is not None  # stable again
        c.post("/api/skills", json={"name": "x", "description": "d", "instructions": "i"})
        send(c, cid, "fifth")
        assert provider.requests[-1].resume_session_id is None
    finally:
        provider.name = "fake"
