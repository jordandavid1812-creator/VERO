"""Knowledge graph memory: people, projects, places, organisations and goals, and dated
facts about them ("Ada works_on Apollo", "I decided to move to Lisbon", "Apollo's
deadline is 1 March").

It follows the memory rules (services/memory.py):

* the model only **suggests** (status "pending"); nothing is used until the user approves
  it, unless the user turned on "save graph suggestions without asking";
* every name, description and value passes the memory checks (no secrets, no
  instruction-like text, no invisible characters), and after outside content was read only
  suggestions in the user's own words get through;
* everything is scoped by user_id: every read and write filters on it.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from typing import Any

import numpy as np
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from vero.config import Settings
from vero.knowledge.embeddings import Embedder, from_blob, normalize, to_blob
from vero.models import GraphEntity, GraphRelation, Message, utcnow
from vero.services.audit import audit
from vero.services.memory import (
    GROUNDING_MIN,
    MemoryLimit,
    MemoryRejected,
    check_proposal,
    check_text,
    grounding,
)

KINDS = ("person", "project", "place", "organisation", "goal", "other")
PREDICATES = ("works_on", "decided", "prefers", "deadline", "related_to")
MAX_NAME = 120
MAX_DESCRIPTION = 500
MAX_VALUE = 300
MAX_ENTITIES = 2000
MAX_RELATIONS = 5000
MAX_PENDING = 100
SIMILAR = 0.92  # cosine above which two entities are offered as duplicates


class GraphNotFound(LookupError):
    pass


def key(name: str) -> str:
    """How names are compared: case, accents, punctuation and "the" don't matter."""
    text = unicodedata.normalize("NFKD", name).casefold()
    text = "".join(c for c in text if not unicodedata.combining(c))
    words = re.findall(r"[a-z0-9]+", text)
    return " ".join(w for w in words if w not in ("the", "a", "an"))


def _check_name(name: str, *, proposal: bool) -> str:
    clean = (check_proposal if proposal else check_text)(name)
    if "\n" in clean or len(clean) > MAX_NAME:
        raise MemoryRejected(f"A name is one line, under {MAX_NAME} characters.")
    return clean


def _check_optional(text: str | None, limit: int, *, proposal: bool) -> str:
    if not text or not text.strip():
        return ""
    clean = (check_proposal if proposal else check_text)(text)
    if len(clean) > limit:
        raise MemoryRejected(f"Keep it under {limit} characters.")
    return clean


def _kind(kind: str) -> str:
    if kind not in KINDS:
        raise MemoryRejected(f"Kind must be one of: {', '.join(KINDS)}.")
    return kind


def _predicate(predicate: str) -> str:
    if predicate not in PREDICATES:
        raise MemoryRejected(f"Relation must be one of: {', '.join(PREDICATES)}.")
    return predicate


def parse_when(value: str | date | datetime | None) -> datetime | None:
    """A date or date-time (ISO 8601). Dates mean the start of that day, UTC."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, date):
        return datetime.combine(value, time(), tzinfo=UTC)
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        try:
            return datetime.combine(date.fromisoformat(value.strip()), time(), tzinfo=UTC)
        except ValueError:
            raise MemoryRejected("Dates look like 2027-03-01 (year-month-day).") from None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


# -- reads (always scoped by user) -----------------------------------------------------------
def get_entity(db: Session, user_id: str, eid: str) -> GraphEntity:
    e = db.get(GraphEntity, eid)
    if e is None or e.user_id != user_id:
        raise GraphNotFound("No such entry")
    return e


def get_relation(db: Session, user_id: str, rid: str) -> GraphRelation:
    r = db.get(GraphRelation, rid)
    if r is None or r.user_id != user_id:
        raise GraphNotFound("No such fact")
    return r


def entities(db: Session, user_id: str, status: str | None = None) -> list[GraphEntity]:
    q = select(GraphEntity).where(GraphEntity.user_id == user_id)
    if status:
        q = q.where(GraphEntity.status == status)
    return list(db.scalars(q.order_by(GraphEntity.name)))


def relations(db: Session, user_id: str, status: str | None = None) -> list[GraphRelation]:
    q = select(GraphRelation).where(GraphRelation.user_id == user_id)
    if status:
        q = q.where(GraphRelation.status == status)
    return list(db.scalars(q.order_by(GraphRelation.created_at.desc())))


def _count(db: Session, model: Any, user_id: str, status: str | None = None) -> int:
    q = select(model.id).where(model.user_id == user_id)
    if status:
        q = q.where(model.status == status)
    return len(list(db.scalars(q)))


def find_entity(
    db: Session, user_id: str, name: str, kind: str | None = None
) -> GraphEntity | None:
    """The user's entity with this name (compared by key), preferring an approved one."""
    k = key(name)
    found = [
        e for e in entities(db, user_id) if key(e.name) == k and (kind is None or e.kind == kind)
    ]
    found.sort(key=lambda e: e.status != "active")
    return found[0] if found else None


# -- suggestions from the model ----------------------------------------------------------------
@dataclass
class Proposal:
    relation: GraphRelation
    created: bool


def propose(
    db: Session,
    settings: Settings,
    user_id: str,
    *,
    subject: str,
    subject_kind: str,
    predicate: str,
    object_name: str | None = None,
    object_kind: str | None = None,
    value: str | None = None,
    when: str | None = None,
    description: str | None = None,
    conversation_id: str | None,
    flagged: bool,
    auto_save: bool = False,
) -> Proposal:
    """The model suggests a fact. Stored as pending (or active with auto-save on)."""
    try:
        s_name = _check_name(subject, proposal=True)
        s_kind = _kind(subject_kind)
        pred = _predicate(predicate)
        o_name = _check_name(object_name, proposal=True) if object_name else None
        o_kind = _kind(object_kind or "other") if o_name else None
        val = _check_optional(value, MAX_VALUE, proposal=True)
        desc = _check_optional(description, MAX_DESCRIPTION, proposal=True)
        happened = parse_when(when)
        if not o_name and not val:
            raise MemoryRejected("Say what it relates to: another entry or a short value.")
        if flagged and conversation_id:
            # After outside content: only facts the user stated, in their words.
            said = list(
                db.scalars(
                    select(Message.content).where(
                        Message.conversation_id == conversation_id,
                        Message.user_id == user_id,
                        Message.role == "user",
                    )
                )
            )
            text = " ".join(x for x in (s_name, o_name, val) if x)
            if grounding(text, said) < GROUNDING_MIN:
                raise MemoryRejected(
                    "Not saved: after reading a web page or document, you can only suggest "
                    "things the user said in this chat, in their words."
                )
    except MemoryRejected as exc:
        audit(
            db,
            user_id,
            "graph.proposal_blocked",
            conversation=conversation_id,
            reason=str(exc)[:80],
        )
        db.commit()
        raise
    status = "active" if auto_save and not flagged else "pending"
    if status == "pending" and (_count(db, GraphRelation, user_id, "pending") >= MAX_PENDING):
        raise MemoryLimit(
            "Many graph suggestions are waiting for the user's review; don't suggest more yet."
        )
    if _count(db, GraphRelation, user_id) >= MAX_RELATIONS:
        raise MemoryLimit("The user's knowledge graph is full.")

    def entity(name: str, kind: str, desc: str = "") -> GraphEntity:
        found = find_entity(db, user_id, name, kind) or find_entity(db, user_id, name)
        if found is not None:
            return found
        if _count(db, GraphEntity, user_id) >= MAX_ENTITIES:
            raise MemoryLimit("The user's knowledge graph is full.")
        e = GraphEntity(
            user_id=user_id,
            name=name,
            kind=kind,
            description=desc,
            status=status,
            source="assistant",
            flagged=flagged,
            conversation_id=conversation_id,
        )
        db.add(e)
        db.flush()
        return e

    subj = entity(s_name, s_kind, desc)
    obj = entity(o_name, o_kind or "other") if o_name else None
    for r in relations(db, user_id):
        if (
            r.subject_id == subj.id
            and r.predicate == pred
            and r.object_id == (obj.id if obj else None)
            and key(r.value) == key(val)
        ):
            return Proposal(r, False)
    rel = GraphRelation(
        user_id=user_id,
        subject_id=subj.id,
        predicate=pred,
        object_id=obj.id if obj else None,
        value=val,
        happened_at=happened,
        status=status,
        source="assistant",
        flagged=flagged,
        conversation_id=conversation_id,
    )
    db.add(rel)
    db.flush()
    audit(db, user_id, "graph.proposed", relation=rel.id, status=status, flagged=flagged)
    db.commit()
    return Proposal(rel, True)


def approve(db: Session, user_id: str, rel: GraphRelation) -> GraphRelation:
    """The user saves a suggested fact (and the suggested entries it names). Caller commits."""
    rel.status = "active"
    rel.updated_at = utcnow()
    for eid in (rel.subject_id, rel.object_id):
        if eid:
            e = get_entity(db, user_id, eid)
            if e.status != "active":
                e.status = "active"
                e.updated_at = utcnow()
    audit(db, user_id, "graph.approved", relation=rel.id, flagged=rel.flagged)
    return rel


def approve_entity(db: Session, user_id: str, e: GraphEntity) -> GraphEntity:
    e.status = "active"
    e.updated_at = utcnow()
    audit(db, user_id, "graph.entity_approved", entity=e.id)
    return e


# -- the user's own edits ---------------------------------------------------------------------
def add_entity(
    db: Session, user_id: str, name: str, kind: str, description: str = ""
) -> GraphEntity:
    clean = _check_name(name, proposal=False)
    if find_entity(db, user_id, clean, kind) is not None:
        raise MemoryRejected("That entry already exists.")
    if _count(db, GraphEntity, user_id) >= MAX_ENTITIES:
        raise MemoryLimit("Your knowledge graph is full.")
    e = GraphEntity(
        user_id=user_id,
        name=clean,
        kind=_kind(kind),
        description=_check_optional(description, MAX_DESCRIPTION, proposal=False),
        status="active",
        source="user",
    )
    db.add(e)
    db.flush()
    audit(db, user_id, "graph.entity_added", entity=e.id)
    return e


def edit_entity(
    db: Session,
    user_id: str,
    e: GraphEntity,
    *,
    name: str | None = None,
    kind: str | None = None,
    description: str | None = None,
) -> GraphEntity:
    if name is not None:
        e.name = _check_name(name, proposal=False)
    if kind is not None:
        e.kind = _kind(kind)
    if description is not None:
        e.description = _check_optional(description, MAX_DESCRIPTION, proposal=False)
    e.embedding = None  # recomputed from the new text
    e.updated_at = utcnow()
    audit(db, user_id, "graph.entity_edited", entity=e.id)
    return e


def add_relation(
    db: Session,
    user_id: str,
    subject_id: str,
    predicate: str,
    object_id: str | None = None,
    value: str = "",
    when: str | None = None,
) -> GraphRelation:
    get_entity(db, user_id, subject_id)
    if object_id:
        get_entity(db, user_id, object_id)
    val = _check_optional(value, MAX_VALUE, proposal=False)
    if not object_id and not val:
        raise MemoryRejected("Say what it relates to: another entry or a short value.")
    if _count(db, GraphRelation, user_id) >= MAX_RELATIONS:
        raise MemoryLimit("Your knowledge graph is full.")
    r = GraphRelation(
        user_id=user_id,
        subject_id=subject_id,
        predicate=_predicate(predicate),
        object_id=object_id,
        value=val,
        happened_at=parse_when(when),
        status="active",
        source="user",
    )
    db.add(r)
    db.flush()
    audit(db, user_id, "graph.relation_added", relation=r.id)
    return r


def edit_relation(
    db: Session,
    user_id: str,
    r: GraphRelation,
    *,
    predicate: str | None = None,
    value: str | None = None,
    when: str | None = None,
    clear_when: bool = False,
) -> GraphRelation:
    if predicate is not None:
        r.predicate = _predicate(predicate)
    if value is not None:
        r.value = _check_optional(value, MAX_VALUE, proposal=False)
        if not r.object_id and not r.value:
            raise MemoryRejected("A fact without another entry needs a value.")
    if clear_when:
        r.happened_at = None
    elif when is not None:
        r.happened_at = parse_when(when)
    r.updated_at = utcnow()
    audit(db, user_id, "graph.relation_edited", relation=r.id)
    return r


def delete_entity(db: Session, user_id: str, e: GraphEntity) -> None:
    """Deletes the entry and every fact that names it."""
    for r in relations(db, user_id):
        if e.id in (r.subject_id, r.object_id):
            db.delete(r)
    db.flush()  # the facts first, then the entry they named
    db.delete(e)
    audit(db, user_id, "graph.entity_deleted", entity=e.id)


def delete_relation(db: Session, user_id: str, r: GraphRelation) -> None:
    db.delete(r)
    audit(db, user_id, "graph.relation_deleted", relation=r.id)


def merge(db: Session, user_id: str, keep: GraphEntity, drop: GraphEntity) -> GraphEntity:
    """Folds `drop` into `keep`: its facts move over (exact repeats are removed), an empty
    description is filled from it, and `drop` is deleted. Caller commits."""
    if keep.id == drop.id:
        raise MemoryRejected("Pick two different entries to merge.")
    seen = {
        (r.subject_id, r.predicate, r.object_id, key(r.value))
        for r in relations(db, user_id)
        if drop.id not in (r.subject_id, r.object_id)
    }
    for r in relations(db, user_id):
        if drop.id not in (r.subject_id, r.object_id):
            continue
        if r.subject_id == drop.id:
            r.subject_id = keep.id
        if r.object_id == drop.id:
            r.object_id = keep.id
        sig = (r.subject_id, r.predicate, r.object_id, key(r.value))
        if sig in seen or r.subject_id == r.object_id:
            db.delete(r)
        else:
            seen.add(sig)
    if not keep.description and drop.description:
        keep.description = drop.description
        keep.embedding = None
    if drop.status == "active":
        keep.status = "active"
    keep.updated_at = utcnow()
    db.flush()
    db.delete(drop)
    audit(db, user_id, "graph.merged", keep=keep.id, dropped=drop.id)
    return keep


def duplicates(db: Session, user_id: str, model: str | None = None) -> list[tuple[str, str]]:
    """Pairs of entries that look like the same thing: the same name (by key), one name
    inside the other with the same kind ("Ada" / "Ada Lovelace"), or, with embeddings,
    very similar descriptions."""
    items = entities(db, user_id)
    out: list[tuple[str, str]] = []
    for i, a in enumerate(items):
        ka, va = key(a.name), _vector(a, model)
        for b in items[i + 1 :]:
            kb = key(b.name)
            same = ka == kb or (
                a.kind == b.kind
                and min(len(ka), len(kb)) >= 3
                and (f" {ka} " in f" {kb} " or f" {kb} " in f" {ka} ")
            )
            if not same and va is not None and a.kind == b.kind:
                vb = _vector(b, model)
                same = vb is not None and float(np.dot(va, vb)) >= SIMILAR
            if same:
                out.append((a.id, b.id))
    return out[:50]


# -- embeddings -----------------------------------------------------------------------------
def entity_text(e: GraphEntity) -> str:
    return f"{e.name} ({e.kind}): {e.description}".strip()


def _vector(e: GraphEntity, model: str | None) -> np.ndarray | None:
    if e.embedding is None or model is None or e.embedding_model != model:
        return None
    return from_blob(e.embedding)


async def embed_missing(db: Session, user_id: str, embedder: Embedder | None) -> int:
    """Embeds approved entries that have no current vector. Best effort: failures leave
    them for next time (search falls back to words)."""
    if embedder is None:
        return 0
    todo = [
        e
        for e in entities(db, user_id, "active")
        if e.embedding is None or e.embedding_model != embedder.model
    ][:64]
    if not todo:
        return 0
    try:
        vectors = await embedder.embed([entity_text(e) for e in todo])
    except Exception:
        return 0
    for e, v in zip(todo, vectors, strict=False):
        e.embedding = to_blob(normalize(np.asarray(v, dtype=np.float32)))
        e.embedding_model = embedder.model
    db.commit()
    return len(todo)


# -- questions ------------------------------------------------------------------------------
def _when(r: GraphRelation) -> datetime:
    at = r.happened_at or r.created_at
    return at if at.tzinfo else at.replace(tzinfo=UTC)


def query(
    db: Session,
    user_id: str,
    *,
    about: str | None = None,
    predicate: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    query_vector: np.ndarray | None = None,
    model: str | None = None,
    limit: int = 30,
) -> list[GraphRelation]:
    """Approved facts, newest first. `about`: an entry's name (or words in it, or close in
    meaning when vectors exist); `since`/`until`: when it happened or, if undated, when it
    was noted."""
    rels = relations(db, user_id, "active")
    if predicate:
        rels = [r for r in rels if r.predicate == predicate]
    if about:
        ents = entities(db, user_id, "active")
        k = key(about)
        words = [w for w in k.split() if len(w) > 2]
        ids = {e.id for e in ents if key(e.name) == k}
        if not ids:
            ids = {e.id for e in ents if any(w in key(e.name).split() for w in words)}
        if query_vector is not None:
            for e in ents:
                v = _vector(e, model)
                if v is not None and float(np.dot(v, query_vector)) >= 0.8:
                    ids.add(e.id)
        rels = [
            r
            for r in rels
            if r.subject_id in ids
            or r.object_id in ids
            or (words and any(w in key(r.value).split() for w in words))
        ]
    if since:
        rels = [r for r in rels if _when(r) >= since]
    if until:
        rels = [r for r in rels if _when(r) <= until]
    rels.sort(key=_when, reverse=True)
    return rels[:limit]


def describe(db: Session, user_id: str, rels: list[GraphRelation]) -> list[str]:
    """One readable line per fact, for the model and for tests."""
    ids = {i for r in rels for i in (r.subject_id, r.object_id) if i}
    names = {
        e.id: e.name
        for e in db.scalars(
            select(GraphEntity).where(GraphEntity.user_id == user_id, or_(GraphEntity.id.in_(ids)))
        )
    }
    lines = []
    for r in rels:
        target = names.get(r.object_id or "", "") if r.object_id else ""
        what = " ".join(x for x in (target, f'"{r.value}"' if r.value else "") if x)
        dated = (
            f" (on {_when(r).date().isoformat()})"
            if r.happened_at
            else (f" (noted {_when(r).date().isoformat()})")
        )
        lines.append(f"- {names.get(r.subject_id, '?')} {r.predicate} {what}{dated}")
    return lines
