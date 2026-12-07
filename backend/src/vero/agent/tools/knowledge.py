"""knowledge_search: find passages in the user's documents, with numbered citations."""

from __future__ import annotations

from typing import Any

from pydantic import Field

from vero.agent.tools.base import ToolArgs, ToolContext, ToolError, ToolSpec


class KnowledgeSearchArgs(ToolArgs):
    query: str = Field(
        min_length=1,
        max_length=500,
        description="What to look for, in natural words (key terms help keyword matching).",
    )
    top_k: int = Field(default=6, ge=1, le=10, description="How many passages to return")


def _label(name: str, page: int | None) -> str:
    return f"{name}, page {page}" if page else name


async def _search(ctx: ToolContext, args: KnowledgeSearchArgs) -> str:
    service = ctx.extra.get("knowledge")
    if service is None:
        raise ToolError("Knowledge search is not available.")
    hits = await service.search(
        ctx.user_id,
        args.query,
        knowledge_base_ids=ctx.extra.get("knowledge_base_ids") or None,
        conversation_id=ctx.conversation_id,
        top_k=args.top_k,
    )
    if not hits:
        return "No matching passages in the user's documents."
    # Citation numbers are stable for the whole turn: the same passage keeps its number.
    citations: list[dict[str, Any]] = ctx.extra.setdefault("citations", [])
    known = {c["chunk_id"]: c["n"] for c in citations}
    blocks = []
    for h in hits:
        n = known.get(h.chunk_id)
        if n is None:
            n = len(citations) + 1
            known[h.chunk_id] = n
            citations.append(
                {
                    "n": n,
                    "chunk_id": h.chunk_id,
                    "document_id": h.document_id,
                    "document_name": h.document_name,
                    "page": h.page,
                }
            )
        blocks.append(f"[S{n}] {_label(h.document_name, h.page)}\n{h.text}")
    return (
        "\n\n---\n\n".join(blocks)
        + "\n\nCite these as [S1], [S2]... right after the statements they support."
    )


KNOWLEDGE_SEARCH = ToolSpec(
    "knowledge_search",
    "Search the user's uploaded documents (knowledge bases and files attached to this "
    "chat). Returns numbered passages to cite as [S1], [S2]...",
    KnowledgeSearchArgs,
    "safe",
    _search,
    external_content=True,
)
