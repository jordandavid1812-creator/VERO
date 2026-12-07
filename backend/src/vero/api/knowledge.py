"""Knowledge bases, documents, chat attachments and cited passages. All user-scoped."""

from __future__ import annotations

from urllib.parse import unquote

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from vero.api.deps import current_user, get_db
from vero.api.schemas import (
    ChunkOut,
    DocumentOut,
    KnowledgeBaseIn,
    KnowledgeBaseOut,
    KnowledgeBasePatch,
    ObjId,
    StorageOut,
    UploadProgressOut,
    UploadStartIn,
    UploadStartOut,
)
from vero.knowledge.detect import ACCEPTED
from vero.knowledge.service import KnowledgeService, UploadRejected
from vero.knowledge.uploads import (
    CHUNK_BYTES,
    UploadSession,
    UploadSessionError,
    UploadSessions,
)
from vero.models import Chunk, Document, KnowledgeBase, User
from vero.services.audit import audit
from vero.services.chat import ConversationNotFoundError, get_owned_conversation

router = APIRouter(prefix="/api", tags=["knowledge"])

MAX_KNOWLEDGE_BASES = 100
MAX_DOCS_PER_CHAT = 50


def _svc(request: Request) -> KnowledgeService:
    svc: KnowledgeService = request.app.state.knowledge
    return svc


def _kb_out(db: Session, kb: KnowledgeBase) -> KnowledgeBaseOut:
    n = db.scalar(
        select(func.count()).select_from(Document).where(Document.knowledge_base_id == kb.id)
    )
    return KnowledgeBaseOut(
        id=kb.id, name=kb.name, description=kb.description, created_at=kb.created_at,
        documents=int(n or 0),
    )  # fmt: skip


def _doc_out(d: Document) -> DocumentOut:
    return DocumentOut(
        id=d.id, name=d.name, kind=d.kind, size_bytes=d.size_bytes, status=d.status,
        error=d.error, chars=d.chars, pages=d.pages, knowledge_base_id=d.knowledge_base_id,
        conversation_id=d.conversation_id, created_at=d.created_at,
    )  # fmt: skip


def _owned_kb(db: Session, user: User, kid: str) -> KnowledgeBase:
    kb = db.scalar(
        select(KnowledgeBase).where(KnowledgeBase.id == kid, KnowledgeBase.user_id == user.id)
    )
    if kb is None:
        raise HTTPException(404, "Knowledge base not found")
    return kb


def _owned_doc(db: Session, user: User, did: str) -> Document:
    d = db.scalar(select(Document).where(Document.id == did, Document.user_id == user.id))
    if d is None:
        raise HTTPException(404, "Document not found")
    return d


async def _read_body(request: Request, limit: int) -> bytes:
    """Read the raw upload, refusing to buffer more than the limit."""
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > limit:
        raise HTTPException(413, f"Files can be at most {limit // 1_000_000} MB.")
    buf = bytearray()
    async for chunk in request.stream():
        buf += chunk
        if len(buf) > limit:
            raise HTTPException(413, f"Files can be at most {limit // 1_000_000} MB.")
    return bytes(buf)


def _filename(name: str) -> str:
    name = unquote(name).strip()
    if not name or len(name) > 255:
        raise HTTPException(400, "A file name (up to 255 characters) is required.")
    return name


@router.get("/knowledge/storage", response_model=StorageOut)
def storage(
    request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> StorageOut:
    s = request.app.state.settings
    return StorageOut(
        used_bytes=_svc(request).used_bytes(db, user.id),
        quota_bytes=s.user_storage_quota_bytes,
        upload_max_bytes=s.upload_max_bytes,
        accepted=ACCEPTED,
        vector_search=s.embeddings_enabled,
        ocr=s.ocr_enabled,
    )


@router.get("/knowledge", response_model=list[KnowledgeBaseOut])
def list_kbs(
    user: User = Depends(current_user), db: Session = Depends(get_db)
) -> list[KnowledgeBaseOut]:
    kbs = db.scalars(
        select(KnowledgeBase)
        .where(KnowledgeBase.user_id == user.id)
        .order_by(KnowledgeBase.created_at)
    )
    return [_kb_out(db, kb) for kb in kbs]


@router.post("/knowledge", response_model=KnowledgeBaseOut, status_code=201)
def create_kb(
    body: KnowledgeBaseIn, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> KnowledgeBaseOut:
    count = db.scalar(
        select(func.count()).select_from(KnowledgeBase).where(KnowledgeBase.user_id == user.id)
    )
    if (count or 0) >= MAX_KNOWLEDGE_BASES:
        raise HTTPException(400, f"At most {MAX_KNOWLEDGE_BASES} knowledge bases")
    kb = KnowledgeBase(user_id=user.id, name=body.name, description=body.description)
    db.add(kb)
    audit(db, user.id, "knowledge.created", knowledge_base=kb.id)
    db.commit()
    return _kb_out(db, kb)


@router.patch("/knowledge/{kid}", response_model=KnowledgeBaseOut)
def patch_kb(
    kid: ObjId,
    body: KnowledgeBasePatch,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> KnowledgeBaseOut:
    kb = _owned_kb(db, user, kid)
    if body.name is not None:
        kb.name = body.name
    if body.description is not None:
        kb.description = body.description
    db.commit()
    return _kb_out(db, kb)


@router.delete("/knowledge/{kid}", status_code=204)
def delete_kb(
    kid: ObjId, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> None:
    kb = _owned_kb(db, user, kid)
    docs = list(db.scalars(select(Document).where(Document.knowledge_base_id == kb.id)))
    _svc(request).remove_files_for(docs)
    db.delete(kb)  # documents and chunks go by cascade
    audit(db, user.id, "knowledge.deleted", knowledge_base=kid, documents=len(docs))
    db.commit()


@router.get("/knowledge/{kid}/documents", response_model=list[DocumentOut])
def list_docs(
    kid: ObjId, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> list[DocumentOut]:
    kb = _owned_kb(db, user, kid)
    docs = db.scalars(
        select(Document).where(Document.knowledge_base_id == kb.id).order_by(Document.created_at)
    )
    return [_doc_out(d) for d in docs]


def _finish_upload(
    request: Request,
    db: Session,
    user: User,
    name: str,
    data: bytes,
    *,
    knowledge_base_id: str | None = None,
    conversation_id: str | None = None,
) -> DocumentOut:
    """Store an upload (one request or assembled chunks) and start reading it."""
    svc = _svc(request)
    try:
        doc = svc.store_upload(
            db,
            user.id,
            _filename(name),
            data,
            knowledge_base_id=knowledge_base_id,
            conversation_id=conversation_id,
        )
    except UploadRejected as exc:
        raise HTTPException(400, str(exc)) from None
    if knowledge_base_id:
        audit(
            db, user.id, "knowledge.uploaded", document=doc.id, kind=doc.kind, size=doc.size_bytes
        )
        db.commit()
    if doc.status == "processing":
        svc.schedule(doc.id)
    return _doc_out(doc)


def _owned_chat_with_room(db: Session, user: User, cid: str) -> str:
    try:
        conv = get_owned_conversation(db, user.id, cid)
    except ConversationNotFoundError:
        raise HTTPException(404, "Chat not found") from None
    count = db.scalar(
        select(func.count()).select_from(Document).where(Document.conversation_id == conv.id)
    )
    if (count or 0) >= MAX_DOCS_PER_CHAT:
        raise HTTPException(400, f"At most {MAX_DOCS_PER_CHAT} files per chat")
    return conv.id


@router.post("/knowledge/{kid}/documents", response_model=DocumentOut, status_code=201)
async def upload_doc(
    kid: ObjId,
    request: Request,
    name: str = Query(min_length=1, max_length=1000),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> DocumentOut:
    kb = _owned_kb(db, user, kid)
    data = await _read_body(request, request.app.state.settings.upload_max_bytes)
    return _finish_upload(request, db, user, name, data, knowledge_base_id=kb.id)


@router.post("/chats/{cid}/attachments", response_model=DocumentOut, status_code=201)
async def attach(
    cid: ObjId,
    request: Request,
    name: str = Query(min_length=1, max_length=1000),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> DocumentOut:
    conv_id = _owned_chat_with_room(db, user, cid)
    data = await _read_body(request, request.app.state.settings.upload_max_bytes)
    return _finish_upload(request, db, user, name, data, conversation_id=conv_id)


# -- chunked uploads (large files; see knowledge/uploads.py) ------------------------------
def _sessions(request: Request) -> UploadSessions:
    sessions: UploadSessions = request.app.state.uploads
    return sessions


def _session(request: Request, user: User, sid: str) -> UploadSession:
    try:
        return _sessions(request).get(user.id, sid)
    except UploadSessionError as exc:
        raise HTTPException(exc.status, str(exc)) from None


@router.post("/uploads", response_model=UploadStartOut, status_code=201)
def start_upload(
    body: UploadStartIn,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> UploadStartOut:
    s = request.app.state.settings
    if (body.knowledge_base_id is None) == (body.conversation_id is None):
        raise HTTPException(422, "Give exactly one of knowledge_base_id or conversation_id")
    kb_id = _owned_kb(db, user, body.knowledge_base_id).id if body.knowledge_base_id else None
    conv_id = (
        _owned_chat_with_room(db, user, body.conversation_id) if body.conversation_id else None
    )
    name = _filename(body.name)
    if body.size > s.upload_max_bytes:
        raise HTTPException(413, f"Files can be at most {s.upload_max_bytes // 1_000_000} MB.")
    svc, sessions = _svc(request), _sessions(request)
    used = svc.used_bytes(db, user.id) + sessions.pending_bytes(user.id)
    if used + body.size > s.user_storage_quota_bytes:
        raise HTTPException(400, "Your storage is full. Delete some files first.")
    try:
        sess = sessions.start(
            svc.user_dir(user.id),
            user.id,
            name,
            body.size,
            knowledge_base_id=kb_id,
            conversation_id=conv_id,
        )
    except UploadSessionError as exc:
        raise HTTPException(exc.status, str(exc)) from None
    return UploadStartOut(id=sess.id, chunk_bytes=CHUNK_BYTES)


@router.put("/uploads/{sid}", response_model=UploadProgressOut)
async def upload_chunk(
    sid: ObjId,
    request: Request,
    offset: int = Query(ge=0),
    user: User = Depends(current_user),
) -> UploadProgressOut:
    sess = _session(request, user, sid)
    data = await _read_body(request, CHUNK_BYTES)
    try:
        received = await _sessions(request).append(sess, offset, data)
    except UploadSessionError as exc:
        raise HTTPException(exc.status, str(exc)) from None
    return UploadProgressOut(received=received, size=sess.size)


@router.post("/uploads/{sid}/complete", response_model=DocumentOut, status_code=201)
async def complete_upload(
    sid: ObjId,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> DocumentOut:
    sess = _session(request, user, sid)
    try:
        data = await _sessions(request).take(sess)
    except UploadSessionError as exc:
        raise HTTPException(exc.status, str(exc)) from None
    # The target may have been deleted meanwhile; check ownership again.
    if sess.knowledge_base_id:
        kb_id = _owned_kb(db, user, sess.knowledge_base_id).id
        return _finish_upload(request, db, user, sess.name, data, knowledge_base_id=kb_id)
    assert sess.conversation_id is not None
    conv_id = _owned_chat_with_room(db, user, sess.conversation_id)
    return _finish_upload(request, db, user, sess.name, data, conversation_id=conv_id)


@router.delete("/uploads/{sid}", status_code=204)
def cancel_upload(sid: ObjId, request: Request, user: User = Depends(current_user)) -> None:
    _sessions(request).discard(_session(request, user, sid).id)


@router.get("/documents/{did}", response_model=DocumentOut)
def get_doc(
    did: ObjId, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> DocumentOut:
    return _doc_out(_owned_doc(db, user, did))


@router.get("/documents/{did}/file")
def get_file(
    did: ObjId, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> Response:
    """The original file. Images are shown inline (for previews); everything else is a
    download, so an uploaded HTML file can never run in Vero's origin."""
    doc = _owned_doc(db, user, did)
    try:
        data = _svc(request).path_for(doc).read_bytes()
    except OSError:
        raise HTTPException(404, "File missing") from None
    inline = doc.kind == "image"
    disposition = "inline" if inline else "attachment"
    safe_name = doc.name.encode("ascii", "replace").decode().replace('"', "")
    return Response(
        data,
        media_type=doc.media_type if inline else "application/octet-stream",
        headers={
            "content-disposition": f'{disposition}; filename="{safe_name}"',
            "content-security-policy": "default-src 'none'; sandbox",
            "x-content-type-options": "nosniff",
            "cache-control": "private, no-store",
        },
    )


@router.delete("/documents/{did}", status_code=204)
def delete_doc(
    did: ObjId, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> None:
    doc = _owned_doc(db, user, did)
    audit(db, user.id, "knowledge.document_deleted", document=did)
    _svc(request).delete_documents(db, [doc])


@router.get("/chunks/{chunk_id}", response_model=ChunkOut)
def get_chunk(
    chunk_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> ChunkOut:
    row = db.execute(
        select(Chunk, Document.name)
        .join(Document, Document.id == Chunk.document_id)
        .where(Chunk.id == chunk_id, Chunk.user_id == user.id, Document.user_id == user.id)
    ).first()
    if row is None:
        raise HTTPException(404, "Passage not found")
    c, name = row
    return ChunkOut(chunk_id=c.id, document_id=c.document_id, document_name=name, page=c.page,
                    text=c.text)  # fmt: skip
