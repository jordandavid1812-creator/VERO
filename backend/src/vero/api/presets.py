from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from vero.api.deps import current_user, get_db
from vero.api.schemas import PresetIn, PresetOut, PresetPatch
from vero.models import Preset, User
from vero.services.audit import audit

router = APIRouter(prefix="/api/presets", tags=["presets"])


def _out(p: Preset) -> PresetOut:
    return PresetOut(
        id=p.id,
        name=p.name,
        system_prompt=p.system_prompt,
        model=p.model,
        tools=list(p.tools or []),
        knowledge=list(p.knowledge or []),
        mode=p.mode,
        updated_at=p.updated_at,
    )


def _owned(db: Session, user: User, preset_id: str) -> Preset:
    p = db.scalar(select(Preset).where(Preset.id == preset_id, Preset.user_id == user.id))
    if p is None:
        raise HTTPException(404, "Preset not found")
    return p


def _check_model(request: Request, model: str | None) -> None:
    if model is not None and not request.app.state.registry.is_known(model):
        raise HTTPException(400, "Unknown model")


@router.get("", response_model=list[PresetOut])
def list_presets(
    user: User = Depends(current_user), db: Session = Depends(get_db)
) -> list[PresetOut]:
    rows = db.scalars(select(Preset).where(Preset.user_id == user.id).order_by(Preset.name))
    return [_out(p) for p in rows]


@router.post("", response_model=PresetOut, status_code=201)
def create_preset(
    body: PresetIn,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> PresetOut:
    _check_model(request, body.model)
    p = Preset(user_id=user.id, **body.model_dump())
    db.add(p)
    db.flush()
    audit(db, user.id, "preset.create", preset_id=p.id, name=p.name)
    db.commit()
    return _out(p)


@router.patch("/{preset_id}", response_model=PresetOut)
def update_preset(
    preset_id: str,
    body: PresetPatch,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> PresetOut:
    p = _owned(db, user, preset_id)
    changes = body.model_dump(exclude_unset=True)
    _check_model(request, changes.get("model"))
    for k, v in changes.items():
        setattr(p, k, v)
    audit(db, user.id, "preset.update", preset_id=p.id, fields=sorted(changes))
    db.commit()
    return _out(p)


@router.delete("/{preset_id}", status_code=204)
def delete_preset(
    preset_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> None:
    p = _owned(db, user, preset_id)
    db.delete(p)
    audit(db, user.id, "preset.delete", preset_id=preset_id)
    db.commit()
