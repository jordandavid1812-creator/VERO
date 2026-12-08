"""Connected accounts: connect Google (Gmail, Calendar), see what's connected, disconnect.

Each person connects their own account; the tokens stay on the server, encrypted. Starting
a sign-in needs the session and CSRF token; the callback is accepted only for a sign-in this
same signed-in user started (one-time state, 10 minutes).
"""

from __future__ import annotations

from typing import Any, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from vero.api.deps import current_user, get_db
from vero.integrations import google
from vero.models import User
from vero.services.audit import audit

router = APIRouter(prefix="/api/integrations", tags=["integrations"])


def _transport(request: Request) -> Any:
    return getattr(request.app.state, "google_transport", None)


@router.get("")
def integrations(
    request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> dict[str, Any]:
    account = google.get_account(db, user.id)
    return {
        "google": {
            "available": google.configured(request.app.state.settings),
            "connected": account is not None,
            "email": account.email if account else None,
            "services": google.services_of(list(account.scopes or [])) if account else [],
            "scopes": list(account.scopes or []) if account else [],
        }
    }


class StartIn(BaseModel):
    services: list[Literal["email", "calendar", "drive"]] = Field(min_length=1, max_length=3)


@router.post("/google/start")
def start(
    body: StartIn,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    try:
        url = google.start(
            db, request.app.state.settings, request.app.state.secret_box, user.id,
            sorted(set(body.services)),
        )  # fmt: skip
    except google.GoogleError as exc:
        raise HTTPException(400, str(exc)) from None
    db.commit()
    return {"url": url}


@router.get("/google/callback", include_in_schema=False)
async def callback(
    request: Request,
    state: str = Query(default="", max_length=500),
    code: str | None = Query(default=None, max_length=4000),
    error: str | None = Query(default=None, max_length=200),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    """Google sends the browser back here after the user agrees (or declines)."""
    if error or not code:
        # Declined: forget the sign-in in progress.
        row = db.get(google.OAuthState, google._hash(state))
        if row is not None and row.user_id == user.id:
            db.delete(row)
            db.commit()
        return RedirectResponse("/?integration=google&result=declined", status_code=303)
    try:
        account = await google.finish(
            db, request.app.state.settings, request.app.state.secret_box, user.id, state, code,
            transport=_transport(request),
        )  # fmt: skip
    except google.GoogleError as exc:
        db.commit()  # the used state stays deleted
        return RedirectResponse(
            "/?integration=google&result=error&message=" + quote(str(exc)[:200]), status_code=303
        )
    audit(db, user.id, "integration.connected", provider="google", scopes=account.scopes)
    db.commit()
    return RedirectResponse("/?integration=google&result=connected", status_code=303)


@router.delete("/google")
async def disconnect(
    request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> dict[str, bool]:
    revoked = await google.disconnect(
        db, request.app.state.secret_box, user.id, transport=_transport(request)
    )
    audit(db, user.id, "integration.disconnected", provider="google", revoked=revoked)
    db.commit()
    return {"revoked": revoked}
