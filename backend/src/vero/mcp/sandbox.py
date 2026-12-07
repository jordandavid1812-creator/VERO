"""Run a local MCP program inside a throwaway Docker container.

The same hardening as the shell tool: no network unless the operator allows it, read-only
root filesystem, all capabilities dropped, no privilege escalation, an unprivileged user,
and process, memory and CPU limits. Host folders are shared only if listed, read-only
unless marked ":rw". Environment values are handed to Docker through its own
environment (never on the command line, where other local users could read them).
"""

from __future__ import annotations

import shutil

from vero.mcp.config import Sandbox, parse_volume


def docker_available() -> bool:
    return shutil.which("docker") is not None


def docker_argv(sb: Sandbox, command: str, args: list[str], env_names: list[str]) -> list[str]:
    """The full `docker run` argv. Kept pure so the flags are unit-tested."""
    argv = [
        "docker", "run", "--rm", "-i",
        "--network", "bridge" if sb.network else "none",
        "--read-only",
        "--tmpfs", "/tmp:rw,nosuid,size=256m",  # noqa: S108 - the container's own /tmp
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "--user", "65534:65534",
        "--pids-limit", "256",
        "--memory", sb.memory,
        "--memory-swap", sb.memory,
        "--cpus", sb.cpus,
        "--env", "HOME=/tmp",
    ]  # fmt: skip
    for name in env_names:
        argv += ["--env", name]  # value comes from docker's own environment
    for item in sb.volumes:
        host, target, read_only = parse_volume(item)
        mount = f"type=bind,source={host},target={target}"
        argv += ["--mount", mount + (",readonly" if read_only else "")]
    return [*argv, sb.image, command, *args]
