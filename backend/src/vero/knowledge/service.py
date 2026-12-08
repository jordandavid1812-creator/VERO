"""Knowledge service: store uploads, process them in the background, search them.

Every query is scoped to one user. Stored files are named by a random key under
uploads/<user_id>/; the user's file name is data only.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import secrets
from dataclasses import dataclass
from pathlib import Path, PurePath

import numpy as np
from sqlalchemy import bindparam, delete, func, or_, select, text
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from vero.config import Settings
from vero.db import Database
from vero.knowledge.chunking import chunk_sections
from vero.knowledge.detect import UnsupportedFile, detect
from vero.knowledge.embeddings import Embedder, EmbeddingError, from_blob, to_blob
from vero.knowledge.images import ImageRejected, clean_image
from vero.knowledge.parse import ParseError, run_parser
from vero.models import Chunk, Conversation, Document, KnowledgeBase

log = logging.getLogger("vero.knowledge")

RRF_K = 60
CANDIDATES = 50
MAX_TERMS = 24
_HEX = re.compile(r"^[a-f0-9]{32}$")


class UploadRejected(ValueError):
    """Shown to the user as-is."""


@dataclass(frozen=True)
class Hit:
    chunk_id: int
    document_id: str
    document_name: str
    page: int | None
    text: str
    score: float


def clean_filename(name: str) -> str:
    base = PurePath(name.replace("\\", "/")).name
    base = "".join(c for c in base if c.isprintable() and c not in '<>:"/\\|?*')
    base = base.strip(" .")
    return (base or "file")[:255]


def keyword_query(raw: str) -> str | None:
    """Safe FTS5 query for retrieval: quoted terms ORed (BM25 ranks the best matches)."""
    terms = [t for t in re.findall(r"\w+", raw, flags=re.UNICODE) if len(t) > 1][:MAX_TERMS]
    if not terms:
        return None
    return " OR ".join(f'"{t}"' for t in dict.fromkeys(terms))


def rrf(*rankings: list[int]) -> dict[int, float]:
    """Reciprocal rank fusion: robust merge of rankings with incomparable scores."""
    scores: dict[int, float] = {}
    for ranking in rankings:
        for rank, cid in enumerate(ranking):
            scores[cid] = scores.get(cid, 0.0) + 1.0 / (RRF_K + rank + 1)
    return scores


class KnowledgeService:
    def __init__(self, db: Database, settings: Settings, embedder: Embedder | None = None) -> None:
        self.db = db
        self.settings = settings
        self.embedder = embedder
        self._tasks: set[asyncio.Task[None]] = set()
        self._sem = asyncio.Semaphore(2)

    # -- storage -------------------------------------------------------------------------
    def user_dir(self, user_id: str) -> Path:
        if not _HEX.match(user_id):
            raise ValueError("bad user id")
        return self.settings.uploads_dir / user_id

    def path_for(self, doc: Document) -> Path:
        if not re.fullmatch(r"[a-f0-9]{32}", doc.storage_key):
            raise ValueError("bad storage key")
        return self.user_dir(doc.user_id) / doc.storage_key

    def used_bytes(self, db: Session, user_id: str) -> int:
        q = select(func.coalesce(func.sum(Document.size_bytes), 0)).where(
            Document.user_id == user_id
        )
        return int(db.scalar(q) or 0)

    def store_upload(
        self,
        db: Session,
        user_id: str,
        filename: str,
        data: bytes,
        *,
        knowledge_base_id: str | None = None,
        conversation_id: str | None = None,
    ) -> Document:
        s = self.settings
        if not data:
            raise UploadRejected("The file is empty.")
        if len(data) > s.upload_max_bytes:
            raise UploadRejected(f"Files can be at most {s.upload_max_bytes // 1_000_000} MB.")
        try:
            kind = detect(filename, data)
        except UnsupportedFile as exc:
            raise UploadRejected(str(exc)) from None
        if kind.kind == "image":
            # Decoded and re-encoded from the pixels: EXIF (GPS), XMP and comments are gone.
            try:
                data = clean_image(data, kind.media_type)
            except ImageRejected as exc:
                raise UploadRejected(str(exc)) from None
        if kind.kind == "xlsx" and conversation_id is None:
            raise UploadRejected(
                "Excel workbooks can be attached to a chat, where Vero reads them by running code."
            )
        # Images in a knowledge base are read with OCR; in a chat the model sees them.
        image_in_kb = kind.kind == "image" and conversation_id is None
        if image_in_kb and not s.ocr_enabled:
            raise UploadRejected(
                "Images can be attached to a chat. Adding them to a knowledge base needs "
                "text recognition, which is off on this server."
            )
        if kind.kind == "image" and not image_in_kb and len(data) > 5_000_000:
            raise UploadRejected("Images attached to a chat can be at most 5 MB.")
        if self.used_bytes(db, user_id) + len(data) > s.user_storage_quota_bytes:
            raise UploadRejected("Your storage is full. Delete some files first.")
        key = secrets.token_hex(16)
        folder = self.user_dir(user_id)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / key
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        fd = os.open(path, flags, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        doc = Document(
            user_id=user_id,
            knowledge_base_id=knowledge_base_id,
            conversation_id=conversation_id,
            name=clean_filename(filename),
            kind=kind.kind,
            media_type=kind.media_type,
            size_bytes=len(data),
            sha256=hashlib.sha256(data).hexdigest(),
            storage_key=key,
            # Chat images and workbooks aren't parsed: the model sees the image, and
            # workbooks are read with python_run.
            status="ready"
            if (kind.kind == "image" and not image_in_kb) or kind.kind == "xlsx"
            else "processing",
            chars=0,
        )
        db.add(doc)
        try:
            db.commit()
        except Exception:
            path.unlink(missing_ok=True)
            raise
        return doc

    def delete_documents(self, db: Session, docs: list[Document]) -> None:
        for doc in docs:
            try:
                self.path_for(doc).unlink(missing_ok=True)
            except (OSError, ValueError):
                log.warning("could not remove stored file for document %s", doc.id)
            db.delete(doc)
        db.commit()

    def remove_files_for(self, docs: list[Document]) -> None:
        """Remove stored files (rows are removed by the caller, e.g. via cascade)."""
        for doc in docs:
            try:
                self.path_for(doc).unlink(missing_ok=True)
            except (OSError, ValueError):
                log.warning("could not remove stored file for document %s", doc.id)

    def purge_user(self, user_id: str) -> None:
        import shutil

        folder = self.user_dir(user_id)
        if folder.is_dir() and folder.resolve().parent == self.settings.uploads_dir:
            shutil.rmtree(folder, ignore_errors=True)

    # -- processing -----------------------------------------------------------------------
    def schedule(self, doc_id: str) -> None:
        task = asyncio.get_running_loop().create_task(self.process(doc_id))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def resume_pending(self) -> None:
        with self.db.session() as db:
            ids = list(db.scalars(select(Document.id).where(Document.status == "processing")))
        for doc_id in ids:
            self.schedule(doc_id)

    async def wait_idle(self) -> None:
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    def _fail(self, doc_id: str, message: str) -> None:
        with self.db.session() as db:
            doc = db.get(Document, doc_id)
            if doc is not None:
                doc.status, doc.error = "failed", message[:300]
                db.commit()

    async def process(self, doc_id: str) -> None:
        async with self._sem:
            with self.db.session() as db:
                doc = db.get(Document, doc_id)
                if doc is None or doc.status != "processing":
                    return
                kind, path = doc.kind, self.path_for(doc)
                # A file attached to a private chat is never sent to the embedding
                # service (it may be in the cloud): keyword search only.
                private = bool(
                    doc.conversation_id
                    and db.scalar(
                        select(Conversation.private).where(Conversation.id == doc.conversation_id)
                    )
                )
            s = self.settings
            ocr = s.ocr_enabled and kind in ("pdf", "image")
            try:
                result = await run_parser(
                    kind,
                    path,
                    s.max_document_chars,
                    max(s.parse_timeout_seconds, s.ocr_timeout_seconds)
                    if ocr
                    else s.parse_timeout_seconds,
                    ocr=ocr,
                )
                passages = chunk_sections(result["sections"])
            except ParseError as exc:
                self._fail(doc_id, str(exc))
                return
            except Exception:
                log.exception("processing document %s failed", doc_id)
                self._fail(doc_id, "This file could not be processed.")
                return
            vectors = None
            model = None
            if self.embedder is not None and passages and not private:
                try:
                    vectors = await self.embedder.embed([p.text for p in passages])
                    model = self.embedder.model
                except EmbeddingError as exc:
                    # Still usable through keyword search.
                    log.warning("embedding document %s failed: %s", doc_id, exc)
            chars = sum(len(p.text) for p in passages)

            def write() -> None:
                with self.db.session() as db:
                    doc = db.get(Document, doc_id)
                    if doc is None:  # deleted while processing
                        return
                    db.execute(delete(Chunk).where(Chunk.document_id == doc_id))
                    for i, p in enumerate(passages):
                        db.add(
                            Chunk(
                                document_id=doc_id,
                                user_id=doc.user_id,
                                ord=i,
                                page=p.page,
                                text=p.text,
                                embedding=to_blob(vectors[i]) if vectors else None,
                            )
                        )
                    doc.status, doc.error = "ready", None
                    doc.chars, doc.pages = chars, result.get("pages")
                    doc.embedding_model = model
                    db.commit()

            try:
                await asyncio.to_thread(write)
            except Exception:
                log.exception("saving document %s failed", doc_id)
                self._fail(doc_id, "This file could not be saved.")

    # -- reading ---------------------------------------------------------------------------
    def document_text(self, db: Session, doc: Document) -> str:
        parts = db.scalars(
            select(Chunk.text).where(Chunk.document_id == doc.id).order_by(Chunk.ord)
        )
        return "\n\n".join(parts)

    def scope_document_ids(
        self,
        db: Session,
        user_id: str,
        knowledge_base_ids: list[str] | None,
        conversation_id: str | None,
    ) -> list[str]:
        """Ready documents a chat may search: the preset's knowledge bases (or all of the
        user's knowledge bases when the preset names none) plus this chat's own files."""
        kb_q = select(KnowledgeBase.id).where(KnowledgeBase.user_id == user_id)
        if knowledge_base_ids:
            kb_q = kb_q.where(KnowledgeBase.id.in_(knowledge_base_ids))
        kbs = list(db.scalars(kb_q))
        cond: list[ColumnElement[bool]] = [Document.knowledge_base_id.in_(kbs)] if kbs else []
        if conversation_id:
            cond.append(Document.conversation_id == conversation_id)
        if not cond:
            return []
        return list(
            db.scalars(
                select(Document.id).where(
                    Document.user_id == user_id,
                    Document.status == "ready",
                    or_(*cond),
                )
            )
        )

    def _keyword(self, db: Session, query: str, doc_ids: list[str]) -> list[int]:
        if self.db.is_sqlite:
            q = keyword_query(query)
            if q is None:
                return []
            stmt = text(
                "SELECT c.id FROM chunks_fts JOIN chunks c ON c.id = chunks_fts.rowid "
                "WHERE chunks_fts MATCH :q AND c.document_id IN :docs "
                "ORDER BY bm25(chunks_fts) LIMIT :lim"
            ).bindparams(bindparam("docs", expanding=True))
            return [r[0] for r in db.execute(stmt, {"q": q, "docs": doc_ids, "lim": CANDIDATES})]
        terms = [t for t in re.findall(r"\w+", query) if len(t) > 1][:MAX_TERMS]
        if not terms:
            return []
        rows = db.scalars(
            select(Chunk.id)
            .where(
                Chunk.document_id.in_(doc_ids), or_(*[Chunk.text.ilike(f"%{t}%") for t in terms])
            )
            .limit(CANDIDATES)
        )
        return list(rows)

    async def _vector(self, query: str, doc_ids: list[str]) -> list[int]:
        if self.embedder is None:
            return []
        model = self.embedder.model

        def load() -> tuple[list[int], list[bytes]]:
            with self.db.session() as db:
                rows = db.execute(
                    select(Chunk.id, Chunk.embedding)
                    .join(Document, Document.id == Chunk.document_id)
                    .where(
                        Chunk.document_id.in_(doc_ids),
                        Document.embedding_model == model,
                        Chunk.embedding.is_not(None),
                    )
                ).all()
            return [r[0] for r in rows], [bytes(r[1]) for r in rows if r[1] is not None]

        ids, blobs = await asyncio.to_thread(load)
        if not ids:
            return []
        try:
            (qv,) = await self.embedder.embed([query])
        except EmbeddingError as exc:
            log.warning("query embedding failed: %s", exc)
            return []
        matrix = np.vstack([from_blob(b) for b in blobs])
        if matrix.shape[1] != qv.shape[0]:
            return []
        sims = matrix @ qv
        order = np.argsort(-sims)[:CANDIDATES]
        return [ids[i] for i in order]

    async def search(
        self,
        user_id: str,
        query: str,
        *,
        knowledge_base_ids: list[str] | None = None,
        conversation_id: str | None = None,
        top_k: int = 6,
    ) -> list[Hit]:
        with self.db.session() as db:
            doc_ids = self.scope_document_ids(db, user_id, knowledge_base_ids, conversation_id)
            if not doc_ids:
                return []
            keyword = self._keyword(db, query, doc_ids)
        vector = await self._vector(query, doc_ids)
        scores = rrf(keyword, vector)
        best = sorted(scores, key=lambda c: -scores[c])[:top_k]
        if not best:
            return []
        with self.db.session() as db:
            rows = db.execute(
                select(Chunk, Document.name)
                .join(Document, Document.id == Chunk.document_id)
                .where(Chunk.id.in_(best), Chunk.user_id == user_id)
            ).all()
        by_id = {c.id: (c, name) for c, name in rows}
        return [
            Hit(cid, by_id[cid][0].document_id, by_id[cid][1], by_id[cid][0].page,
                by_id[cid][0].text, scores[cid])
            for cid in best
            if cid in by_id
        ]  # fmt: skip
