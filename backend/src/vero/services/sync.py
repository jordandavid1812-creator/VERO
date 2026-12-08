"""Sync sources (Obsidian, Notion, Google Drive) → a read-only copy in a knowledge base.

See integrations/sync.py for the connectors and their security notes. Here: keeping the
sources, running them on a timer (or now), and applying what changed.
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from vero.config import Settings
from vero.db import Database
from vero.integrations.google import Google, GoogleError, get_account, services_of
from vero.integrations.sync import (
    MAX_ITEMS,
    DriveSource,
    NotionSource,
    ObsidianSource,
    SyncError,
    digest,
    vault_path,
)
from vero.knowledge.service import KnowledgeService, UploadRejected
from vero.models import Document, KnowledgeBase, SyncItem, SyncSource, User, utcnow
from vero.security.crypto import DecryptionError, SecretBox
from vero.services import connectors
from vero.services.audit import audit

log = logging.getLogger(__name__)

KINDS = ("obsidian", "notion", "drive")
LABELS = {"obsidian": "Obsidian", "notion": "Notion", "drive": "Google Drive"}
INTERVALS = (60, 360, 1440)
MAX_SOURCES = 10
RUN_NOW_GAP = timedelta(minutes=1)
POLL_SECONDS = 60
NOTION_TOKEN = re.compile(r"^(secret_|ntn_)[A-Za-z0-9]{20,120}$")


class SourceError(ValueError):
    pass


def _aware(dt: datetime | None) -> datetime | None:
    return None if dt is None else dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def available(db: Session, settings: Settings, user: User) -> dict[str, Any]:
    account = get_account(db, user.id)
    scopes = list(account.scopes or []) if account else []
    return {
        "obsidian": sorted(settings.obsidian_vaults) if user.role == "owner" else [],
        "notion": True,
        "drive": "drive" in services_of(scopes),
    }


def create_source(
    db: Session, settings: Settings, box: SecretBox, user: User, data: dict[str, Any]
) -> SyncSource:
    count = db.scalar(
        select(func.count()).select_from(SyncSource).where(SyncSource.user_id == user.id)
    )
    if (count or 0) >= MAX_SOURCES:
        raise SourceError(f"You can have up to {MAX_SOURCES} synced sources.")
    kind = data.get("kind")
    if kind not in KINDS:
        raise SourceError("Sync from Obsidian, Notion or Google Drive.")
    if data.get("interval_minutes", 60) not in INTERVALS:
        raise SourceError("Sync every hour, every 6 hours or once a day.")
    folder = (data.get("folder") or "").strip()
    vault: str | None = None
    secret: str | None = None
    if kind == "obsidian":
        if user.role != "owner":
            raise SourceError("Only the owner can sync a vault stored on this server.")
        vault = data.get("vault") or ""
        if vault not in settings.obsidian_vaults:
            raise SourceError("Pick one of the vaults the operator set up.")
        try:
            vault_path(Path(settings.obsidian_vaults[vault]), folder)
        except SyncError as exc:
            raise SourceError(str(exc)) from None
    elif kind == "notion":
        token = (data.get("token") or "").strip()
        if not NOTION_TOKEN.match(token):
            raise SourceError(
                "Paste a Notion internal integration token (it starts ntn_ or secret_)."
            )
        secret = box.encrypt(token)
        folder = ""
    else:
        if not available(db, settings, user)["drive"]:
            raise SourceError("Connect Google with Drive (read-only) in Connected accounts first.")
        try:
            DriveSource(None, folder)
        except SyncError as exc:
            raise SourceError(str(exc)) from None
    name = (data.get("name") or "").strip()[:80] or (
        f"{vault}/{folder}".rstrip("/") if kind == "obsidian" else LABELS[kind]
    )
    kb = KnowledgeBase(
        user_id=user.id,
        name=f"{LABELS[kind]}: {name}"[:100],
        description=f"Read-only copy synced from {LABELS[kind]}. Edit it at the source.",
    )
    db.add(kb)
    db.flush()
    src = SyncSource(
        user_id=user.id,
        kind=kind,
        name=name,
        vault=vault,
        folder=folder,
        secret=secret,
        expires_at=connectors.new_expiry(settings) if secret else None,
        knowledge_base_id=kb.id,
        interval_minutes=data.get("interval_minutes", 60),
        next_sync_at=datetime.now(UTC),
    )
    db.add(src)
    db.flush()
    audit(db, user.id, "sync.created", source=src.id, kind=kind)
    return src


def get_source(db: Session, user_id: str, sid: str) -> SyncSource | None:
    s = db.get(SyncSource, sid)
    return s if s is not None and s.user_id == user_id else None


def list_sources(db: Session, user_id: str) -> list[SyncSource]:
    return list(
        db.scalars(
            select(SyncSource)
            .where(SyncSource.user_id == user_id)
            .order_by(SyncSource.created_at.desc())
        )
    )


def item_count(db: Session, sid: str) -> int:
    return int(
        db.scalar(select(func.count()).select_from(SyncItem).where(SyncItem.source_id == sid)) or 0
    )


def delete_source(db: Session, knowledge: KnowledgeService, src: SyncSource) -> None:
    """Removes the source, its copy and its knowledge base (the originals are untouched)."""
    in_kb = Document.knowledge_base_id == src.knowledge_base_id
    docs = list(db.scalars(select(Document).where(in_kb))) if src.knowledge_base_id else []
    knowledge.remove_files_for(docs)
    for d in docs:
        db.delete(d)
    kb = db.get(KnowledgeBase, src.knowledge_base_id) if src.knowledge_base_id else None
    db.delete(src)
    if kb is not None:
        db.delete(kb)
    audit(db, src.user_id, "sync.deleted", source=src.id)


# -- running ----------------------------------------------------------------------------------
class SyncRunner:
    def __init__(
        self, db: Database, settings: Settings, knowledge: KnowledgeService, box: SecretBox
    ) -> None:
        self.db, self.settings, self.knowledge, self.box = db, settings, knowledge, box
        self.notion_transport: httpx.AsyncBaseTransport | None = None  # tests
        self.google_transport: httpx.AsyncBaseTransport | None = None  # tests
        self._running: set[str] = set()
        self._jobs: set[asyncio.Task[Any]] = set()

    def _connector(self, src: SyncSource) -> Any:
        if src.kind == "obsidian":
            root = self.settings.obsidian_vaults.get(src.vault or "")
            if root is None:
                raise SyncError("This vault is no longer set up on the server.")
            return ObsidianSource(Path(root), src.folder)
        if src.kind == "notion":
            if not src.secret:
                raise SyncError("The Notion token was revoked. Add the source again.")
            with self.db.session() as s:
                row = s.get(SyncSource, src.id)
                if row is not None:
                    try:
                        connectors.check(row, self.settings, "Notion")
                    except connectors.ConnectionExpiredError as exc:
                        raise SyncError(str(exc)) from None
                    s.commit()
            try:
                token = self.box.decrypt(src.secret or "")
            except DecryptionError:
                raise SyncError("The Notion token can't be read. Add the source again.") from None
            return NotionSource(token, transport=self.notion_transport)
        google = Google(self.db, self.settings, self.box, src.user_id, self.google_transport)
        return DriveSource(google, src.folder)

    def due(self, now: datetime | None = None) -> list[tuple[str, datetime]]:
        now = now or datetime.now(UTC)
        with self.db.session() as db:
            rows = db.execute(
                select(SyncSource.id, SyncSource.next_sync_at).where(
                    SyncSource.enabled.is_(True),
                    SyncSource.next_sync_at.is_not(None),
                    SyncSource.next_sync_at <= now,
                )
            ).all()
        return [(r[0], r[1]) for r in rows if r[1] is not None]

    def claim(self, sid: str, seen: datetime) -> bool:
        with self.db.session() as db:
            res = db.execute(
                update(SyncSource)
                .where(SyncSource.id == sid, SyncSource.next_sync_at == seen)
                .values(next_sync_at=None)
            )
            db.commit()
            return bool(res.rowcount)  # type: ignore[attr-defined]

    async def tick(self, now: datetime | None = None) -> list[str]:
        started = []
        for sid, seen in self.due(now):
            if sid in self._running or not self.claim(sid, seen):
                continue
            started.append(sid)
            job = asyncio.create_task(self.run(sid))
            self._jobs.add(job)
            job.add_done_callback(self._jobs.discard)
        return started

    async def loop(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception:
                log.exception("sync tick failed")
            await asyncio.sleep(POLL_SECONDS)

    async def run(self, sid: str) -> bool:
        """Syncs one source now. False if it's already syncing."""
        if sid in self._running:
            return False
        self._running.add(sid)
        try:
            await self._run(sid)
            return True
        finally:
            self._running.discard(sid)

    async def _run(self, sid: str) -> None:
        stats = {"added": 0, "updated": 0, "removed": 0, "unchanged": 0, "skipped": 0}
        error: str | None = None
        with self.db.session() as db:
            src = db.get(SyncSource, sid)
            if src is None:
                return
            user_id, kb_id = src.user_id, src.knowledge_base_id
            try:
                connector = self._connector(src)
            except SyncError as exc:
                connector, error = None, str(exc)
        if connector is not None:
            try:
                items = (await connector.items())[:MAX_ITEMS]
                await self._apply(sid, user_id, kb_id, items, stats)
            except (SyncError, GoogleError) as exc:
                error = str(exc)
            except (httpx.HTTPError, OSError) as exc:
                error = f"Couldn't reach the source ({type(exc).__name__})."
        now = utcnow()
        with self.db.session() as db:
            src = db.get(SyncSource, sid)
            if src is None:
                return
            src.last_synced_at = now
            src.last_status = "error" if error else "ok"
            src.last_error = error[:300] if error else None
            src.last_result = stats
            nxt = now + timedelta(minutes=src.interval_minutes)
            src.next_sync_at = nxt if src.enabled else None
            db.commit()

    async def _apply(
        self, sid: str, user_id: str, kb_id: str | None, items: list[Any], stats: dict[str, int]
    ) -> None:
        with self.db.session() as db:
            rows = db.scalars(select(SyncItem).where(SyncItem.source_id == sid))
            state = {i.external_id: (i.modified, i.hash, i.document_id) for i in rows}
        seen: set[str] = set()
        for it in items:
            seen.add(it.id)
            old = state.get(it.id)
            if old is not None and old[0] == it.modified:
                stats["unchanged"] += 1
                continue
            data = await it.fetch()
            h = digest(data)
            with self.db.session() as db:
                row = db.scalar(
                    select(SyncItem).where(SyncItem.source_id == sid, SyncItem.external_id == it.id)
                )
                if row is not None and row.hash == h:
                    row.modified = it.modified  # touched, same content
                    db.commit()
                    stats["unchanged"] += 1
                    continue
                if row is not None and row.document_id:
                    doc = db.get(Document, row.document_id)
                    if doc is not None:
                        self.knowledge.delete_documents(db, [doc])
                try:
                    doc = self.knowledge.store_upload(
                        db, user_id, it.name.replace("/", " - "), data, knowledge_base_id=kb_id
                    )
                    self.knowledge.schedule(doc.id)
                    doc_id: str | None = doc.id
                    stats["updated" if row is not None else "added"] += 1
                except UploadRejected:
                    doc_id = None
                    stats["skipped"] += 1
                if row is None:
                    row = SyncItem(source_id=sid, external_id=it.id)
                    db.add(row)
                row.modified, row.hash, row.document_id = it.modified, h, doc_id
                db.commit()
        gone = [k for k in state if k not in seen]
        with self.db.session() as db:
            for ext in gone:
                row = db.scalar(
                    select(SyncItem).where(SyncItem.source_id == sid, SyncItem.external_id == ext)
                )
                if row is None:
                    continue
                if row.document_id:
                    doc = db.get(Document, row.document_id)
                    if doc is not None:
                        self.knowledge.delete_documents(db, [doc])
                db.delete(row)
                stats["removed"] += 1
            db.commit()
