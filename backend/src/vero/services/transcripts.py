"""Where the Claude Agent SDK keeps local transcripts, and how to erase them.

The bundled CLI writes every session (including the message text, even when the API
call fails) to <CLAUDE_CONFIG_DIR>/projects/<sanitized cwd>/<session>.jsonl. Vero gives
each user their own config dir and each conversation its own cwd:

    <claude_home>/users/<user_id>/projects/...      (per-user CLI config + transcripts)
    <claude_cwd>/<user_id>/<conversation_id>/        (per-conversation working dir)

Deleting a conversation removes the project dirs whose transcripts record that cwd;
deleting a user removes both of the user's trees.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
from pathlib import Path

from vero.providers.base import StorageScope

log = logging.getLogger("vero.transcripts")

_ID = re.compile(r"^[a-f0-9]{32}$")
_SANITIZE = re.compile(r"[^a-zA-Z0-9]")


def _check_id(value: str) -> str:
    if not _ID.fullmatch(value):
        raise ValueError("invalid id")
    return value


def scoped_dirs(home: Path, cwd: Path, scope: StorageScope | None) -> tuple[Path, Path]:
    """(CLAUDE_CONFIG_DIR, cwd) for a call. Without a scope, the shared fallback dirs."""
    if scope is None:
        return home, cwd
    uid, cid = _check_id(scope.user_id), _check_id(scope.conversation_id)
    return home / "users" / uid, cwd / uid / cid


def _norm(p: str | Path) -> str:
    return os.path.normcase(os.path.normpath(os.path.realpath(p)))


def _recorded_cwd(project_dir: Path) -> str | None:
    """The cwd that the CLI recorded in this project's transcripts, if any."""
    for f in sorted(project_dir.glob("*.jsonl")):
        try:
            with f.open(encoding="utf-8", errors="replace") as fh:
                for i, line in enumerate(fh):
                    if i >= 50:
                        break
                    try:
                        entry = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(entry, dict) and isinstance(entry.get("cwd"), str):
                        return str(entry["cwd"])
        except OSError:
            continue
    return None


def _rmtree_within(path: Path, base: Path) -> bool:
    """Remove `path` only if it resolves strictly inside `base`."""
    try:
        rp, rb = path.resolve(), base.resolve()
    except OSError:
        return False
    if rp == rb or rb not in rp.parents or not rp.exists():
        return False
    try:
        shutil.rmtree(rp)
        return True
    except OSError as exc:
        log.warning("could not remove %s: %s", rp, type(exc).__name__)
        return False


def purge_conversation(home: Path, cwd: Path, user_id: str, conversation_id: str) -> int:
    """Delete the SDK transcripts and working dir of one conversation.
    Returns the number of transcript project dirs removed."""
    user_home, conv_cwd = scoped_dirs(home, cwd, StorageScope(user_id, conversation_id))
    target = _norm(conv_cwd)
    sanitized = _SANITIZE.sub("-", str(conv_cwd.resolve()))
    removed = 0
    projects = user_home / "projects"
    if projects.is_dir():
        for d in projects.iterdir():
            if not d.is_dir():
                continue
            recorded = _recorded_cwd(d)
            if (recorded is not None and _norm(recorded) == target) or d.name == sanitized:
                removed += _rmtree_within(d, projects)
    _rmtree_within(conv_cwd, cwd)
    return removed


def purge_user(home: Path, cwd: Path, user_id: str) -> None:
    """Delete every SDK file that belongs to a user (config dir and working dirs)."""
    uid = _check_id(user_id)
    _rmtree_within(home / "users" / uid, home)
    _rmtree_within(cwd / uid, cwd)
