"""Memory tools. The model can suggest a memory (the user reviews it), search saved
memories, and ask to forget one (always needs the user's click)."""

from __future__ import annotations

from pydantic import Field
from sqlalchemy import select

from vero.agent.tools.base import ToolArgs, ToolContext, ToolError, ToolSpec
from vero.models import Memory
from vero.services.memory import (
    MAX_CONTENT,
    MemoryRejected,
    delete_memory,
    get_memory,
    propose_memory,
)

MAX_PROPOSALS_PER_TURN = 3


class MemoryPropose(ToolArgs):
    content: str = Field(
        min_length=1,
        max_length=MAX_CONTENT,
        description="One short, self-contained fact or preference about the user",
    )


class MemorySearch(ToolArgs):
    query: str = Field(min_length=1, max_length=200)


class MemoryForget(ToolArgs):
    id: str = Field(pattern=r"^[a-f0-9]{32}$", description="The id shown next to the memory")


async def _propose(ctx: ToolContext, a: MemoryPropose) -> str:
    made: list[str] = ctx.extra.setdefault("memory_proposals", [])
    if len(made) >= MAX_PROPOSALS_PER_TURN:
        raise ToolError("Enough memory suggestions for one reply; let the user review them.")
    with ctx.db.session() as db:
        try:
            p = propose_memory(
                db,
                ctx.settings,
                ctx.user_id,
                a.content,
                conversation_id=ctx.conversation_id,
                flagged=bool(ctx.extra.get("tainted")),
            )
        except MemoryRejected as exc:
            raise ToolError(str(exc)) from None
        if not p.created:
            state = "already saved" if p.memory.status == "active" else "already waiting for review"
            return f"Nothing new: this is {state}."
        made.append(p.memory.id)
        return (
            "Suggested. The user will see it and decide whether to save it; it is not "
            "saved yet. Tell them briefly what you suggested remembering."
        )


async def _search(ctx: ToolContext, a: MemorySearch) -> str:
    words = [w for w in a.query.casefold().split() if len(w) > 1][:8]
    with ctx.db.session() as db:
        items = list(
            db.scalars(
                select(Memory)
                .where(Memory.user_id == ctx.user_id, Memory.status == "active")
                .order_by(Memory.updated_at.desc())
            )
        )
    hits = [m for m in items if any(w in m.content.casefold() for w in words)][:20]
    if not hits:
        return "No saved memories match."
    return "\n".join(f"- [{m.id}] {m.content}" for m in hits)


async def _forget(ctx: ToolContext, a: MemoryForget) -> str:
    with ctx.db.session() as db:
        m = get_memory(db, ctx.user_id, a.id)
        if m is None:
            raise ToolError("No memory with that id")
        delete_memory(db, m, action="memory.forgotten")
        db.commit()
    return "Forgotten."


MEMORY_PROPOSE = ToolSpec(
    "memory_propose",
    "Suggest something to remember about the user across chats. The user reviews it "
    "before it is saved.",
    MemoryPropose,
    # Only creates a suggestion; nothing reaches memory without the user's review.
    "safe",
    _propose,
    untrusted_output=False,
)
MEMORY_SEARCH = ToolSpec(
    "memory_search",
    "Search the memories the user has saved.",
    MemorySearch,
    "safe",
    _search,
    # Memories were each approved by the user.
    untrusted_output=False,
)
MEMORY_FORGET = ToolSpec(
    "memory_forget",
    "Delete a saved memory by id. Always asks the user first.",
    MemoryForget,
    "write",
    _forget,
    untrusted_output=False,
    always_ask=True,
)
MEMORY_TOOLS = [MEMORY_PROPOSE, MEMORY_SEARCH, MEMORY_FORGET]
