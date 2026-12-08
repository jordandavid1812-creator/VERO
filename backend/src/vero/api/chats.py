from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from vero.agent.hooks import HookBlocked
from vero.agent.tools.web import search_backend
from vero.api.deps import current_user, get_db
from vero.api.schemas import (
    BranchIn,
    ChatCreate,
    ChatDetailOut,
    ChatOut,
    ChatPatch,
    CompactOut,
    ForkIn,
    MessageOut,
    RetryIn,
    SearchHitOut,
    SendIn,
)
from vero.mcp.manager import PromptError
from vero.models import Conversation, Message, Preset, User, utcnow
from vero.providers.registry import UnknownModelError
from vero.services.audit import audit
from vero.services.branches import path_to, sibling_ids
from vero.services.chat import (
    CURRENT_BRANCH,
    AttachmentError,
    BranchError,
    CompactionError,
    ConversationBusyError,
    ConversationNotFoundError,
    PrivateUnavailableError,
    ResearchUnavailableError,
    get_owned_conversation,
)
from vero.services.compaction import summary_info
from vero.services.search import search_chats
from vero.services.temporary import erase_conversation

router = APIRouter(prefix="/api", tags=["chats"])


def _chat_out(c: Conversation) -> ChatOut:
    return ChatOut(
        id=c.id,
        title=c.title,
        model=c.model,
        mode=c.mode or "think",
        preset_id=c.preset_id,
        total_cost_usd=round(c.total_cost_usd or 0.0, 6),
        created_at=c.created_at,
        updated_at=c.updated_at,
        temporary=bool(c.temporary),
        private=bool(c.private),
        expires_at=c.expires_at,
        forked_from=c.forked_from,
        trust_code=bool(c.trust_code),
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
        .where(Conversation.user_id == user.id, Conversation.temporary.is_(False))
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
    mode = (
        body.mode
        or (preset.mode if preset and preset.mode else None)
        or request.app.state.prefs.value(db, user, "chat.default_mode")
    )
    conv = Conversation(user_id=user.id, model=model, mode=mode, preset_id=body.preset_id)
    if body.private:
        # Answered only by a local model; chosen now and never changed.
        local = reg.private_model(
            body.model if body.model and reg.is_local(body.model) else None
        ) or reg.private_model(request.app.state.settings.private_model)
        if local is None:
            raise HTTPException(
                400, "Private chats need a local model, and none is set up on this server."
            )
        if body.model and not reg.is_local(body.model):
            raise HTTPException(400, "A private chat can only use a local model.")
        conv.private = True
        conv.model = local
    if body.temporary:
        hours = request.app.state.settings.temporary_chat_hours
        conv.temporary = True
        conv.expires_at = utcnow() + timedelta(hours=hours)
    db.add(conv)
    db.commit()
    return _chat_out(conv)


@router.get("/chats/{cid}", response_model=ChatDetailOut)
def get_chat(
    cid: str, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> ChatDetailOut:
    conv = _owned(db, user, cid)
    msgs = list(
        db.scalars(
            select(Message)
            .where(Message.conversation_id == conv.id, Message.user_id == user.id)
            .order_by(Message.seq)
        )
    )
    path = path_to(msgs, conv.leaf_id)
    versions = sibling_ids(msgs, path)
    summary, upto = summary_info(conv, {m.id for m in path})
    parent_title = None
    if conv.forked_from:
        src = db.scalar(
            select(Conversation).where(
                Conversation.id == conv.forked_from, Conversation.user_id == user.id
            )
        )
        parent_title = src.title if src is not None else None
    return ChatDetailOut(
        **_chat_out(conv).model_dump(),
        summary=summary,
        summary_upto_id=upto,
        forked_from_title=parent_title,
        messages=[
            MessageOut(
                id=m.id,
                seq=m.seq,
                parent_id=m.parent_id,
                sibling_ids=versions.get(m.id, [m.id]),
                role=m.role,
                content=m.content,
                model=m.model,
                status=m.status,
                cost_usd=m.cost_usd,
                tool_steps=list(m.tool_steps or []),
                attachments=list(m.attachments or []),
                sources=list(m.sources or []),
                mode=m.mode,
                reasoning=m.reasoning,
                check=m.check,
                route=m.route,
                created_at=m.created_at,
            )
            for m in path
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
        if conv.private and not request.app.state.registry.is_local(changes["model"]):
            raise HTTPException(400, "A private chat can only use a local model.")
        conv.model = changes["model"]
    if "preset_id" in changes:
        _check_preset(db, user, changes["preset_id"])
        conv.preset_id = changes["preset_id"]
    if changes.get("mode"):
        conv.mode = changes["mode"]
    if changes.get("trust_code") is not None:
        conv.trust_code = changes["trust_code"]
        audit(db, user.id, "chat.trust_code", conversation=conv.id, on=conv.trust_code)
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
    erase_conversation(db, request.app.state.settings, request.app.state.knowledge, conv)


@router.get("/research")
def research_status(request: Request, _user: User = Depends(current_user)) -> dict[str, Any]:
    """Whether the Research switch is offered, what it looks in, and its caps."""
    s = request.app.state.settings
    overrides = request.app.state.chat.tool_context_overrides
    return {
        "available": s.enable_research,
        "web": search_backend(s) is not None or overrides.get("search") is not None,
        "max_questions": s.research_max_questions,
        "max_sources": s.research_max_sources,
        "max_budget_usd": s.research_max_budget_usd,
    }


def _sse(event: dict[str, Any]) -> str:
    return f"event: {event['event']}\ndata: {json.dumps(event['data'])}\n\n"


@router.post("/chats/{cid}/messages")
async def send_message(
    cid: str, body: SendIn, request: Request, user: User = Depends(current_user)
) -> StreamingResponse:
    settings = request.app.state.settings
    if len(body.content) > settings.max_message_chars:
        raise HTTPException(413, f"Message too long (max {settings.max_message_chars} chars)")
    parent = body.parent_id if "parent_id" in body.model_fields_set else CURRENT_BRANCH
    return await _turn_response(
        request,
        user,
        cid,
        body.content,
        body.model,
        body.attachments,
        parent_id=parent,
        artifact_id=body.artifact_id,
        research=body.research,
    )


@router.post("/chats/{cid}/messages/{mid}/retry")
async def retry_message(
    cid: str, mid: int, body: RetryIn, request: Request, user: User = Depends(current_user)
) -> StreamingResponse:
    """Answer again: a new version of the reply, beside the old one."""
    return await _turn_response(request, user, cid, "", body.model, [], retry_of=mid)


async def _turn_response(
    request: Request,
    user: User,
    cid: str,
    content: str,
    model: str | None,
    attachments: list[str],
    *,
    parent_id: int | None = CURRENT_BRANCH,
    retry_of: int | None = None,
    artifact_id: str | None = None,
    research: bool = False,
) -> StreamingResponse:
    try:
        events = await request.app.state.chat.run_turn(
            user.id,
            cid,
            content,
            model,
            attachments,
            parent_id=parent_id,
            retry_of=retry_of,
            artifact_id=artifact_id,
            research=research,
        )
    except (
        AttachmentError,
        BranchError,
        HookBlocked,
        PromptError,
        PrivateUnavailableError,
        ResearchUnavailableError,
    ) as exc:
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


@router.post("/chats/{cid}/branch", response_model=ChatDetailOut)
def select_branch(
    cid: str,
    body: BranchIn,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> ChatDetailOut:
    """Show another version: the branch containing message_id, where it last ended."""
    try:
        request.app.state.chat.select_branch(user.id, cid, body.message_id)
    except ConversationNotFoundError:
        raise HTTPException(404, "Chat not found") from None
    except BranchError as exc:
        raise HTTPException(404, str(exc)) from None
    except ConversationBusyError:
        raise HTTPException(409, "Wait until the reply has finished") from None
    db.expire_all()
    return get_chat(cid, user, db)


@router.post("/chats/{cid}/fork", response_model=ChatOut, status_code=201)
def fork_chat(
    cid: str,
    body: ForkIn,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> ChatOut:
    """Copy the conversation up to a message into a new, separate chat."""
    try:
        new_id = request.app.state.chat.fork(user.id, cid, body.message_id)
    except ConversationNotFoundError:
        raise HTTPException(404, "Chat not found") from None
    except BranchError as exc:
        raise HTTPException(400, str(exc)) from None
    return _chat_out(_owned(db, user, new_id))


@router.post("/chats/{cid}/compact", response_model=CompactOut)
async def compact_chat(
    cid: str, request: Request, user: User = Depends(current_user)
) -> CompactOut:
    """Summarise the earlier messages now (the model then sees the summary instead)."""
    try:
        out = await request.app.state.chat.compact(user.id, cid)
    except ConversationNotFoundError:
        raise HTTPException(404, "Chat not found") from None
    except ConversationBusyError:
        raise HTTPException(409, "Wait until the reply has finished") from None
    except CompactionError as exc:
        raise HTTPException(exc.status, str(exc)) from None
    return CompactOut(**out)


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
