"""M6 follow-up: live reload of mcp.json and hooks.json, remote connections over HTTP
(with and without OAuth sign-in), resources, the Docker sandbox, hook time limits and
switching off shared skills."""

from __future__ import annotations

import time
from typing import Any
from urllib.parse import urlparse

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.conftest import login, make_user
from tests.mcp_demo_server import build as demo_server
from tests.mcp_http_server import HttpServer
from tests.test_chat import new_chat, send
from tests.test_extensions import actions, reply, start_owner, wait_status, write_json
from vero.agent.hook_config import build_hooks
from vero.config import Settings
from vero.main import create_app
from vero.mcp.config import McpConfigError, Sandbox, load_file, parse_volume
from vero.mcp.sandbox import docker_argv, docker_available
from vero.models import McpCredential


def wait_for(fn: Any, timeout: float = 10.0) -> Any:
    deadline = time.monotonic() + timeout
    while True:
        value = fn()
        if value or time.monotonic() > deadline:
            return value
        time.sleep(0.05)


@pytest.fixture
def fast_watch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("vero.mcp.manager.WATCH_SECONDS", 0.1)
    monkeypatch.setattr("vero.main.HOOKS_WATCH_SECONDS", 0.1)


# -- live reload --------------------------------------------------------------------------
def test_connection_file_changes_apply_without_restart(
    settings: Settings, fast_watch: None
) -> None:
    write_json(settings.mcp_config_path, {"servers": {"demo": {"command": "x"}}})
    app = create_app(settings)
    app.state.mcp.targets = {"demo": demo_server(), "second": demo_server()}
    for c in start_owner(app):
        wait_status(c, "demo", "ready")
        # Add a connection: picked up by the file watcher.
        write_json(
            settings.mcp_config_path,
            {"servers": {"demo": {"command": "x"}, "second": {"command": "y"}}},
        )
        names = wait_for(
            lambda c=c: (
                {s["name"] for s in c.get("/api/mcp").json()["servers"]} == {"demo", "second"}
            )
        )
        assert names
        wait_status(c, "second", "ready")
        # Remove one through the Reload button (same code path).
        write_json(settings.mcp_config_path, {"servers": {"second": {"command": "y"}}})
        r = c.post("/api/extensions/reload")
        assert r.status_code == 200, r.text
        assert [s["name"] for s in c.get("/api/mcp").json()["servers"]] == ["second"]
        # A broken file stops every connection and says why.
        settings.mcp_config_path.write_text("{oops", encoding="utf-8")
        c.post("/api/extensions/reload")
        data = c.get("/api/mcp").json()
        assert data["servers"] == [] and "not valid JSON" in data["error"]
        assert "extensions.reloaded" in actions(app)


def test_hooks_file_changes_apply_without_restart(settings: Settings, fast_watch: None) -> None:
    app = create_app(settings)
    for c in start_owner(app):
        assert c.get("/api/hooks").json()["loaded"] is False
        write_json(
            settings.hooks_config_path,
            {"user_prompt_submit": [{"match": "forbidden", "message": "No."}]},
        )
        assert wait_for(lambda c=c: c.get("/api/hooks").json()["loaded"])
        r = c.post(f"/api/chats/{new_chat(c)}/messages", json={"content": "a forbidden word"})
        assert r.status_code == 400 and r.json()["detail"] == "No."


# -- remote connections ---------------------------------------------------------------------
def test_remote_connection_over_http_with_resources(settings: Settings) -> None:
    with HttpServer(oauth=False) as srv:
        write_json(
            settings.mcp_config_path,
            {
                "servers": {
                    "remote": {
                        "url": srv.url,
                        "tool_risk": {
                            "whoami": "safe",
                            "@resources/list": "safe",
                            "@resources/read": "safe",
                        },
                    }
                }
            },
        )
        app = create_app(settings)
        for c in start_owner(app):
            data = wait_status(c, "remote", "ready")
            tools = {t["name"]: t for t in data["tools"]}
            assert set(tools) == {"whoami", "@resources/list", "@resources/read"}
            assert tools["@resources/read"]["tool"] == "mcp_remote__resources_read"
            for name in tools:
                body = {"server": "remote", "tool": name, "approve": True}
                assert c.post("/api/mcp/approvals", json=body).status_code == 200
            cid = new_chat(c, model="fake:tools")
            out = reply(send(c, cid, "tool: mcp_remote_whoami {}"))
            assert "anyone" in out
            out = reply(send(c, cid, "tool: mcp_remote__resources_list {}"))
            assert "notes://today" in out and "text/plain" in out
            out = reply(send(c, cid, 'tool: mcp_remote__resources_read {"uri": "notes://today"}'))
            assert "Buy milk. Call Ada." in out and "<untrusted_content" in out


def test_remote_connection_sign_in_with_oauth(settings: Settings) -> None:
    with HttpServer(oauth=True) as srv:
        write_json(
            settings.mcp_config_path,
            {
                "servers": {
                    "secure": {"url": srv.url, "auth": "oauth", "tool_risk": {"whoami": "safe"}}
                }
            },
        )
        app = create_app(settings)
        for c in start_owner(app):
            data = wait_status(c, "secure", "sign_in")
            assert data["auth"] == "oauth" and not data["signed_in"]
            url = data["sign_in_url"]
            assert url.startswith(srv.base + "/authorize")
            # Not anyone may finish a sign-in: a wrong state, and a non-owner, are refused.
            assert c.get("/api/mcp/oauth/callback?state=wrongstate&code=x").status_code == 400
            make_user(app, "member")
            m = login(app, "member")
            assert m.get("/api/mcp/oauth/callback?state=whatever&code=x").status_code == 403
            # The owner opens the address; the service sends the browser back to Vero.
            back = httpx.get(url, follow_redirects=False)
            assert back.status_code in (302, 303, 307)
            target = urlparse(back.headers["location"])
            assert target.path == "/api/mcp/oauth/callback"
            done = c.get(f"{target.path}?{target.query}", follow_redirects=False)
            assert done.status_code == 303 and done.headers["location"] == "/?connected=secure"
            data = wait_status(c, "secure", "ready")
            assert data["signed_in"] is True and data["sign_in_url"] is None
            assert "mcp.signed_in" in actions(app)
            # Tokens are stored encrypted.
            with app.state.db.session() as db:
                row = db.scalars(select(McpCredential)).one()
                token = next(iter(srv.auth.tokens)) if srv.auth else ""
                assert row.tokens and token and token not in row.tokens
            c.post(
                "/api/mcp/approvals", json={"server": "secure", "tool": "whoami", "approve": True}
            )
            cid = new_chat(c, model="fake:tools")
            assert "a signed-in client" in reply(send(c, cid, "tool: mcp_secure_whoami {}"))

        # After a restart the saved sign-in is used: no new sign-in needed.
        app2 = create_app(settings)
        with TestClient(app2, base_url="https://testserver") as c2:
            from tests.conftest import OWNER, with_csrf

            with_csrf(c2)
            c2.post("/api/auth/login", json=OWNER)
            with_csrf(c2)
            wait_status(c2, "secure", "ready")
            assert srv.auth is not None and srv.auth.authorized == 1
            # Signing out forgets the tokens and asks for a new sign-in.
            assert c2.post("/api/mcp/secure/sign-out").status_code == 202
            wait_status(c2, "secure", "sign_in")
            with app2.state.db.session() as db:
                # Tokens are gone (a fresh client registration for the new sign-in is fine).
                assert all(r.tokens is None for r in db.scalars(select(McpCredential)))


# -- sandbox ------------------------------------------------------------------------------
def test_docker_sandbox_flags() -> None:
    sb = Sandbox(
        image="node:22-slim",
        volumes=["/srv/shared:/data", "C:\\work:/work:rw"],
    )
    argv = docker_argv(sb, "npx", ["-y", "server", "/data"], ["API_TOKEN"])
    joined = " ".join(argv)
    for flag in (
        "--network none", "--read-only", "--cap-drop ALL", "--security-opt no-new-privileges",
        "--user 65534:65534", "--pids-limit 256", "--memory 512m",
        "--env API_TOKEN",
        "--mount type=bind,source=/srv/shared,target=/data,readonly",
        "--mount type=bind,source=C:\\work,target=/work",
    ):  # fmt: skip
        assert flag in joined, flag
    assert "C:\\work,target=/work,readonly" not in joined
    # Only the variable's name is on the command line; Docker reads the value itself.
    assert not any(a.startswith("API_TOKEN=") for a in argv)
    assert argv[argv.index("node:22-slim") :] == ["node:22-slim", "npx", "-y", "server", "/data"]
    assert "--network bridge" in " ".join(
        docker_argv(Sandbox(image="x", network=True), "a", [], [])
    )
    for bad in ("relative:/data", "/a:relative", "/a,b:/c", "/a:/b=c"):
        with pytest.raises(ValueError):
            parse_volume(bad)


def test_sandbox_config_rules(tmp_path: Any) -> None:
    p = tmp_path / "mcp.json"
    write_json(p, {"servers": {"a": {"url": "https://x", "sandbox": {"image": "i"}}}})
    with pytest.raises(McpConfigError, match="sandbox is for local programs"):
        load_file(p)
    write_json(p, {"servers": {"a": {"command": "x", "auth": "oauth"}}})
    with pytest.raises(McpConfigError, match="for remote servers"):
        load_file(p)
    write_json(p, {"servers": {"a": {"command": "x", "sandbox": {"image": "Bad Image"}}}})
    with pytest.raises(McpConfigError):
        load_file(p)


@pytest.mark.skipif(docker_available(), reason="checks the message shown without Docker")
def test_sandboxed_connection_without_docker_says_so(settings: Settings) -> None:
    write_json(
        settings.mcp_config_path,
        {"servers": {"boxed": {"command": "node", "sandbox": {"image": "node:22-slim"}}}},
    )
    app = create_app(settings)
    for c in start_owner(app):
        data = wait_status(c, "boxed", "error")
        assert data["sandboxed"] and "Docker, which is not installed" in data["error"]


# -- hook time limits ------------------------------------------------------------------------
async def test_slow_hook_rules_fail_closed(settings: Settings) -> None:
    from vero.agent.hooks import HookBlocked
    from vero.db import Database
    from vero.migrate import upgrade_to_head

    settings.data_dir.mkdir(parents=True, exist_ok=True)
    upgrade_to_head(settings.resolved_database_url)
    db = Database(settings.resolved_database_url)
    slow = "(a|aa)+$"
    write_json(
        settings.hooks_config_path,
        {
            "pre_tool_use": [{"match": slow, "action": "deny"}],
            "post_tool_use": [{"redact": slow}],
            "user_prompt_submit": [{"match": slow, "message": "Refused."}],
        },
    )
    reg, status = build_hooks(settings.hooks_config_path, db)
    assert status.error is None
    evil = "a" * 40 + "b"
    started = time.monotonic()
    assert await reg.run_pre_tool("calculator", {"expression": evil}) == ["deny"]
    with pytest.raises(HookBlocked):
        await reg.run_prompt(evil)
    out = await reg.run_post_tool("calculator", {}, evil)
    assert out.startswith("[Output withheld")
    assert time.monotonic() - started < 5
    # Normal text is fine, and long text is searched rather than refused.
    assert await reg.run_pre_tool("calculator", {"expression": "1+1"}) == [None]
    await reg.run_prompt("hello " * 50_000)
    db.engine.dispose()


# -- shared skills ---------------------------------------------------------------------------
def test_users_can_switch_off_a_shared_skill(
    app: FastAPI, owner: TestClient, settings: Settings
) -> None:
    from tests.test_chat import fake

    folder = settings.skills_path / "haiku"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        "---\ndescription: Answer as a haiku\n---\nUse 5-7-5 syllables.", encoding="utf-8"
    )
    c = owner
    r = c.put("/api/skills/shared/haiku", json={"enabled": False})
    assert r.status_code == 200 and r.json()["enabled"] is False
    assert c.put("/api/skills/shared/nope", json={"enabled": False}).status_code == 404
    cid = new_chat(c)
    send(c, cid, "/haiku cats")
    assert "5-7-5" not in fake(app).requests[-1].user_message
    # Only for this user.
    make_user(app, "other")
    o = login(app, "other")
    assert [s["enabled"] for s in o.get("/api/skills").json()["items"]] == [True]
    assert c.put("/api/skills/shared/haiku", json={"enabled": True}).json()["enabled"] is True
    send(c, cid, "/haiku cats")
    assert "5-7-5" in fake(app).requests[-1].user_message
