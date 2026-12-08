"""Artifacts: what Vero makes in a chat that opens in a panel beside it.

Kinds and how the web app shows them (components/ArtifactPanel.tsx):
  markdown  rendered like a reply (no images, no HTML)
  table     CSV text, shown as a table, exportable as .csv
  chart     JSON (see ChartSpec), drawn by the app itself as SVG: no scripts
  mermaid   diagram source, drawn inside the sandboxed frame (mermaid has had XSS bugs)
  html      a small HTML/JS app, run only inside the sandboxed frame (api/artifacts.py)

Every change makes a new version, so nothing is lost: an edit by the user, a change by
Vero, or restoring an old version (which copies it forward). Every query filters on the
owner; an artifact belongs to one chat and is deleted with it.
"""

from __future__ import annotations

import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from vero.models import Artifact, ArtifactVersion, Conversation

Kind = Literal["markdown", "table", "chart", "mermaid", "html"]
KINDS: tuple[str, ...] = ("markdown", "table", "chart", "mermaid", "html")
MAX_CONTENT = 200_000
MAX_ARTIFACTS_PER_CHAT = 50
MAX_VERSIONS = 100  # older versions are dropped beyond this (the first is kept)


class ArtifactError(ValueError):
    pass


class VersionConflict(ArtifactError):
    """Saved on top of a version that is no longer the latest."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Series(_Strict):
    name: str = Field(min_length=1, max_length=100)
    values: list[float | None] = Field(max_length=2000)


class ChartSpec(_Strict):
    type: Literal["bar", "line", "area", "pie", "scatter"]
    title: str | None = Field(default=None, max_length=200)
    x: list[str | float] = Field(min_length=1, max_length=2000)
    series: list[Series] = Field(min_length=1, max_length=12)
    x_label: str | None = Field(default=None, max_length=100)
    y_label: str | None = Field(default=None, max_length=100)


CHART_HELP = (
    'JSON: {"type": "bar|line|area|pie|scatter", "title": "...", "x": [labels], '
    '"series": [{"name": "...", "values": [numbers, one per x]}], "x_label": "...", '
    '"y_label": "..."}'
)


def check_content(kind: str, content: str) -> str:
    """Refuses content the panel can't show. Returns it (charts normalised)."""
    if kind not in KINDS:
        raise ArtifactError(f"Unknown kind: {kind}")
    if len(content) > MAX_CONTENT:
        raise ArtifactError(f"Too long (max {MAX_CONTENT} characters)")
    if "\x00" in content:
        raise ArtifactError("Contains a NUL character")
    if kind == "chart":
        try:
            spec = ChartSpec.model_validate(json.loads(content))
        except (ValueError, ValidationError):
            raise ArtifactError(f"A chart must be {CHART_HELP}") from None
        if any(len(s.values) != len(spec.x) for s in spec.series):
            raise ArtifactError("Each series needs one value per x label")
        return spec.model_dump_json(exclude_none=True, indent=2)
    return content


def owned_artifact(db: Session, user_id: str, aid: str) -> Artifact | None:
    return db.scalar(select(Artifact).where(Artifact.id == aid, Artifact.user_id == user_id))


def chat_artifacts(db: Session, user_id: str, cid: str) -> list[Artifact]:
    return list(
        db.scalars(
            select(Artifact)
            .where(Artifact.user_id == user_id, Artifact.conversation_id == cid)
            .order_by(Artifact.created_at)
        )
    )


def version_of(db: Session, art: Artifact, number: int | None = None) -> ArtifactVersion | None:
    return db.scalar(
        select(ArtifactVersion).where(
            ArtifactVersion.artifact_id == art.id,
            ArtifactVersion.number == (art.version if number is None else number),
        )
    )


def create(
    db: Session, user_id: str, cid: str, kind: str, title: str, content: str, source: str
) -> Artifact:
    conv = db.get(Conversation, cid)
    if conv is None or conv.user_id != user_id:
        raise ArtifactError("No such chat")
    count = db.scalar(
        select(func.count()).select_from(Artifact).where(Artifact.conversation_id == cid)
    )
    if (count or 0) >= MAX_ARTIFACTS_PER_CHAT:
        raise ArtifactError("This chat has too many artifacts; update one instead")
    content = check_content(kind, content)
    art = Artifact(user_id=user_id, conversation_id=cid, kind=kind, title=title, version=1)
    db.add(art)
    db.flush()
    db.add(
        ArtifactVersion(artifact_id=art.id, number=1, title=title, content=content, source=source)
    )
    db.flush()
    return art


def update(
    db: Session,
    art: Artifact,
    content: str | None,
    title: str | None,
    source: str,
    *,
    base_version: int | None = None,
    restored_from: int | None = None,
) -> ArtifactVersion:
    """A new version on top of the latest. base_version: the version the edit was made on;
    if someone (Vero) changed it since, the edit is refused instead of silently undone."""
    if base_version is not None and base_version != art.version:
        raise VersionConflict(
            f"Changed since you opened it (now version {art.version}); reload to see it"
        )
    current = version_of(db, art)
    new_title = title if title is not None else (current.title if current else art.title)
    if content is None:
        content = current.content if current else ""
    new_content = check_content(art.kind, content)
    if current and current.content == new_content and current.title == new_title:
        return current  # nothing changed: no empty version
    art.version += 1
    art.title = new_title
    v = ArtifactVersion(
        artifact_id=art.id,
        number=art.version,
        title=new_title,
        content=new_content,
        source=source,
        restored_from=restored_from,
    )
    db.add(v)
    db.flush()
    _prune(db, art)
    return v


def restore(db: Session, art: Artifact, number: int) -> ArtifactVersion:
    old = version_of(db, art, number)
    if old is None:
        raise ArtifactError("No such version")
    return update(db, art, old.content, old.title, "restore", restored_from=number)


def _prune(db: Session, art: Artifact) -> None:
    numbers = list(
        db.scalars(
            select(ArtifactVersion.number)
            .where(ArtifactVersion.artifact_id == art.id)
            .order_by(ArtifactVersion.number)
        )
    )
    extra = len(numbers) - MAX_VERSIONS
    if extra <= 0:
        return
    drop = numbers[1 : 1 + extra]  # keep the first version and the newest ones
    for v in db.scalars(
        select(ArtifactVersion).where(
            ArtifactVersion.artifact_id == art.id, ArtifactVersion.number.in_(drop)
        )
    ):
        db.delete(v)


def turn_note(db: Session, user_id: str, cid: str, aid: str) -> str:
    """Added to the user's message when they ask about the artifact they have open."""
    art = owned_artifact(db, user_id, aid)
    if art is None or art.conversation_id != cid:
        return ""
    return (
        f'\n\n[The user has the artifact "{art.title}" open (id {art.id}, {art.kind}, '
        f"version {art.version}). To change it, read it with artifact_read and save the "
        "whole new content with artifact_update.]"
    )
