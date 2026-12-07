"""Workspace file tools (OFF by default: VERO_ENABLE_FILE_TOOLS=true to offer them).

Every path is relative to the user's own workspace, <data>/workspace/<user_id>/.
Paths are resolved with realpath (following symlinks) and must stay inside that
directory. Absolute paths, drive letters, alternate data streams and NUL bytes are
refused, and a symlink that points outside the workspace is treated as an escape.
"""

from __future__ import annotations

import asyncio
import os
import re
from pathlib import Path, PurePosixPath, PureWindowsPath

from pydantic import Field

from vero.agent.tools.base import ToolArgs, ToolContext, ToolError, ToolSpec

MAX_READ = 200_000
MAX_WRITE = 1_000_000
MAX_LIST = 200
_BAD = re.compile(r"[\x00-\x1f:*?\"<>|]")


class PathEscapeError(ToolError):
    pass


def workspace_for(root: Path, user_id: str) -> Path:
    if not re.fullmatch(r"[a-f0-9]{32}", user_id):
        raise ValueError("invalid user id")
    ws = root / user_id
    ws.mkdir(parents=True, exist_ok=True)
    return ws


def confine(workspace: Path, rel: str) -> Path:
    """Resolve `rel` inside `workspace` or raise PathEscapeError."""
    rel = rel.strip()
    if rel in ("", "."):
        return Path(os.path.realpath(workspace))
    if _BAD.search(rel):
        raise PathEscapeError("Path contains characters that are not allowed")
    if (
        PurePosixPath(rel).is_absolute()
        or PureWindowsPath(rel).is_absolute()
        or rel.startswith(("\\", "/", "~"))
        or PureWindowsPath(rel).drive
    ):
        raise PathEscapeError("Use a path relative to the workspace")
    root = Path(os.path.realpath(workspace))
    target = Path(os.path.realpath(root / rel.replace("\\", "/")))
    if target != root and root not in target.parents:
        raise PathEscapeError("Path is outside the workspace")
    return target


class ListArgs(ToolArgs):
    path: str = Field(default=".", max_length=500)


class ReadArgs(ToolArgs):
    path: str = Field(min_length=1, max_length=500)


class WriteArgs(ToolArgs):
    path: str = Field(min_length=1, max_length=500)
    content: str = Field(max_length=MAX_WRITE)


def _ws(ctx: ToolContext) -> Path:
    return workspace_for(ctx.settings.workspace_root, ctx.user_id)


def _list_sync(ctx: ToolContext, a: ListArgs) -> str:
    ws = _ws(ctx)
    d = confine(ws, a.path)
    if not d.is_dir():
        raise ToolError("Not a directory")
    root = Path(os.path.realpath(ws))
    entries = sorted(d.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))[:MAX_LIST]
    lines = []
    for e in entries:
        rel = e.relative_to(root).as_posix() if e.is_relative_to(root) else e.name
        lines.append(f"{rel}/" if e.is_dir() else f"{rel} ({e.stat().st_size} bytes)")
    return "\n".join(lines) or "(empty)"


def _read_sync(ctx: ToolContext, a: ReadArgs) -> str:
    f = confine(_ws(ctx), a.path)
    if not f.is_file():
        raise ToolError("No such file")
    data = f.read_bytes()[: MAX_READ + 1]
    text = data[:MAX_READ].decode("utf-8", errors="replace")
    return text + ("\n[truncated]" if len(data) > MAX_READ else "")


def _write_sync(ctx: ToolContext, a: WriteArgs) -> str:
    f = confine(_ws(ctx), a.path)
    if f.is_dir():
        raise ToolError("That path is a directory")
    f.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(f, flags, 0o600)  # O_NOFOLLOW: never write through a swapped-in symlink
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(a.content)
    return f"Wrote {len(a.content.encode())} bytes to {a.path}"


# File I/O runs in a worker thread so it never blocks the event loop.
async def _list(ctx: ToolContext, a: ListArgs) -> str:
    return await asyncio.to_thread(_list_sync, ctx, a)


async def _read(ctx: ToolContext, a: ReadArgs) -> str:
    return await asyncio.to_thread(_read_sync, ctx, a)


async def _write(ctx: ToolContext, a: WriteArgs) -> str:
    return await asyncio.to_thread(_write_sync, ctx, a)


FILE_TOOLS = [
    ToolSpec("files_list", "List files in the workspace.", ListArgs, "safe", _list),
    ToolSpec("files_read", "Read a text file from the workspace.", ReadArgs, "safe", _read),
    ToolSpec(
        "files_write",
        "Create or overwrite a text file in the workspace.",
        WriteArgs,
        "exec",
        _write,
    ),
]
