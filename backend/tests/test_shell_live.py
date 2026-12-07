"""The shell tool's sandbox, tested against a real Docker daemon.

Skipped where Docker isn't running; GitHub's Linux runners have Docker, so CI runs it.
Each check runs a real command through shell_run and looks at what the command inside
the container could see and do.
"""

from __future__ import annotations

import asyncio
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from tests.test_sandbox_live import DOCKER, _docker_ready
from vero.agent.tools.base import ToolContext, ToolError
from vero.agent.tools.files import workspace_for
from vero.agent.tools.shell import ShellArgs, _run, sandbox_user
from vero.config import Settings

pytestmark = pytest.mark.skipif(not _docker_ready(), reason="Docker is not running here")

IMAGE = "python:3.12-slim"
USER = "a" * 32


@pytest.fixture(scope="module", autouse=True)
def image() -> None:
    assert DOCKER
    have = subprocess.run([DOCKER, "image", "inspect", IMAGE], capture_output=True)  # noqa: S603
    if have.returncode != 0:
        subprocess.run([DOCKER, "pull", "-q", IMAGE], check=True, timeout=600)  # noqa: S603


@pytest.fixture
def ctx(tmp_path: Path) -> ToolContext:
    settings = Settings(
        data_dir=tmp_path,
        enable_shell_tool=True,
        shell_image=IMAGE,
        shell_timeout_seconds=20,
    )
    return ToolContext(user_id=USER, conversation_id="c" * 32, db=None, settings=settings)  # type: ignore[arg-type]


async def run(ctx: ToolContext, command: str) -> tuple[int, str]:
    out = await _run(ctx, ShellArgs(command=command))
    first, _, rest = out.partition("\n")
    return int(first.removeprefix("exit code ")), rest


async def test_runs_unprivileged_without_capabilities(ctx: ToolContext) -> None:
    code, out = await run(ctx, "id -u; grep CapEff /proc/self/status; echo ok")
    assert code == 0, out
    assert out.splitlines()[0] == str(sandbox_user()[0]) != "0"
    assert "0000000000000000" in out and out.rstrip().endswith("ok")


async def test_no_network(ctx: ToolContext) -> None:
    code, out = await run(
        ctx,
        "python -c \"import socket; socket.create_connection(('1.1.1.1', 53), timeout=3)\"",
    )
    assert code != 0
    assert "Network is unreachable" in out or "OSError" in out, out


async def test_root_is_read_only_and_tmp_is_noexec(ctx: ToolContext) -> None:
    code, out = await run(ctx, "touch /etc/planted")
    assert code != 0 and "Read-only file system" in out
    code, out = await run(ctx, "cp /bin/true /tmp/t && /tmp/t")
    assert code != 0 and "Permission denied" in out, out


async def test_workspace_is_the_only_lasting_place(ctx: ToolContext) -> None:
    code, out = await run(ctx, "echo kept > /workspace/note.txt && echo lost > /tmp/gone.txt")
    assert code == 0, out
    ws = workspace_for(ctx.settings.workspace_root, USER)
    assert (ws / "note.txt").read_text().strip() == "kept"
    code, out = await run(ctx, "cat /workspace/note.txt; ls /tmp")
    assert "kept" in out and "gone.txt" not in out


async def test_limits_apply(ctx: ToolContext) -> None:
    code, out = await run(ctx, "cat /sys/fs/cgroup/pids.max /sys/fs/cgroup/memory.max")
    assert code == 0, out
    pids, memory = out.split()[:2]
    assert pids == "128" and int(memory) == 512 * 1024 * 1024


async def still_running(marker: str, wait: bool = True) -> bool:
    """Whether a container whose command contains marker is running (waiting up to 10 s
    for it to go away, unless wait is False)."""
    assert DOCKER
    for _ in range(20 if wait else 1):
        ps = await asyncio.create_subprocess_exec(
            DOCKER, "ps", "--no-trunc", "--format", "{{.Command}}",
            stdout=asyncio.subprocess.PIPE,
        )  # fmt: skip
        if marker not in (await ps.communicate())[0].decode():
            return False
        if wait:
            await asyncio.sleep(0.5)
    return True


async def test_timeout_stops_the_container(ctx: ToolContext) -> None:
    ctx.settings = ctx.settings.model_copy(update={"shell_timeout_seconds": 3})
    marker = f"vero-timeout-{time.monotonic_ns()}"
    with pytest.raises(ToolError, match="Timed out"):
        await run(ctx, f"echo {marker} >/dev/null; sleep 120")
    assert not await still_running(marker), "the container kept running after the time limit"


async def test_stop_ends_the_command(ctx: ToolContext) -> None:
    # Pressing Stop cancels the tool call; the command in the container must end too.
    marker = f"vero-cancel-{time.monotonic_ns()}"
    task = asyncio.create_task(run(ctx, f"echo {marker} >/dev/null; sleep 120"))
    for _ in range(40):
        if await still_running(marker, wait=False):
            break
        await asyncio.sleep(0.25)
    else:
        pytest.fail("the command never started")
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not await still_running(marker), "the container kept running after Stop"


def test_docker_is_on_path() -> None:
    assert shutil.which("docker")
