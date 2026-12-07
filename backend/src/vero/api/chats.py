from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from vero.api.deps import current_user, get_db
from vero.api.schemas import (
    ChatCreate,
    ChatDetailOut,
    ChatOut,
    ChatPatch,
    MessageOut,
    SearchHitOut,
    SendIn,
)
from vero.models import Conversation, Document, Message, Preset, User
from vero.providers.registry import UnknownModelError
from vero.services.chat import (
    AttachmentError,
    ConversationBusyError,
    ConversationNotFoundError,
    get_owned_conversation,
)
from vero.services.search import search_chats
from vero.services.transcripts import purge_conversation

router = APIRouter(prefix="/api", tags=["chats"])


def _chat_out(c: Conversation) -> ChatOut:
    return ChatOut(
        id=c.id,
        title=c.title,
        model=c.model,
        preset_id=c.preset_id,
        total_cost_usd=round(c.total_cost_usd or 0.0, 6),
        created_at=c.created_at,
        updated_at=c.updated_at,
    )


def _owned(db: Session, user: User, cid: str) -> Conversation:
    try:
        return get_owned_conversation(db, user.id, cid)
    except ConversationNotFoundError:
        raise HTTPException(404, "Chat not found") from None


def _check_preset(db: Session, user: User, preset_id: str | None) -> Preset | None:
    if preset_id is None:
        return None
    p = db.scalar(select(Preset).where(Preset.id == preset_id, Preset.user_id == user.id))
    if p is None:
        raise HTTPException(404, "Preset not found")
    return p


@router.get("/chats", response_model=list[ChatOut])
def list_chats(
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
    limit: int = Query(100, ge=1, le=500),
) -> list[ChatOut]:
    rows = db.scalars(
        select(Conversation)
        .where(Conversation.user_id == user.id)
        .order_by(Conversation.updated_at.desc())
        .limit(limit)
    )
    return [_chat_out(c) for c in rows]


@router.post("/chats", response_model=ChatOut, status_code=201)
def create_chat(
    body: ChatCreate,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> ChatOut:
    reg = request.app.state.registry
    preset = _check_preset(db, user, body.preset_id)
    model = (
        body.model
        or (preset.model if preset and preset.model else None)
        or request.app.state.settings.default_model
    )
    if not reg.is_known(model):
        if body.model:
            raise HTTPException(400, "Unknown model")
        models = reg.models()
        if not models:
            raise HTTPException(503, "No models configured")
        model = models[0].id
    conv = Conversation(user_id=user.id, model=model, preset_id=body.preset_id)
    db.add(conv)
    db.commit()
    return _chat_out(conv)


@router.get("/chats/{cid}", response_model=ChatDetailOut)
def get_chat(
    cid: str, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> ChatDetailOut:
    conv = _owned(db, user, cid)
    msgs = db.scalars(
        select(Message)
        .where(Message.conversation_id == conv.id, Message.user_id == user.id)
        .order_by(Message.seq)
    )
    return ChatDetailOut(
        **_chat_out(conv).model_dump(),
        messages=[
            MessageOut(
                id=m.id,
                seq=m.seq,
                role=m.role,
                content=m.content,
                model=m.model,
                status=m.status,
                cost_usd=m.cost_usd,
                tool_steps=list(m.tool_steps or []),
                attachments=list(m.attachments or []),
                sources=list(m.sources or []),
                created_at=m.created_at,
            )
            for m in msgs
        ],
    )


@router.patch("/chats/{cid}", response_model=ChatOut)
def patch_chat(
    cid: str,
    body: ChatPatch,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> ChatOut:
    conv = _owned(db, user, cid)
    changes = body.model_dump(exclude_unset=True)
    if "model" in changes and changes["model"] is not None:
        if not request.app.state.registry.is_known(changes["model"]):
            raise HTTPException(400, "Unknown model")
        conv.model = changes["model"]
    if "preset_id" in changes:
        _check_preset(db, user, changes["preset_id"])
        conv.preset_id = changes["preset_id"]
    if changes.get("title"):
        conv.title = changes["title"].strip()
        conv.title_generated = True
    db.commit()
    return _chat_out(conv)


@router.delete("/chats/{cid}", status_code=204)
def delete_chat(
    cid: str,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> None:
    conv = _owned(db, user, cid)
    files = list(db.scalars(select(Document).where(Document.conversation_id == conv.id)))
    request.app.state.knowledge.remove_files_for(files)
    db.delete(conv)  # attached documents and their passages go by cascade
    db.commit()
    # Also erase the Agent SDK's on-disk transcripts for this chat.
    settings = request.app.state.settings
    purge_conversation(settings.claude_home, settings.claude_cwd, user.id, cid)


def _sse(event: dict[str, Any]) -> str:
    return f"event: {event['event']}\ndata: {json.dumps(event['data'])}\n\n"


@router.post("/chats/{cid}/messages")
async def send_message(
    cid: str, body: SendIn, request: Request, user: User = Depends(current_user)
) -> StreamingResponse:
    settings = request.app.state.settings
    if len(body.content) > settings.max_message_chars:
        raise HTTPException(413, f"Message too long (max {settings.max_message_chars} chars)")
    try:
        events = await request.app.state.chat.run_turn(
            user.id, cid, body.content, body.model, body.attachments
        )
    except AttachmentError as exc:
        raise HTTPException(400, str(exc)) from None
    except ConversationNotFoundError:
        raise HTTPException(404, "Chat not found") from None
    except UnknownModelError:
        raise HTTPException(400, "Unknown model") from None
    except ConversationBusyError:
        raise HTTPException(409, "A reply is already being generated for this chat") from None

    async def body_iter() -> AsyncIterator[str]:
        async for ev in events:
            yield _sse(ev)

    return StreamingResponse(
        body_iter(),
        media_type="text/event-stream",
        headers={
            # no-transform: stops proxies (including Next.js gzip) from buffering the stream.
            "cache-control": "no-store, no-transform",
            "x-accel-buffering": "no",
        },
    )


@router.get("/search", response_model=list[SearchHitOut])
def search(
    request: Request,
    q: str = Query(..., min_length=1, max_length=200),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> list[SearchHitOut]:
    hits = search_chats(db, user.id, q, request.app.state.db.is_sqlite)
    return [
        SearchHitOut(
            conversation_id=h.conversation_id,
            title=h.title,
            message_id=h.message_id,
            snippet=h.snippet,
        )
        for h in hits
    ]
