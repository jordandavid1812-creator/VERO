"""Layered settings (M7): every setting with its value and where that value comes from.

Anyone signed in reads their own effective settings and changes their own layer. Only the
owner changes the workspace layer (defaults for everyone, locks and limits). The
server's settings.json is read-only here: the owner sees whether it can be used.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from vero.api.deps import current_user, get_db
from vero.api.schemas import (
    PrefOut,
    PrefsOut,
    PrefValueIn,
    ServerPrefsOut,
    ShortcutActionOut,
    WorkspacePrefIn,
    WorkspacePrefOut,
)
from vero.models import User
from vero.services.prefs import REGISTRY, SHORTCUT_ACTIONS, PrefError, Prefs, workspace_layer

router = APIRouter(prefix="/api/settings", tags=["settings"])


def _prefs(request: Request) -> Prefs:
    prefs: Prefs = request.app.state.prefs
    return prefs


def _error(exc: PrefError) -> HTTPException:
    return HTTPException(403 if "locked" in str(exc) else 400, str(exc))


def _models(request: Request) -> list[str]:
    return [m.id for m in request.app.state.registry.models()]


def overview(request: Request, db: Session, user: User) -> PrefsOut:
    prefs = _prefs(request)
    resolved = prefs.resolve(db, user)
    mine = user.preferences or {}
    items = []
    for key, pref in REGISTRY.items():
        r = resolved[key]
        choices: list[Any] = list(pref.choices)
        if pref.kind == "model":
            choices = _models(request)
        items.append(
            PrefOut(
                key=key,
                label=pref.label,
                group=pref.group,
                help=pref.help,
                kind=pref.kind,
                choices=choices,
                ordered=pref.ordered,
                personal=pref.personal,
                low=pref.low,
                high=pref.high,
                default=pref.default,
                value=r.value,
                source=r.source,
                locked_by=r.locked_by,
                max=r.max,
                max_by=r.max_by,
                mine=key in mine,
            )
        )
    owner_view = None
    if user.role == "owner":
        server = prefs.server()
        owner_view = ServerPrefsOut(
            path=str(prefs.path),
            error=server.error,
            defaults=server.defaults,
            locked=server.locked,
            max=server.maxima,
            workspace={
                k: WorkspacePrefOut(
                    value=e.value, has_value=e.has_value, locked=e.locked, max=e.max
                )
                for k, e in workspace_layer(db).items()
            },
        )
    return PrefsOut(
        items=items,
        shortcut_actions=[
            ShortcutActionOut(action=a, label=label, default=combo)
            for a, (combo, label) in SHORTCUT_ACTIONS.items()
        ],
        server=owner_view,
    )


@router.get("", response_model=PrefsOut)
def get_settings(
    request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> PrefsOut:
    return overview(request, db, user)


# Registered before "/{key}" so "workspace" is never read as a setting name.
@router.put("/workspace/{key}", response_model=PrefsOut)
def set_workspace(
    key: str,
    body: WorkspacePrefIn,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> PrefsOut:
    if user.role != "owner":
        raise HTTPException(403, "Only the owner can change settings for everyone")
    try:
        _prefs(request).set_workspace(
            db,
            user,
            key,
            value=body.value,
            has_value=body.has_value,
            locked=body.locked,
            max_value=body.max,
        )
    except PrefError as exc:
        raise _error(exc) from None
    db.commit()
    return overview(request, db, user)


@router.delete("/workspace/{key}", response_model=PrefsOut)
def reset_workspace(
    key: str, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> PrefsOut:
    if user.role != "owner":
        raise HTTPException(403, "Only the owner can change settings for everyone")
    if key not in REGISTRY:
        raise HTTPException(404, "Unknown setting")
    _prefs(request).reset_workspace(db, user, key)
    db.commit()
    return overview(request, db, user)


@router.put("/{key}", response_model=PrefsOut)
def set_mine(
    key: str,
    body: PrefValueIn,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> PrefsOut:
    try:
        _prefs(request).set_mine(db, user, key, body.value)
    except PrefError as exc:
        raise _error(exc) from None
    db.commit()
    return overview(request, db, user)


@router.delete("/{key}", response_model=PrefsOut)
def reset_mine(
    key: str, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> PrefsOut:
    try:
        _prefs(request).reset_mine(db, user, key)
    except PrefError as exc:
        raise _error(exc) from None
    db.commit()
    return overview(request, db, user)
