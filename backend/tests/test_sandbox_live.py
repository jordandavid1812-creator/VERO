"""The Docker sandbox for local MCP programs, tested against a real Docker daemon.

Skipped where Docker isn't running. CI (GitHub's Linux runners have Docker) runs it on
every push. A small image with the MCP SDK and a probe server is built once; the probe
reports what the program inside can see and do.
"""

from __future__ import annotations

import importlib.metadata
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.test_extensions import start_owner, wait_status, write_json
from vero.config import Settings
from vero.main import create_app

DOCKER = shutil.which("docker")


def _docker_ready() -> bool:
    if DOCKER is None:
        return False
    try:
        done = subprocess.run([DOCKER, "info"], capture_output=True, timeout=30)  # noqa: S603
        return done.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


pytestmark = pytest.mark.skipif(not _docker_ready(), reason="Docker is not running here")

PROBE = """
import os, socket
from mcp.server.mcpserver import MCPServer

app = MCPServer("probe")


def attempt(fn):
    try:
        fn()
        return "allowed"
    except OSError:
        return "blocked"


@app.tool()
def report() -> str:
    def write_root():
        with open("/app/planted.txt", "w") as f:
            f.write("x")

    def write_shared():
        with open("/data/new.txt", "w") as f:
            f.write("x")

    def network():
        socket.create_connection(("1.1.1.1", 53), timeout=3).close()

    caps = next(
        (ln.split()[1] for ln in open("/proc/self/status") if ln.startswith("CapEff")), "?"
    )
    lines = [
        f"uid={os.getuid()}",
        f"write_root={attempt(write_root)}",
        f"write_tmp={attempt(lambda: open('/tmp/ok.txt', 'w').close())}",
        f"network={attempt(network)}",
        f"shared={open('/data/hello.txt').read().strip()}",
        f"write_shared={attempt(write_shared)}",
        f"token={os.environ.get('PROBE_TOKEN', '')}",
        f"vero_key={'ANTHROPIC_API_KEY' in os.environ}",
        f"caps={caps}",
    ]
    return chr(10).join(lines)


app.run("stdio")
"""


@pytest.fixture(scope="module")
def image(tmp_path_factory: pytest.TempPathFactory) -> str:
    ctx = tmp_path_factory.mktemp("probe-image")
    (ctx / "probe.py").write_text(PROBE, encoding="utf-8")
    version = importlib.metadata.version("mcp")
    (ctx / "Dockerfile").write_text(
        "FROM python:3.12-slim\n"
        f"RUN pip install --no-cache-dir mcp=={version}\n"
        "COPY probe.py /app/probe.py\n",
        encoding="utf-8",
    )
    tag = "vero-sandbox-probe:test"
    assert DOCKER is not None
    build = [DOCKER, "build", "-q", "-t", tag, str(ctx)]
    subprocess.run(build, check=True, timeout=900)  # noqa: S603
    return tag


def _report(app: FastAPI, c: TestClient) -> dict[str, str]:
    mgr = app.state.mcp
    out = c.portal.call(lambda: mgr.call("box", "report", {}))  # type: ignore[union-attr]
    return dict(line.split("=", 1) for line in str(out).splitlines() if "=" in line)


def test_sandboxed_program_is_locked_down(
    settings: Settings, image: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shared = tmp_path / "shared"
    shared.mkdir()
    (shared / "hello.txt").write_text("hello from the host\n", encoding="utf-8")
    shared.chmod(0o777)  # the container runs as nobody; only the mount decides access
    (shared / "hello.txt").chmod(0o644)
    monkeypatch.setenv("PROBE_SOURCE", "token-123")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "must-not-leak")
    server: dict[str, Any] = {
        "command": "python",
        "args": ["/app/probe.py"],
        "env": {"PROBE_TOKEN": "${PROBE_SOURCE}"},
        "sandbox": {"image": image, "volumes": [f"{shared}:/data"]},
        "tool_risk": {"report": "safe"},
        "timeout_seconds": 120,
    }
    write_json(settings.mcp_config_path, {"servers": {"box": server}})
    app = create_app(settings)
    for c in start_owner(app):
        data = wait_status(c, "box", "ready", timeout=120)
        assert data["sandboxed"] is True
        r = c.post("/api/mcp/approvals", json={"server": "box", "tool": "report", "approve": True})
        assert r.status_code == 200, r.text
        got = _report(app, c)
        assert got["uid"] == "65534"  # not root
        assert got["write_root"] == "blocked"  # read-only image
        assert got["write_tmp"] == "allowed"  # its own scratch space
        assert got["network"] == "blocked"  # no network by default
        assert got["shared"] == "hello from the host"  # listed folder, read-only
        assert got["write_shared"] == "blocked"
        assert got["token"] == "token-123"  # listed variable arrives
        assert got["vero_key"] == "False"  # Vero's own keys don't
        assert int(got["caps"], 16) == 0  # every capability dropped
        assert not (shared / "new.txt").exists()
