"""Notes and files: keep a read-only copy of chosen Obsidian, Notion or Google Drive folders in
a knowledge base, updated incrementally.

- Read-only: Vero only lists and downloads; nothing is ever written back to the source.
- Incremental: an item is downloaded again only when its modified time changed, and stored
  again only when its content (SHA-256) changed. Items gone from the source are removed.
- What's copied is outside content: it goes through the normal upload checks (type, size,
  quota) and, like every knowledge document, is marked untrusted when a tool reads it.
- Obsidian: only vaults the operator lists (`VERO_OBSIDIAN_VAULTS`), only for the owner;
  paths are resolved and must stay inside the vault, symbolic links are not followed, only
  Markdown and text files are read.
- Notion: an internal integration token the user creates (give it "Read content" only);
  kept encrypted. What Vero sees is what the user shares with that integration.
- Google Drive: the user's Google sign-in with the `drive.readonly` scope; one folder (and
  its subfolders) per source. Folder ids are checked so they can't change the query.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

log = logging.getLogger(__name__)

MAX_ITEMS = 500
MAX_FILE_BYTES = 10_000_000
TEXT_SUFFIXES = (".md", ".markdown", ".txt")
NOTION = "https://api.notion.com/v1"
NOTION_VERSION = "2022-06-28"
DRIVE = "https://www.googleapis.com/drive/v3"
DRIVE_FOLDER = "application/vnd.google-apps.folder"
DRIVE_EXPORT = {  # Google formats → exported as
    "application/vnd.google-apps.document": ("text/plain", ".txt"),
    "application/vnd.google-apps.presentation": ("text/plain", ".txt"),
    "application/vnd.google-apps.spreadsheet": ("text/csv", ".csv"),
}
DRIVE_DOWNLOAD = (
    "text/",
    "application/pdf",
    "application/json",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
)
FOLDER_ID = re.compile(r"^[A-Za-z0-9_-]{10,100}$")


class SyncError(RuntimeError):
    pass


@dataclass
class RemoteItem:
    id: str
    name: str
    modified: str
    fetch: Callable[[], Awaitable[bytes]]


# -- Obsidian ---------------------------------------------------------------------------------
def vault_path(root: Path, folder: str) -> Path:
    """The folder inside the vault, refusing anything that leaves it."""
    base = root.resolve()
    if not folder.strip("/\\ "):
        return base
    target = (base / folder.strip("/\\ ")).resolve()
    if target != base and base not in target.parents:
        raise SyncError("That folder is outside the vault.")
    if not target.is_dir():
        raise SyncError("That folder doesn't exist in the vault.")
    return target


class ObsidianSource:
    def __init__(self, root: Path, folder: str = "") -> None:
        self.root = root.resolve()
        self.start = vault_path(root, folder)

    async def items(self) -> list[RemoteItem]:
        out: list[RemoteItem] = []
        for dirpath, dirnames, filenames in os.walk(self.start, followlinks=False):
            # Skip hidden folders (.obsidian settings, .trash, .git).
            dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
            for name in sorted(filenames):
                p = Path(dirpath) / name
                if not name.lower().endswith(TEXT_SUFFIXES) or p.is_symlink():
                    continue
                real = p.resolve()
                if self.root not in real.parents:
                    continue
                st = real.stat()
                if st.st_size > MAX_FILE_BYTES:
                    continue
                rel = real.relative_to(self.root).as_posix()
                out.append(RemoteItem(rel, rel, str(st.st_mtime_ns), _reader(real)))
                if len(out) >= MAX_ITEMS:
                    return out
        return out


def _reader(p: Path) -> Callable[[], Awaitable[bytes]]:
    async def read() -> bytes:
        return await asyncio.to_thread(p.read_bytes)

    return read


# -- Notion -----------------------------------------------------------------------------------
def _plain(rich: list[dict[str, Any]] | None) -> str:
    return "".join(str(r.get("plain_text", "")) for r in rich or [])


def _title(page: dict[str, Any]) -> str:
    for prop in (page.get("properties") or {}).values():
        if isinstance(prop, dict) and prop.get("type") == "title":
            return _plain(prop.get("title")) or "Untitled"
    return "Untitled"


_BLOCK_PREFIX = {
    "heading_1": "# ", "heading_2": "## ", "heading_3": "### ",
    "bulleted_list_item": "- ", "numbered_list_item": "1. ", "to_do": "- [ ] ", "quote": "> ",
}  # fmt: skip


class NotionSource:
    def __init__(self, token: str, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.headers = {"authorization": f"Bearer {token}", "notion-version": NOTION_VERSION}
        self.transport = transport

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            headers=self.headers, transport=self.transport, timeout=30, trust_env=False
        )

    async def items(self) -> list[RemoteItem]:
        pages: list[dict[str, Any]] = []
        cursor: str | None = None
        async with self._client() as http:
            while len(pages) < MAX_ITEMS:
                body: dict[str, Any] = {
                    "filter": {"property": "object", "value": "page"}, "page_size": 100,
                }  # fmt: skip
                if cursor:
                    body["start_cursor"] = cursor
                r = await http.post(f"{NOTION}/search", json=body)
                if r.status_code == 401:
                    raise SyncError("Notion refused the token. Check it in Notion's integrations.")
                if r.status_code != 200:
                    raise SyncError(f"Notion answered HTTP {r.status_code}.")
                data = r.json()
                pages += [p for p in data.get("results") or [] if isinstance(p.get("id"), str)]
                cursor = data.get("next_cursor") if data.get("has_more") else None
                if not cursor:
                    break
        out = []
        for p in pages[:MAX_ITEMS]:
            if p.get("archived") or p.get("in_trash"):
                continue
            pid, title = p["id"], _title(p)
            out.append(RemoteItem(pid, f"{title[:150]}.md", str(p.get("last_edited_time")),
                                  self._page_reader(pid, title)))  # fmt: skip
        return out

    def _page_reader(self, pid: str, title: str) -> Callable[[], Awaitable[bytes]]:
        async def read() -> bytes:
            lines = [f"# {title}", ""]
            async with self._client() as http:
                await self._blocks(http, pid, lines, depth=0)
            return "\n".join(lines).encode()

        return read

    async def _blocks(
        self, http: httpx.AsyncClient, bid: str, lines: list[str], depth: int
    ) -> None:
        cursor: str | None = None
        while len(lines) < 20_000:
            params: dict[str, str | int] = {"page_size": 100}
            if cursor:
                params["start_cursor"] = cursor
            r = await http.get(f"{NOTION}/blocks/{bid}/children", params=params)
            if r.status_code != 200:
                raise SyncError(f"Notion answered HTTP {r.status_code}.")
            data = r.json()
            for b in data.get("results") or []:
                kind = b.get("type", "")
                text = _plain((b.get(kind) or {}).get("rich_text"))
                if text:
                    lines.append("  " * depth + _BLOCK_PREFIX.get(kind, "") + text)
                if b.get("has_children") and depth < 3 and kind != "child_page":
                    await self._blocks(http, b["id"], lines, depth + 1)
            cursor = data.get("next_cursor") if data.get("has_more") else None
            if not cursor:
                return


# -- Google Drive -----------------------------------------------------------------------------
class DriveSource:
    def __init__(self, google: Any, folder_id: str) -> None:
        if not FOLDER_ID.match(folder_id):
            raise SyncError("That isn't a Drive folder id (copy it from the folder's address).")
        self.google, self.folder = google, folder_id

    async def items(self) -> list[RemoteItem]:
        out: list[RemoteItem] = []
        folders: list[tuple[str, str]] = [(self.folder, "")]
        seen: set[str] = set()
        while folders and len(out) < MAX_ITEMS:
            fid, prefix = folders.pop(0)
            if fid in seen or len(seen) > 50:
                continue
            seen.add(fid)
            token: str | None = None
            while True:
                params = {
                    "q": f"'{fid}' in parents and trashed = false",
                    "fields": "nextPageToken, files(id, name, mimeType, modifiedTime, size)",
                    "pageSize": 200,
                    **({"pageToken": token} if token else {}),
                }
                data = await self.google.call("drive", "GET", f"{DRIVE}/files", params=params)
                for f in data.get("files") or []:
                    mime, name = str(f.get("mimeType", "")), str(f.get("name", ""))[:150]
                    if not isinstance(f.get("id"), str) or not FOLDER_ID.match(f["id"]):
                        continue
                    if mime == DRIVE_FOLDER:
                        folders.append((f["id"], f"{prefix}{name}/"))
                        continue
                    if int(f.get("size") or 0) > MAX_FILE_BYTES:
                        continue
                    item = self._item(f["id"], mime, f"{prefix}{name}", str(f.get("modifiedTime")))
                    if item is not None:
                        out.append(item)
                token = data.get("nextPageToken")
                if not token or len(out) >= MAX_ITEMS:
                    break
        return out[:MAX_ITEMS]

    def _item(self, fid: str, mime: str, name: str, modified: str) -> RemoteItem | None:
        if mime in DRIVE_EXPORT:
            as_type, suffix = DRIVE_EXPORT[mime]

            async def export() -> bytes:
                data: bytes = await self.google.download(
                    "drive", f"{DRIVE}/files/{fid}/export", params={"mimeType": as_type}
                )
                return data

            return RemoteItem(fid, name + suffix, modified, export)
        if mime.startswith(DRIVE_DOWNLOAD):

            async def download() -> bytes:
                data: bytes = await self.google.download(
                    "drive", f"{DRIVE}/files/{fid}", params={"alt": "media"}
                )
                return data

            return RemoteItem(fid, name, modified, download)
        return None


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
