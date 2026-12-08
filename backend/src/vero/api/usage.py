"""Usage API: the cost dashboard. Everyone sees their own numbers; the owner and admins
can also see the whole server (spend per person, never per chat of someone else)."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from vero.api.deps import current_user, get_db
from vero.models import User
from vero.services import usage as usage_svc

router = APIRouter(prefix="/api/usage", tags=["usage"])


@router.get("")
def dashboard(
    request: Request,
    days: int = Query(default=30, ge=1, le=366),
    scope: Literal["me", "all"] = "me",
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    is_admin = user.role in ("owner", "admin")
    if scope == "all" and not is_admin:
        raise HTTPException(status_code=403, detail="Only the owner and admins see everyone.")
    labels = {m.id: m.label for m in request.app.state.registry.models()}
    out = usage_svc.dashboard(
        db,
        request.app.state.meter,
        user_id=None if scope == "all" else user.id,
        days=days,
        model_labels=labels,
    )
    out["can_see_all"] = is_admin
    return out
