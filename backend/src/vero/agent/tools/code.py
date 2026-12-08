"""python_run: run Python on the user's files in a throwaway container (OFF by default:
VERO_ENABLE_CODE_RUNNER=true, Docker on the host, and the runner image built).

Each run is a fresh container that is removed afterwards:
  --network none (no internet, no LAN, no metadata service), --read-only root filesystem,
  --cap-drop ALL, no-new-privileges, an unprivileged uid, CPU/memory/pids limits, a largest-
  file limit (ulimit fsize) and a wall-clock timeout enforced from outside (the container
  itself is removed, not just the docker client). Optionally a stronger runtime (gVisor:
  VERO_CODE_RUNTIME=runsc).
Mounts, and nothing else of the host:
  /code  read-only: the program
  /data  read-only: COPIES of the files the model named (attachments of this chat or files
         earlier runs made). Never Vero's storage folder.
  /out   writable: what the run makes. Afterwards regular files are taken back through the
         normal upload checks (type, size, quota, image cleaning); links are not followed.
Never in the API process. The tool's input is {code, files}: no field can ask for network,
other mounts or a weaker sandbox. It is an "exec" tool: it asks before running in every mode,
unless the user marked this chat as trusted for code (agent/runtime.py).
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import secrets
import shutil
import stat
from pathlib import Path

from pydantic import Field
from sqlalchemy import select

from vero.agent.tools.base import ToolArgs, ToolContext, ToolError, ToolSpec
from vero.agent.tools.shell import _remove, docker_available, sandbox_user
from vero.config import Settings
from vero.knowledge.service import UploadRejected, clean_filename
from vero.models import Document

MAX_OUTPUT = 20_000
MAX_FILES_IN = 10
MAX_FILES_OUT = 20
MAX_FILE_BYTES = 10_000_000  # also the container's largest-file limit
OUT_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".csv", ".tsv", ".json", ".txt", ".md")
FILES_HEADER = "Files made by this run:"
# Tools a user may let run without a click in one chat ("trust code in this chat").
TRUSTABLE_TOOLS = frozenset({"python_run"})
_NAME = re.compile(r"vero-code-[0-9a-f]{16}")
_REPARSE_POINT = 0x400  # FILE_ATTRIBUTE_REPARSE_POINT


class PythonArgs(ToolArgs):
    code: str = Field(min_length=1, max_length=20_000, description="A Python 3 program")
    files: list[str] = Field(
        default_factory=list,
        max_length=MAX_FILES_IN,
        description=(
            "Names of files attached to this chat (or made by earlier runs) to put in /data, "
            "read-only. Write results (charts, tables) to the current folder, /out."
        ),
    )


def build_code_args(
    settings: Settings, name: str, code_dir: str, data_dir: str, out_dir: str
) -> list[str]:
    """The full `docker run` argv. Kept pure so the sandbox flags are unit-tested."""
    for p in (code_dir, data_dir, out_dir):
        if any(c in p for c in ',="'):  # would let a path add --mount options
            raise ValueError("path contains characters unsafe for --mount")
    if not _NAME.fullmatch(name):
        raise ValueError("bad container name")
    runtime = ["--runtime", settings.code_runtime] if settings.code_runtime else []
    return [
        "docker", "run", "--rm", "-i", "--name", name,
        # Only the image built on this host: never fetched from a registry, where anyone
        # could publish one under the same name.
        "--pull", "never",
        *runtime,
        "--network", "none",
        "--read-only",
        "--tmpfs", "/tmp:rw,noexec,nosuid,size=64m",  # noqa: S108 - the container's own /tmp
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "--user", "{}:{}".format(*sandbox_user()),
        "--pids-limit", "64",
        "--memory", settings.code_memory,
        "--memory-swap", settings.code_memory,
        "--cpus", settings.code_cpus,
        "--ulimit", f"fsize={MAX_FILE_BYTES}",
        "--ulimit", "nofile=256:256",
        "--mount", f"type=bind,source={code_dir},target=/code,readonly",
        "--mount", f"type=bind,source={data_dir},target=/data,readonly",
        "--mount", f"type=bind,source={out_dir},target=/out",
        "--workdir", "/out",
        "--env", "HOME=/tmp",
        "--env", "MPLBACKEND=Agg",
        "--env", "MPLCONFIGDIR=/tmp",
        "--env", "PYTHONDONTWRITEBYTECODE=1",
        settings.code_image,
        "python", "-I", "-B", "/code/main.py",
    ]  # fmt: skip


def _inputs(ctx: ToolContext, names: list[str]) -> list[Document]:
    """The named files of this chat, owned by this user (nothing else can be mounted)."""
    if not names:
        return []
    with ctx.db.session() as db:
        docs = list(
            db.scalars(
                select(Document).where(
                    Document.user_id == ctx.user_id,
                    Document.conversation_id == ctx.conversation_id,
                )
            )
        )
    by_name = {d.name: d for d in docs}  # the latest file of a name wins
    missing = [n for n in names if n not in by_name]
    if missing:
        have = ", ".join(sorted(by_name)) or "none"
        raise ToolError(f"Not attached to this chat: {', '.join(missing)}. Available: {have}.")
    return [by_name[n] for n in dict.fromkeys(names)]


def _collect(out_dir: Path) -> tuple[list[tuple[str, bytes]], list[str]]:
    """Regular files the run wrote (no links, nothing outside /out), and what was skipped."""
    found: list[tuple[str, bytes]] = []
    skipped: list[str] = []
    root = out_dir.resolve()
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if not (Path(dirpath) / d).is_symlink())
        for fname in sorted(filenames):
            p = Path(dirpath) / fname
            rel = p.relative_to(root).as_posix()
            try:
                st = p.lstat()  # never follows a link
                reparse = getattr(st, "st_file_attributes", 0) & _REPARSE_POINT  # Windows links
                regular = stat.S_ISREG(st.st_mode) and not reparse and root in p.resolve().parents
            except OSError:  # e.g. a Linux link seen from a Windows host
                regular = False
            if not regular:
                skipped.append(f"{rel} (not a regular file)")
                continue
            if not fname.lower().endswith(OUT_SUFFIXES):
                skipped.append(f"{rel} (type not kept)")
                continue
            if st.st_size >= MAX_FILE_BYTES:  # at the limit: the write was cut off
                skipped.append(f"{rel} (too large)")
                continue
            if len(found) >= MAX_FILES_OUT:
                skipped.append(f"{rel} (too many files)")
                continue
            try:
                data = p.read_bytes()
            except OSError:
                skipped.append(f"{rel} (not a regular file)")
                continue
            found.append((rel.replace("/", " - "), data))
    return found, skipped


async def _run(ctx: ToolContext, a: PythonArgs) -> str:
    s = ctx.settings
    if not docker_available():
        raise ToolError("The sandbox (Docker) is not available on this server")
    knowledge = ctx.extra.get("knowledge")
    docs = _inputs(ctx, a.files)
    work = s.data_dir / "code-runs" / secrets.token_hex(8)
    code_dir, data_dir, out_dir = work / "code", work / "data", work / "out"
    for d in (code_dir, data_dir, out_dir):
        d.mkdir(parents=True, mode=0o755)
    try:
        (code_dir / "main.py").write_text(a.code, encoding="utf-8")
        for doc in docs:
            src = knowledge.path_for(doc) if knowledge else None
            if src is None:
                raise ToolError("Files can't be read here.")
            shutil.copyfile(src, data_dir / clean_filename(doc.name))
        _open_for_sandbox(out_dir)
        name = f"vero-code-{secrets.token_hex(8)}"
        argv = build_code_args(s, name, str(code_dir), str(data_dir), str(out_dir))
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), s.code_timeout_seconds)
        except TimeoutError:
            await _remove(name)
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
            raise ToolError(
                f"Stopped: the program ran longer than {s.code_timeout_seconds} seconds."
            ) from None
        text = out.decode("utf-8", errors="replace")
        if len(text) > MAX_OUTPUT:
            text = text[:MAX_OUTPUT] + "\n[output truncated]"
        code = proc.returncode
        if code == 137:
            text += f"\n[Stopped: the program used more than {s.code_memory} of memory.]"
        found, skipped = _collect(out_dir)
        lines = [f"exit code {code}", text.rstrip()]
        saved = _save(ctx, knowledge, found, skipped)
        if saved or skipped:
            lines += ["", FILES_HEADER, *saved, *(f"- skipped: {x}" for x in skipped)]
        return "\n".join(lines)
    finally:
        _remove_tree(work)


def _remove_tree(work: Path) -> None:
    """Deletes the run's folders, including links the program left (never their targets)."""

    def unlink_anyway(_f: object, path: str, _e: object) -> None:
        with contextlib.suppress(OSError):
            Path(path).unlink()

    shutil.rmtree(work, onexc=unlink_anyway)
    if work.exists():
        shutil.rmtree(work, ignore_errors=True)


def _open_for_sandbox(out_dir: Path) -> None:
    """The run's user must be able to write /out (on Linux it is the API's own user)."""
    getuid = getattr(os, "getuid", None)
    if getuid is not None and sandbox_user()[0] != getuid():
        out_dir.chmod(0o777)


def _save(
    ctx: ToolContext, knowledge: object, found: list[tuple[str, bytes]], skipped: list[str]
) -> list[str]:
    """Stores the run's files in this chat (normal upload checks). Lines for the result."""
    if not found or knowledge is None:
        return []
    out: list[str] = []
    store = getattr(knowledge, "store_upload")  # noqa: B009 - typed loosely (import cycle)
    schedule = getattr(knowledge, "schedule")  # noqa: B009
    with ctx.db.session() as db:
        for fname, data in found:
            try:
                doc = store(db, ctx.user_id, fname, data, conversation_id=ctx.conversation_id)
            except UploadRejected as exc:
                skipped.append(f"{fname} ({exc})")
                continue
            if doc.status == "processing":
                schedule(doc.id)
            out.append(f"- {doc.name} (vero-file:{doc.id}, {doc.kind})")
    return out


PYTHON_RUN = ToolSpec(
    "python_run",
    "Run a Python 3 program in an isolated sandbox with no network, to analyse files "
    "attached to this chat (CSV, Excel, JSON) and make charts. pandas, numpy, matplotlib and "
    "openpyxl are installed. Named files are in /data (read-only); save charts and tables to "
    "the current folder and they are added to the chat. Print the results you need.",
    PythonArgs,
    "exec",
    _run,
    external_content=True,
)
