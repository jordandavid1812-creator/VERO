"""Watchers and what they noticed. Only the signed-in user (session + CSRF) manages their own."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy.orm import Session

from vero.api.deps import current_user, get_db
from vero.api.schemas import ObjId
from vero.models import User, Watcher, WatchEvent
from vero.services import watchers as svc
from vero.services.audit import audit

router = APIRouter(prefix="/api", tags=["watchers"])

Utc = Annotated[datetime, AfterValidator(lambda d: d if d.tzinfo else d.replace(tzinfo=UTC))]
Kind = Literal["change", "price", "keyword"]


class WatcherIn(BaseModel):
    url: str = Field(min_length=8, max_length=2048)
    kind: Kind = "change"
    name: str | None = Field(default=None, max_length=120)
    threshold: float | None = None
    keyword: str | None = Field(default=None, max_length=200)
    near: str | None = Field(default=None, max_length=200)
    interval_minutes: int = 60


class WatcherPatch(BaseModel):
    url: str | None = Field(default=None, min_length=8, max_length=2048)
    kind: Kind | None = None
    name: str | None = Field(default=None, max_length=120)
    threshold: float | None = None
    keyword: str | None = Field(default=None, max_length=200)
    near: str | None = Field(default=None, max_length=200)
    interval_minutes: int | None = None
    enabled: bool | None = None


class WatcherOut(BaseModel):
    id: str
    name: str
    url: str
    kind: str
    threshold: float | None
    keyword: str | None
    near: str | None
    interval_minutes: int
    enabled: bool
    next_check_at: Utc | None
    last_checked_at: Utc | None
    last_value: str | None
    last_status: str | None
    last_error: str | None
    failures: int
    unseen: int = 0
    notify_channels: list[str] | None = None


class EventOut(BaseModel):
    id: str
    watcher_id: str
    watcher_name: str | None = None
    kind: str
    summary: str
    value: str | None
    seen: bool
    created_at: Utc


def _out(w: Watcher, unseen: dict[str, int]) -> WatcherOut:
    out = WatcherOut.model_validate(w, from_attributes=True)
    out.unseen = unseen.get(w.id, 0)
    return out


def _event(e: WatchEvent, names: dict[str, str]) -> EventOut:
    out = EventOut.model_validate(e, from_attributes=True)
    out.watcher_name = names.get(e.watcher_id)
    return out


def _owned(db: Session, user: User, wid: str) -> Watcher:
    w = svc.get_watcher(db, user.id, wid)
    if w is None:
        raise HTTPException(404, "Watcher not found")
    return w


@router.get("/watchers", response_model=list[WatcherOut])
def watchers(user: User = Depends(current_user), db: Session = Depends(get_db)) -> list[WatcherOut]:
    unseen = svc.unseen_counts(db, user.id)
    return [_out(w, unseen) for w in svc.list_watchers(db, user.id)]


@router.post("/watchers", response_model=WatcherOut, status_code=201)
async def create(
    body: WatcherIn,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> WatcherOut:
    try:
        w = svc.create_watcher(db, request.app.state.settings, user, body.model_dump())
    except svc.WatchError as exc:
        raise HTTPException(400, str(exc)) from None
    db.commit()
    return _out(w, {})


@router.patch("/watchers/{wid}", response_model=WatcherOut)
def edit(
    wid: ObjId,
    body: WatcherPatch,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> WatcherOut:
    w = _owned(db, user, wid)
    try:
        svc.update_watcher(db, request.app.state.settings, w, body.model_dump(exclude_unset=True))
    except svc.WatchError as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from None
    db.commit()
    return _out(w, svc.unseen_counts(db, user.id))


@router.delete("/watchers/{wid}", status_code=204)
def delete(wid: ObjId, user: User = Depends(current_user), db: Session = Depends(get_db)) -> None:
    db.delete(_owned(db, user, wid))
    audit(db, user.id, "watcher.deleted", watcher=wid)
    db.commit()


@router.post("/watchers/{wid}/check", response_model=WatcherOut)
async def check_now(
    wid: ObjId, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> WatcherOut:
    w = _owned(db, user, wid)
    if w.last_checked_at is not None:
        last = w.last_checked_at.replace(tzinfo=w.last_checked_at.tzinfo or UTC)
        if datetime.now(UTC) - last < svc.CHECK_NOW_GAP:
            raise HTTPException(429, "Checked a moment ago. Try again in a couple of minutes.")
    if not await request.app.state.watchers.check(wid):
        raise HTTPException(409, "This watcher is being checked already.")
    db.expire_all()
    return _out(_owned(db, user, wid), svc.unseen_counts(db, user.id))


@router.get("/watch-events", response_model=list[EventOut])
def events(
    watcher: str | None = None,
    unseen: bool = False,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> list[EventOut]:
    if watcher is not None:
        _owned(db, user, watcher)
    names = {w.id: w.name for w in svc.list_watchers(db, user.id)}
    return [_event(e, names) for e in svc.list_events(db, user.id, watcher, unseen)]


class SeenIn(BaseModel):
    watcher: str | None = Field(default=None, max_length=32)


@router.post("/watch-events/seen", status_code=204)
def seen(body: SeenIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> None:
    if body.watcher is not None:
        _owned(db, user, body.watcher)
    svc.mark_seen(db, user.id, body.watcher)
    db.commit()
