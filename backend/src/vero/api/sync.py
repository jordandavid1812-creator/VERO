"""Synced notes and files (Obsidian, Notion, Google Drive): add, list, sync now, pause, remove.

Only the signed-in user manages their own sources; the Notion token is stored encrypted and
never sent back.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy.orm import Session

from vero.api.deps import current_user, get_db
from vero.api.schemas import ObjId
from vero.models import SyncSource, User
from vero.services import sync as svc

router = APIRouter(prefix="/api/sync", tags=["sync"])

Utc = Annotated[datetime, AfterValidator(lambda d: d if d.tzinfo else d.replace(tzinfo=UTC))]


class SourceIn(BaseModel):
    kind: Literal["obsidian", "notion", "drive"]
    name: str | None = Field(default=None, max_length=80)
    vault: str | None = Field(default=None, max_length=80)
    folder: str | None = Field(default=None, max_length=500)
    token: str | None = Field(default=None, max_length=200)
    interval_minutes: int = 60


class SourcePatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    interval_minutes: int | None = None
    enabled: bool | None = None


class SourceOut(BaseModel):
    id: str
    kind: str
    name: str
    vault: str | None
    folder: str
    knowledge_base_id: str | None
    interval_minutes: int
    enabled: bool
    next_sync_at: Utc | None
    last_synced_at: Utc | None
    last_status: str | None
    last_error: str | None
    last_result: dict[str, int] | None
    items: int = 0


def _out(db: Session, s: SyncSource) -> SourceOut:
    out = SourceOut.model_validate(s, from_attributes=True)
    out.items = svc.item_count(db, s.id)
    return out


def _owned(db: Session, user: User, sid: str) -> SyncSource:
    s = svc.get_source(db, user.id, sid)
    if s is None:
        raise HTTPException(404, "Source not found")
    return s


@router.get("")
def sources(
    request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> dict[str, Any]:
    return {
        "available": svc.available(db, request.app.state.settings, user),
        "sources": [_out(db, s) for s in svc.list_sources(db, user.id)],
    }


@router.post("", response_model=SourceOut, status_code=201)
def create(
    body: SourceIn,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> SourceOut:
    try:
        s = svc.create_source(
            db, request.app.state.settings, request.app.state.secret_box, user, body.model_dump()
        )
    except svc.SourceError as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from None
    db.commit()
    return _out(db, s)


@router.patch("/{sid}", response_model=SourceOut)
def edit(
    sid: ObjId, body: SourcePatch, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> SourceOut:
    s = _owned(db, user, sid)
    if body.interval_minutes is not None:
        if body.interval_minutes not in svc.INTERVALS:
            raise HTTPException(400, "Sync every hour, every 6 hours or once a day.")
        s.interval_minutes = body.interval_minutes
    if body.name is not None:
        s.name = body.name.strip()
    if body.enabled is not None:
        s.enabled = body.enabled
        s.next_sync_at = (s.next_sync_at or datetime.now(UTC)) if body.enabled else None
    db.commit()
    return _out(db, s)


@router.delete("/{sid}", status_code=204)
def delete(
    sid: ObjId, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> None:
    svc.delete_source(db, request.app.state.knowledge, _owned(db, user, sid))
    db.commit()


@router.post("/{sid}/run", response_model=SourceOut)
async def run_now(
    sid: ObjId, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> SourceOut:
    s = _owned(db, user, sid)
    last = s.last_synced_at
    if last is not None:
        last = last if last.tzinfo else last.replace(tzinfo=UTC)
        if datetime.now(UTC) - last < svc.RUN_NOW_GAP:
            raise HTTPException(429, "Synced a moment ago. Try again in a minute.")
    if not await request.app.state.sync.run(sid):
        raise HTTPException(409, "This source is syncing already.")
    db.expire_all()
    return _out(db, _owned(db, user, sid))
