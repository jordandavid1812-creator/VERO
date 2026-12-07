"""Chunked uploads: large files arrive in pieces and are assembled here.

The web server (Next.js) holds each request body in memory up to a fixed size, so the
browser sends big files as a series of chunks no larger than CHUNK_BYTES. The real size
limit (VERO_UPLOAD_MAX_BYTES) is enforced here, when the upload starts and on every
chunk, so changing it needs no rebuild of the web app.

Sessions live in memory (one API process). Parts are written under the user's own
uploads folder with random names and are removed when the upload finishes, is
cancelled, or sits idle for SESSION_IDLE_SECONDS.
"""

from __future__ import annotations

import asyncio
import os
import secrets
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

CHUNK_BYTES = 8 * 1024 * 1024
SESSION_IDLE_SECONDS = 30 * 60
MAX_SESSIONS_PER_USER = 4
PARTS_DIR = ".parts"


class UploadSessionError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


@dataclass
class UploadSession:
    id: str
    user_id: str
    name: str
    size: int
    path: Path
    knowledge_base_id: str | None
    conversation_id: str | None
    received: int = 0
    touched: float = field(default_factory=time.monotonic)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class UploadSessions:
    def __init__(self, uploads_dir: Path) -> None:
        self.uploads_dir = uploads_dir
        self._sessions: dict[str, UploadSession] = {}
        # Parts left over from a previous run can never be completed.
        if uploads_dir.is_dir():
            for parts in uploads_dir.glob(f"*/{PARTS_DIR}"):
                shutil.rmtree(parts, ignore_errors=True)

    def pending_bytes(self, user_id: str) -> int:
        return sum(s.size for s in self._sessions.values() if s.user_id == user_id)

    def _expire(self) -> None:
        now = time.monotonic()
        for sid, s in list(self._sessions.items()):
            if now - s.touched > SESSION_IDLE_SECONDS and not s.lock.locked():
                self.discard(sid)

    def start(
        self,
        user_dir: Path,
        user_id: str,
        name: str,
        size: int,
        *,
        knowledge_base_id: str | None,
        conversation_id: str | None,
    ) -> UploadSession:
        self._expire()
        if sum(1 for s in self._sessions.values() if s.user_id == user_id) >= (
            MAX_SESSIONS_PER_USER
        ):
            raise UploadSessionError(429, "Too many uploads at once. Wait for some to finish.")
        sid = secrets.token_hex(16)
        folder = user_dir / PARTS_DIR
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / sid
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        os.close(os.open(path, flags, 0o600))
        s = UploadSession(sid, user_id, name, size, path, knowledge_base_id, conversation_id)
        self._sessions[sid] = s
        return s

    def get(self, user_id: str, sid: str) -> UploadSession:
        s = self._sessions.get(sid)
        if s is None or s.user_id != user_id:  # another user's upload looks like none
            raise UploadSessionError(404, "Upload not found (it may have expired).")
        return s

    async def append(self, s: UploadSession, offset: int, data: bytes) -> int:
        async with s.lock:
            if offset != s.received:
                raise UploadSessionError(409, f"Expected the chunk at byte {s.received}.")
            if not data:
                raise UploadSessionError(400, "Empty chunk.")
            if s.received + len(data) > s.size:
                raise UploadSessionError(400, "More data than the size given at the start.")
            await asyncio.to_thread(_append, s.path, data)
            s.received += len(data)
            s.touched = time.monotonic()
            return s.received

    async def take(self, s: UploadSession) -> bytes:
        """The assembled file; the session ends whether or not storing it succeeds."""
        async with s.lock:
            if s.received != s.size:
                raise UploadSessionError(
                    400, f"Upload incomplete: {s.received} of {s.size} bytes received."
                )
            try:
                return await asyncio.to_thread(s.path.read_bytes)
            finally:
                self.discard(s.id)

    def discard(self, sid: str) -> None:
        s = self._sessions.pop(sid, None)
        if s is not None:
            s.path.unlink(missing_ok=True)


def _append(path: Path, data: bytes) -> None:
    with path.open("ab") as f:
        f.write(data)
