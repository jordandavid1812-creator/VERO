"""Artifact tools: make or change something that opens in a panel beside this chat.

Risk "safe": an artifact only changes what is shown in this chat, like the reply itself.
It can't send, delete or reach anything outside Vero, and it isn't memory. HTML and
diagrams only ever run inside the sandboxed frame (no network, no cookies, no access to
the app), so a prompt-injected artifact can't act for the user either.
"""

from __future__ import annotations

from pydantic import Field
from sqlalchemy.orm import Session

from vero.agent.tools.base import ToolArgs, ToolContext, ToolError, ToolSpec
from vero.models import Artifact
from vero.services import artifacts as svc

ArtId = Field(pattern=r"^[a-f0-9]{32}$", description="The artifact's id")


class ArtCreate(ToolArgs):
    kind: svc.Kind = Field(
        description=(
            "markdown: a document. table: CSV with a header row. chart: "
            + svc.CHART_HELP
            + ". mermaid: a Mermaid diagram. html: one self-contained HTML page (inline CSS "
            "and JS only; it has no network access, so no CDN scripts, fetch or images "
            "from the web)."
        )
    )
    title: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1, max_length=svc.MAX_CONTENT)


class ArtUpdate(ToolArgs):
    id: str = ArtId
    content: str = Field(
        min_length=1, max_length=svc.MAX_CONTENT, description="The whole new content"
    )
    title: str | None = Field(default=None, min_length=1, max_length=200)


class ArtRead(ToolArgs):
    id: str = ArtId
    version: int | None = Field(default=None, ge=1, description="Leave out for the latest")


class ArtList(ToolArgs):
    pass


def _ref(art_id: str) -> str:
    return f"vero-artifact:{art_id}"  # the app opens the panel when it sees this


async def _create(ctx: ToolContext, a: ArtCreate) -> str:
    with ctx.db.session() as db:
        try:
            art = svc.create(
                db, ctx.user_id, ctx.conversation_id, a.kind, a.title, a.content, "vero"
            )
        except svc.ArtifactError as exc:
            raise ToolError(str(exc)) from None
        db.commit()
        return f'Created {art.kind} artifact "{art.title}" (version 1). {_ref(art.id)}'


def _mine(ctx: ToolContext, db: Session, aid: str) -> Artifact:
    art = svc.owned_artifact(db, ctx.user_id, aid)
    if art is None or art.conversation_id != ctx.conversation_id:
        raise ToolError("No artifact with that id in this chat")
    return art


async def _update(ctx: ToolContext, a: ArtUpdate) -> str:
    with ctx.db.session() as db:
        art = _mine(ctx, db, a.id)
        try:
            v = svc.update(db, art, a.content, a.title, "vero")
        except svc.ArtifactError as exc:
            raise ToolError(str(exc)) from None
        db.commit()
        return f'Updated "{art.title}" to version {v.number}. {_ref(art.id)}'


async def _read(ctx: ToolContext, a: ArtRead) -> str:
    with ctx.db.session() as db:
        art = _mine(ctx, db, a.id)
        v = svc.version_of(db, art, a.version)
        if v is None:
            raise ToolError("No such version")
        return f"# {v.title} ({art.kind}, version {v.number} of {art.version})\n\n{v.content}"


async def _list(ctx: ToolContext, _a: ArtList) -> str:
    with ctx.db.session() as db:
        arts = svc.chat_artifacts(db, ctx.user_id, ctx.conversation_id)
        if not arts:
            return "No artifacts in this chat."
        return "\n".join(f"- [{x.id}] {x.title} ({x.kind}, version {x.version})" for x in arts)


ARTIFACT_TOOLS = [
    ToolSpec(
        "artifact_create",
        "Open something in a panel beside the chat that the user can view, edit and keep: "
        "a document, a table, a chart, a diagram or a small interactive HTML app. Use it "
        "for substantial content the user will reuse or change, not for short answers.",
        ArtCreate,
        "safe",
        _create,
        untrusted_output=False,
    ),
    ToolSpec(
        "artifact_update",
        "Replace an artifact's content (a new version; old versions are kept).",
        ArtUpdate,
        "safe",
        _update,
        untrusted_output=False,
    ),
    ToolSpec("artifact_read", "Read an artifact of this chat.", ArtRead, "safe", _read),
    ToolSpec(
        "artifact_list",
        "List the artifacts of this chat.",
        ArtList,
        "safe",
        _list,
        untrusted_output=False,
    ),
]
ARTIFACT_TOOL_NAMES = frozenset(t.name for t in ARTIFACT_TOOLS)
