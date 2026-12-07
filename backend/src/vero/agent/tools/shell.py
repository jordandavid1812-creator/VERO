"""shell_run (OFF by default: VERO_ENABLE_SHELL_TOOL=true, and Docker must be available).

Each command runs in a fresh, throwaway container:
  --network none, --read-only root filesystem, a small /tmp tmpfs, --cap-drop ALL,
  no-new-privileges, an unprivileged uid, CPU/memory/pids limits, a wall-clock timeout,
  and only the user's workspace mounted (at /workspace).
Each container gets a unique name, so when the time limit runs out the container itself
is removed (killing only the docker client would leave the command running).
The tool's input is just {command}: there is no field through which the model could ask
for network access or a weaker sandbox, and unknown fields are rejected.

A denylist of obviously destructive commands is checked first. It is defense in depth
only: the container is the real boundary.

Not available under docker compose: giving the API container the host's Docker socket
would hand it root on the host, so the compose file does not do that (see SECURITY.md).
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import secrets
import shutil

from pydantic import Field

from vero.agent.tools.base import ToolArgs, ToolContext, ToolError, ToolSpec
from vero.agent.tools.files import workspace_for
from vero.config import Settings

MAX_OUTPUT = 20_000

_DENY = [
    (re.compile(r"\brm\s+(-[a-zA-Z]*\s+)*-[a-zA-Z]*[rR][a-zA-Z]*\s+(-[a-zA-Z]+\s+)*(/|/\*|~|\$HOME)(\s|$)"),
     "recursive delete of / or home"),
    (re.compile(r"\bmkfs(\.\w+)?\b"), "formatting a filesystem"),
    (re.compile(r"\bdd\b[^|;&]*\bof=/dev/"), "writing to a raw device"),
    (re.compile(r":\s*\(\s*\)\s*\{[^}]*:\s*\|\s*:\s*&"), "fork bomb"),
    (re.compile(r"\b(shutdown|reboot|halt|poweroff)\b"), "power control"),
    (re.compile(r"\b(curl|wget)\b[^|;&]*\|\s*(ba|z|da)?sh\b"), "piping a download into a shell"),
    (re.compile(r"\bchmod\s+(-[a-zA-Z]*\s+)*-?[a-zA-Z]*R[a-zA-Z]*\s+[0-7]*7[0-7]*\s+/(\s|$)"),
     "recursive chmod of /"),
    (re.compile(r">\s*/dev/sd[a-z]"), "writing to a disk device"),
    (re.compile(r"\b(nsenter|chroot|mount|umount)\b"), "namespace or mount manipulation"),
    (re.compile(r"/var/run/docker\.sock|\bdocker\b"), "container escape attempts"),
]  # fmt: skip


def denied_reason(command: str) -> str | None:
    for pattern, why in _DENY:
        if pattern.search(command):
            return why
    return None


def docker_available() -> bool:
    return shutil.which("docker") is not None


NOBODY = 65534


def sandbox_user() -> tuple[int, int]:
    """Who the command runs as: never root. On Linux, the API's own (non-root) user, who
    owns the workspace, so files written in /workspace stay readable to Vero. Where that
    isn't available (Windows, or an API running as root) the "nobody" user."""
    getuid = getattr(os, "getuid", None)
    getgid = getattr(os, "getgid", None)
    if getuid is None or getgid is None:
        return NOBODY, NOBODY
    uid, gid = getuid(), getgid()
    return (uid, gid) if uid != 0 else (NOBODY, NOBODY)


def prepare_workspace(ws: str) -> None:
    """An API running as root hands the workspace to "nobody", who runs the command."""
    if sandbox_user() == (NOBODY, NOBODY) and getattr(os, "getuid", lambda: -1)() == 0:
        os.chown(ws, NOBODY, NOBODY)  # type: ignore[attr-defined,unused-ignore]


def container_name() -> str:
    return f"vero-shell-{secrets.token_hex(8)}"


def build_docker_args(
    settings: Settings, workspace: str, command: str, name: str | None = None
) -> list[str]:
    """The full `docker run` argv. Kept pure so the sandbox flags are unit-tested."""
    if any(c in workspace for c in ',="'):
        # These would let a path inject extra --mount options.
        raise ValueError("workspace path contains characters unsafe for --mount")
    name = name or container_name()
    if not re.fullmatch(r"vero-shell-[0-9a-f]{16}", name):
        raise ValueError("bad container name")
    return [
        "docker", "run", "--rm", "-i", "--name", name,
        "--network", "none",
        "--read-only",
        "--tmpfs", "/tmp:rw,noexec,nosuid,size=64m",  # noqa: S108 - the container's own /tmp
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "--user", "{}:{}".format(*sandbox_user()),
        "--pids-limit", "128",
        "--memory", settings.shell_memory,
        "--memory-swap", settings.shell_memory,
        "--cpus", settings.shell_cpus,
        "--mount", f"type=bind,source={workspace},target=/workspace",
        "--workdir", "/workspace",
        "--env", "HOME=/tmp",
        settings.shell_image,
        "sh", "-c", command,
    ]  # fmt: skip


class ShellArgs(ToolArgs):
    command: str = Field(min_length=1, max_length=4000, description="A POSIX shell command")


async def _run(ctx: ToolContext, a: ShellArgs) -> str:
    why = denied_reason(a.command)
    if why:
        raise ToolError(f"Refused: {why}")
    if not docker_available():
        raise ToolError("The sandbox (Docker) is not available on this server")
    ws = workspace_for(ctx.settings.workspace_root, ctx.user_id)
    prepare_workspace(str(ws))
    name = container_name()
    argv = build_docker_args(ctx.settings, str(ws), a.command, name)
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), ctx.settings.shell_timeout_seconds)
    except TimeoutError:
        await _stop(proc, name)
        raise ToolError(f"Timed out after {ctx.settings.shell_timeout_seconds}s") from None
    except asyncio.CancelledError:
        # The person pressed Stop (or left): the command must stop too, not only the
        # client. Shielded, so a second cancel can't leave the container running.
        await asyncio.shield(_stop(proc, name))
        raise
    text = out.decode("utf-8", errors="replace")
    if len(text) > MAX_OUTPUT:
        text = text[:MAX_OUTPUT] + "\n[truncated]"
    return f"exit code {proc.returncode}\n{text}"


async def _stop(proc: asyncio.subprocess.Process, name: str) -> None:
    """End a run early: the container first, then the docker client."""
    await _remove(name)
    # Removing the container usually ends the client too.
    with contextlib.suppress(ProcessLookupError):
        proc.kill()
    await proc.wait()


async def _remove(name: str) -> None:
    """Stop and delete the container (the command inside it, not just the client)."""
    rm = await asyncio.create_subprocess_exec(
        "docker", "rm", "-f", name,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )  # fmt: skip
    try:
        await asyncio.wait_for(rm.wait(), 30)
    except TimeoutError:
        rm.kill()


SHELL_RUN = ToolSpec(
    "shell_run",
    "Run a shell command in an isolated sandbox with no network. Only /workspace persists.",
    ShellArgs,
    "exec",
    _run,
)
