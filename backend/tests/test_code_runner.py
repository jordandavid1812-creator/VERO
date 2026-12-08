"""Code runner (python_run): the sandbox flags, who may run code without a click, and, against
a real Docker daemon, that the sandbox really holds: no network, time and memory limits, only
the chosen files, nothing written back except regular files of kept types."""

from __future__ import annotations

import io
import shutil
import subprocess
import zipfile
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.conftest import login, make_user
from tests.test_knowledge import attach, new_chat
from tests.test_sandbox_live import DOCKER, _docker_ready
from vero.agent.approvals import ApprovalBroker
from vero.agent.hook_config import default_hooks
from vero.agent.permissions import Rule
from vero.agent.runtime import ToolRuntime
from vero.agent.tools.base import ToolContext, ToolError, ToolSpec
from vero.agent.tools.code import (
    FILES_HEADER,
    PYTHON_RUN,
    PythonArgs,
    _collect,
    _run,
    build_code_args,
)
from vero.agent.tools.registry import operator_tools
from vero.config import Settings
from vero.models import Document, User

IMAGE = "vero-python-runner:1"


# -- the docker command -----------------------------------------------------------------------
def test_sandbox_flags(settings: Settings) -> None:
    argv = build_code_args(settings, "vero-code-" + "a" * 16, "/c", "/d", "/o")
    joined = " ".join(argv)
    for flag in (
        "--network none", "--read-only", "--cap-drop ALL", "--security-opt no-new-privileges",
        "--pids-limit 64", "--memory 1g", "--memory-swap 1g", "--cpus 1",
        "--ulimit fsize=10000000", "--rm", "--pull never",
        "type=bind,source=/c,target=/code,readonly", "type=bind,source=/d,target=/data,readonly",
        "type=bind,source=/o,target=/out",
    ):  # fmt: skip
        assert flag in joined, flag
    user = argv[argv.index("--user") + 1]
    assert not user.startswith("0:")
    assert "docker.sock" not in joined and "--privileged" not in joined and "--runtime" not in argv
    assert argv[-5:] == [IMAGE, "python", "-I", "-B", "/code/main.py"]
    gv = settings.model_copy(update={"code_runtime": "runsc"})
    assert argv_has(
        build_code_args(gv, "vero-code-" + "b" * 16, "/c", "/d", "/o"), "--runtime", "runsc"
    )
    with pytest.raises(ValueError):
        build_code_args(settings, "vero-code-" + "c" * 16, "/c,target=/etc", "/d", "/o")
    with pytest.raises(ValueError):
        build_code_args(settings, "evil; rm", "/c", "/d", "/o")


def argv_has(argv: list[str], flag: str, value: str) -> bool:
    return any(a == flag and argv[i + 1] == value for i, a in enumerate(argv[:-1]))


def test_off_unless_the_operator_turns_it_on(settings: Settings, monkeypatch: Any) -> None:
    import vero.agent.tools.registry as reg

    monkeypatch.setattr(reg, "docker_available", lambda: True)
    assert "python_run" not in operator_tools(settings)
    on = settings.model_copy(update={"enable_code_runner": True})
    assert "python_run" in operator_tools(on)
    monkeypatch.setattr(reg, "docker_available", lambda: False)
    assert "python_run" not in operator_tools(on)


def test_input_has_no_way_to_weaken_the_sandbox() -> None:
    PYTHON_RUN.validate({"code": "print(1)", "files": ["a.csv"]})
    for bad in ({"code": "x", "network": True}, {"code": "x", "image": "alpine"},
                {"code": "x", "files": [f"{i}.csv" for i in range(11)]}, {"code": ""}):  # fmt: skip
        with pytest.raises(Exception):  # noqa: B017 - any validation error
            PYTHON_RUN.validate(bad)


# -- approval -------------------------------------------------------------------------------
async def _stub(ctx: ToolContext, a: PythonArgs) -> str:
    return "ran"


STUB = ToolSpec("python_run", "stub", PythonArgs, "exec", _stub, external_content=True)


def _rt(app: FastAPI, mode: str, trusted: bool, rules: list[Rule] | None = None) -> ToolRuntime:
    with app.state.db.session() as db:
        uid = db.scalar(select(User.id).where(User.username == "owner"))
    assert uid
    ctx = ToolContext(
        user_id=uid, conversation_id="c" * 32, db=app.state.db, settings=app.state.settings
    )
    rt = ToolRuntime(
        ctx, {"python_run": STUB}, mode=mode,  # type: ignore[arg-type]
        rules=rules or [], hooks=default_hooks(), broker=ApprovalBroker(), approval_timeout=0.2,
        max_output_chars=5000, trusted_tools=frozenset({"python_run"}) if trusted else frozenset(),
    )  # fmt: skip
    rt.bind(lambda e: None)
    return rt


async def test_running_code_asks_unless_the_chat_is_trusted(
    app: FastAPI, owner: TestClient
) -> None:
    for mode in ("ask", "trusted"):  # even "trusted" mode asks before running code
        out, err = await _rt(app, mode, trusted=False).call("python_run", {"code": "1"}, "t")
        assert err and "did not approve" in out, mode
        rt = _rt(app, mode, trusted=True)
        rt.tainted = True  # an attached file was read: the sandbox is still the boundary
        out, err = await rt.call("python_run", {"code": "1"}, "t")
        assert not err and "ran" in out, mode
    # Read-only mode and the user's own "ask" rule are not overridden by the chat's trust.
    out, err = await _rt(app, "read_only", trusted=True).call("python_run", {"code": "1"}, "t")
    assert err and "Not allowed" in out
    ask = [Rule(effect="ask", tool="python_run", domain=None)]
    out, err = await _rt(app, "trusted", trusted=True, rules=ask).call(
        "python_run", {"code": "1"}, "t"
    )
    assert err and "did not approve" in out


def test_trust_is_per_chat_and_per_user(app: FastAPI, owner: TestClient) -> None:
    cid = new_chat(owner)
    assert owner.get(f"/api/chats/{cid}").json()["trust_code"] is False
    r = owner.patch(f"/api/chats/{cid}", json={"trust_code": True})
    assert r.status_code == 200 and r.json()["trust_code"] is True
    assert owner.get(f"/api/chats/{new_chat(owner)}").json()["trust_code"] is False
    make_user(app, "eve")
    assert (
        login(app, "eve").patch(f"/api/chats/{cid}", json={"trust_code": False}).status_code == 404
    )


# -- Excel files ----------------------------------------------------------------------------
def _xlsx() -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("xl/workbook.xml", "<workbook/>")
    return out.getvalue()


def test_excel_workbooks_attach_to_chats_only(owner: TestClient) -> None:
    cid = new_chat(owner)
    r = attach(owner, cid, "sales.xlsx", _xlsx())
    assert r.status_code == 201 and r.json()["status"] == "ready", r.text
    fake_zip = io.BytesIO()
    with zipfile.ZipFile(fake_zip, "w") as z:
        z.writestr("hello.txt", "not a workbook")
    assert attach(owner, cid, "x.xlsx", fake_zip.getvalue()).status_code == 400
    assert attach(owner, cid, "y.xlsx", b"MZ" + b"\x00" * 50).status_code == 400
    kb = owner.post("/api/knowledge", json={"name": "K"}).json()["id"]
    r = owner.post(f"/api/knowledge/{kb}/documents", params={"name": "s.xlsx"}, content=_xlsx())
    assert r.status_code == 400 and "chat" in r.json()["detail"]


def test_links_in_the_output_folder_are_not_followed(tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    secret = tmp_path / "secret.txt"
    secret.write_text("host secret")
    (out / "result.csv").write_text("a,b\n1,2\n")
    (out / "program.exe").write_bytes(b"MZ")
    try:
        (out / "leak.txt").symlink_to(secret)
    except OSError:
        pytest.skip("no symlink rights here")
    found, skipped = _collect(out)
    assert [n for n, _ in found] == ["result.csv"]
    assert any("leak.txt" in s for s in skipped) and any("program.exe" in s for s in skipped)
    assert all(b"host secret" not in d for _, d in found)


# -- the real sandbox -------------------------------------------------------------------------
def _image_ready() -> bool:
    if not _docker_ready():
        return False
    assert DOCKER
    have = subprocess.run([DOCKER, "image", "inspect", IMAGE], capture_output=True)  # noqa: S603
    return have.returncode == 0


live = pytest.mark.skipif(
    not _image_ready(), reason="needs Docker and the runner image (backend/sandbox/python-runner)"
)


@pytest.fixture
def run_ctx(app: FastAPI, owner: TestClient) -> tuple[ToolContext, str]:
    cid = new_chat(owner)
    with app.state.db.session() as db:
        uid = db.scalar(select(User.id).where(User.username == "owner"))
    assert uid
    s = app.state.settings.model_copy(
        update={"enable_code_runner": True, "code_timeout_seconds": 20, "code_memory": "256m"}
    )
    ctx = ToolContext(user_id=uid, conversation_id=cid, db=app.state.db, settings=s)
    ctx.extra["knowledge"] = app.state.knowledge
    return ctx, cid


async def _py(ctx: ToolContext, code: str, files: list[str] | None = None) -> tuple[int, str]:
    try:
        out = await _run(ctx, PythonArgs(code=code, files=files or []))
    finally:
        # Text files the run made are read in the background, on this test's loop.
        await ctx.extra["knowledge"].wait_idle()
    first, _, rest = out.partition("\n")
    return int(first.removeprefix("exit code ")), rest


@live
async def test_only_the_chosen_files_are_visible_and_read_only(
    run_ctx: tuple[ToolContext, str], owner: TestClient, app: FastAPI
) -> None:
    ctx, cid = run_ctx
    attach(owner, cid, "sales.csv", b"month,total\nJan,10\nFeb,32\n")
    attach(owner, cid, "private.csv", b"secret,1\n")
    other = new_chat(owner)
    attach(owner, other, "elsewhere.csv", b"x\n")
    code = f"""
import os, pandas as pd
print(sorted(os.listdir('/data')))
print(int(pd.read_csv('/data/sales.csv')['total'].sum()))
print(os.getuid())
for target in ('/data/sales.csv', '/data/new.txt', '/usr/x.txt'):
    try:
        open(target, 'a').write('x'); print('WROTE', target)
    except OSError as e:
        print('refused', target, e.errno)
print(os.path.exists({str(app.state.settings.data_dir)!r}))
"""
    code_rc, out = await _py(ctx, code, ["sales.csv"])
    assert code_rc == 0, out
    lines = out.splitlines()
    assert lines[0] == "['sales.csv']" and lines[1] == "42"
    assert lines[2] != "0" and "WROTE" not in out and out.count("refused") == 3
    assert lines[-1] == "False"  # Vero's storage folder isn't in the container
    with pytest.raises(ToolError, match=r"Not attached to this chat: elsewhere\.csv"):
        await _py(ctx, "print(1)", ["elsewhere.csv"])


@live
async def test_no_network(run_ctx: tuple[ToolContext, str]) -> None:
    ctx, _ = run_ctx
    code = """
import socket
for host in [('1.1.1.1', 53), ('8.8.8.8', 443), ('169.254.169.254', 80)]:
    try:
        socket.create_connection(host, timeout=3); print('CONNECTED', host)
    except OSError:
        print('blocked')
try:
    socket.getaddrinfo('example.com', 443); print('RESOLVED')
except OSError:
    print('no dns')
print([n for n in open('/proc/net/dev').read().split() if n.endswith(':')])
"""
    rc, out = await _py(ctx, code)
    assert rc == 0, out
    assert "CONNECTED" not in out and "RESOLVED" not in out and out.count("blocked") == 3
    assert "['lo:']" in out  # only the loopback interface exists


@live
async def test_time_limit_stops_the_program(run_ctx: tuple[ToolContext, str]) -> None:
    ctx, _ = run_ctx
    ctx.settings = ctx.settings.model_copy(update={"code_timeout_seconds": 5})
    with pytest.raises(ToolError, match="longer than 5 seconds"):
        await _py(ctx, "while True:\n    pass")
    assert DOCKER
    left = subprocess.run(  # noqa: S603, ASYNC221
        [DOCKER, "ps", "-a", "--filter", "name=vero-code-", "--format", "{{.Names}}"],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    assert left.stdout.strip() == ""  # the container was removed, not just the client


@live
async def test_memory_limit(run_ctx: tuple[ToolContext, str]) -> None:
    ctx, _ = run_ctx
    rc, out = await _py(ctx, "blocks = []\nwhile True:\n    blocks.append(bytearray(50_000_000))")
    assert rc == 137 and "more than 256m of memory" in out


@live
async def test_charts_come_back_and_big_or_odd_files_do_not(
    run_ctx: tuple[ToolContext, str], app: FastAPI
) -> None:
    ctx, cid = run_ctx
    code = """
import os
import matplotlib.pyplot as plt
plt.bar(['Jan', 'Feb'], [10, 32]); plt.title('Sales'); plt.savefig('chart.png')
open('summary.csv', 'w').write('month,total\\nJan,10\\nFeb,32\\n')
os.symlink('/etc/passwd', 'passwd.txt')
try:
    open('huge.txt', 'wb').write(b'x' * 20_000_000)
except OSError as e:
    print('too big', e.errno)
print('done')
"""
    rc, out = await _py(ctx, code)
    assert rc == 0 and "too big" in out and "done" in out, out
    files = out.split(FILES_HEADER, 1)[1]
    assert "chart.png (vero-file:" in files and "summary.csv (vero-file:" in files
    assert "passwd.txt (not a regular file)" in files and "huge.txt" in files
    with app.state.db.session() as db:
        docs = {
            d.name: d for d in db.scalars(select(Document).where(Document.conversation_id == cid))
        }
    assert docs["chart.png"].kind == "image" and docs["chart.png"].media_type == "image/png"
    assert "passwd.txt" not in docs and "huge.txt" not in docs
    assert not (app.state.settings.data_dir / "code-runs").exists() or not any(
        (app.state.settings.data_dir / "code-runs").iterdir()
    )  # the run's folders are removed


def test_runner_image_has_no_root_user() -> None:
    if not _image_ready():
        pytest.skip("needs the runner image")
    assert DOCKER and shutil.which("docker")
    user = subprocess.run(  # noqa: S603
        [DOCKER, "image", "inspect", IMAGE, "--format", "{{.Config.User}}"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()  # fmt: skip
    assert user == "65534:65534"
