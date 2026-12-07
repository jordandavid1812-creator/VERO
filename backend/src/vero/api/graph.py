"""Knowledge graph memory: browse, approve, add, edit, merge and delete entries and facts.

Only the signed-in user (session + CSRF) approves anything; the model can only create
suggestions through the memory_graph_propose tool. Every query is scoped to the user.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from vero.api.deps import current_user, get_db
from vero.api.schemas import ObjId
from vero.models import GraphEntity, GraphRelation, User
from vero.services import graph
from vero.services.graph import GraphNotFound
from vero.services.memory import MemoryLimit, MemoryRejected

router = APIRouter(prefix="/api/graph", tags=["graph"])

Kind = Literal["person", "project", "place", "organisation", "goal", "other"]
Predicate = Literal["works_on", "decided", "prefers", "deadline", "related_to"]


class EntityOut(BaseModel):
    id: str
    name: str
    kind: str
    description: str
    status: str
    source: str
    flagged: bool
    conversation_id: str | None
    created_at: datetime
    updated_at: datetime


class RelationOut(BaseModel):
    id: str
    subject_id: str
    predicate: str
    object_id: str | None
    value: str
    happened_at: datetime | None
    status: str
    source: str
    flagged: bool
    conversation_id: str | None
    created_at: datetime


class GraphOut(BaseModel):
    available: bool
    entities: list[EntityOut]
    relations: list[RelationOut]
    duplicates: list[tuple[str, str]]


class EntityIn(BaseModel):
    name: str = Field(min_length=1, max_length=graph.MAX_NAME)
    kind: Kind = "other"
    description: str = Field(default="", max_length=graph.MAX_DESCRIPTION)


class EntityPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=graph.MAX_NAME)
    kind: Kind | None = None
    description: str | None = Field(default=None, max_length=graph.MAX_DESCRIPTION)


class RelationIn(BaseModel):
    subject_id: ObjId
    predicate: Predicate
    object_id: ObjId | None = None
    value: str = Field(default="", max_length=graph.MAX_VALUE)
    when: str | None = Field(default=None, max_length=40)


class RelationPatch(BaseModel):
    predicate: Predicate | None = None
    value: str | None = Field(default=None, max_length=graph.MAX_VALUE)
    when: str | None = Field(default=None, max_length=40)
    clear_when: bool = False


class MergeIn(BaseModel):
    keep: ObjId
    drop: ObjId


def _e(e: GraphEntity) -> EntityOut:
    return EntityOut.model_validate(e, from_attributes=True)


def _r(r: GraphRelation) -> RelationOut:
    return RelationOut.model_validate(r, from_attributes=True)


def _bad(exc: Exception) -> HTTPException:
    if isinstance(exc, GraphNotFound):
        return HTTPException(404, str(exc))
    return HTTPException(409 if isinstance(exc, MemoryLimit) else 400, str(exc))


def _model(request: Request) -> str | None:
    embedder = getattr(request.app.state.knowledge, "embedder", None)
    return getattr(embedder, "model", None)


@router.get("", response_model=GraphOut)
async def overview(
    request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> GraphOut:
    await graph.embed_missing(db, user.id, getattr(request.app.state.knowledge, "embedder", None))
    return GraphOut(
        available=request.app.state.settings.enable_memory,
        entities=[_e(e) for e in graph.entities(db, user.id)],
        relations=[_r(r) for r in graph.relations(db, user.id)],
        duplicates=graph.duplicates(db, user.id, _model(request)),
    )


@router.post("/entities", response_model=EntityOut, status_code=201)
def add_entity(
    body: EntityIn, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> EntityOut:
    try:
        e = graph.add_entity(db, user.id, body.name, body.kind, body.description)
    except MemoryRejected as exc:
        raise _bad(exc) from None
    db.commit()
    return _e(e)


@router.patch("/entities/{eid}", response_model=EntityOut)
def edit_entity(
    eid: ObjId, body: EntityPatch, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> EntityOut:
    try:
        e = graph.get_entity(db, user.id, eid)
        graph.edit_entity(
            db, user.id, e, name=body.name, kind=body.kind, description=body.description
        )
    except (MemoryRejected, GraphNotFound) as exc:
        raise _bad(exc) from None
    db.commit()
    return _e(e)


@router.post("/entities/{eid}/approve", response_model=EntityOut)
def approve_entity(
    eid: ObjId, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> EntityOut:
    try:
        e = graph.approve_entity(db, user.id, graph.get_entity(db, user.id, eid))
    except GraphNotFound as exc:
        raise _bad(exc) from None
    db.commit()
    return _e(e)


@router.delete("/entities/{eid}", status_code=204)
def delete_entity(
    eid: ObjId, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> None:
    try:
        graph.delete_entity(db, user.id, graph.get_entity(db, user.id, eid))
    except GraphNotFound as exc:
        raise _bad(exc) from None
    db.commit()


@router.post("/merge", response_model=EntityOut)
def merge(
    body: MergeIn, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> EntityOut:
    try:
        keep = graph.get_entity(db, user.id, body.keep)
        drop = graph.get_entity(db, user.id, body.drop)
        graph.merge(db, user.id, keep, drop)
    except (MemoryRejected, GraphNotFound) as exc:
        raise _bad(exc) from None
    db.commit()
    return _e(keep)


@router.post("/relations", response_model=RelationOut, status_code=201)
def add_relation(
    body: RelationIn, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> RelationOut:
    try:
        r = graph.add_relation(
            db, user.id, body.subject_id, body.predicate, body.object_id, body.value, body.when
        )
    except (MemoryRejected, GraphNotFound) as exc:
        raise _bad(exc) from None
    db.commit()
    return _r(r)


@router.patch("/relations/{rid}", response_model=RelationOut)
def edit_relation(
    rid: ObjId,
    body: RelationPatch,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> RelationOut:
    try:
        r = graph.get_relation(db, user.id, rid)
        graph.edit_relation(
            db,
            user.id,
            r,
            predicate=body.predicate,
            value=body.value,
            when=body.when,
            clear_when=body.clear_when,
        )
    except (MemoryRejected, GraphNotFound) as exc:
        raise _bad(exc) from None
    db.commit()
    return _r(r)


@router.post("/relations/{rid}/approve", response_model=RelationOut)
def approve_relation(
    rid: ObjId, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> RelationOut:
    try:
        r = graph.approve(db, user.id, graph.get_relation(db, user.id, rid))
    except GraphNotFound as exc:
        raise _bad(exc) from None
    db.commit()
    return _r(r)


@router.post("/relations/{rid}/reject", status_code=204)
def reject_relation(
    rid: ObjId, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> None:
    """Discards a suggestion, and any suggested entry no other fact uses."""
    try:
        r = graph.get_relation(db, user.id, rid)
    except GraphNotFound as exc:
        raise _bad(exc) from None
    if r.status != "pending":
        raise HTTPException(409, "Only suggestions can be rejected; delete saved facts")
    ends = [i for i in (r.subject_id, r.object_id) if i]
    graph.delete_relation(db, user.id, r)
    db.flush()
    used = {i for x in graph.relations(db, user.id) for i in (x.subject_id, x.object_id)}
    for eid in ends:
        e = graph.get_entity(db, user.id, eid)
        if e.status == "pending" and eid not in used:
            graph.delete_entity(db, user.id, e)
    db.commit()


@router.delete("/relations/{rid}", status_code=204)
def delete_relation(
    rid: ObjId, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> None:
    try:
        graph.delete_relation(db, user.id, graph.get_relation(db, user.id, rid))
    except GraphNotFound as exc:
        raise _bad(exc) from None
    db.commit()
