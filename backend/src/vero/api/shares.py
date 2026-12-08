"""Read-only share links (M7). See services/shares.py for what a link contains."""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from vero.api.deps import client_ip, get_db
from vero.api.deps import current_user as require_user
from vero.api.schemas import SharedChatOut, SharedMessageOut, ShareIn, ShareOut
from vero.models import ShareLink, User
from vero.security.ratelimit import RateLimiter
from vero.security.sessions import SESSION_COOKIE, user_for_token
from vero.services import shares
from vero.services.chat import ConversationNotFoundError, get_owned_conversation
from vero.services.prefs import Prefs

router = APIRouter(prefix="/api", tags=["shares"])

# Opening links: per address, so guessing secrets is slow (they are 256-bit anyway).
_open_limiter = RateLimiter(max_events=60, window_seconds=60)

NO_INDEX = {
    "X-Robots-Tag": "noindex, nofollow, noarchive, nosnippet",
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
}


def _prefs(request: Request) -> Prefs:
    prefs: Prefs = request.app.state.prefs
    return prefs


def _out(link: ShareLink, *, owner: str | None = None, url: str | None = None) -> ShareOut:
    return ShareOut(
        id=link.id,
        conversation_id=link.conversation_id,
        title=link.title,
        scope=link.scope,
        created_at=link.created_at,
        expires_at=link.expires_at,
        revoked=link.revoked_at is not None,
        views=link.views or 0,
        owner=owner,
        url=url,
    )


@router.post("/chats/{cid}/shares", response_model=ShareOut, status_code=201)
def create_share(
    cid: str,
    body: ShareIn,
    request: Request,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
) -> ShareOut:
    try:
        conv = get_owned_conversation(db, user.id, cid)
    except ConversationNotFoundError:
        raise HTTPException(404, "Chat not found") from None
    if conv.private:
        raise HTTPException(400, "Private chats can't be shared.")
    try:
        made = shares.create(db, _prefs(request), user, conv, body.days)
    except shares.ShareNotFound:
        raise HTTPException(404, "Chat not found") from None
    except shares.ShareError as exc:
        raise HTTPException(400, str(exc)) from None
    db.commit()
    origin = request.app.state.settings.public_origin.rstrip("/")
    return _out(made.link, url=f"{origin}/share/{made.token}")


@router.get("/shares", response_model=list[ShareOut])
def list_shares(
    request: Request,
    all: bool = False,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
) -> list[ShareOut]:
    """Your links; with all=true (owner only) everyone's, so they can be revoked."""
    q = select(ShareLink, User.username).join(User, User.id == ShareLink.user_id)
    if not (all and user.role == "owner"):
        q = q.where(ShareLink.user_id == user.id)
    rows = db.execute(q.order_by(ShareLink.created_at.desc())).all()
    return [_out(link, owner=name) for link, name in rows]


@router.delete("/shares/{sid}", status_code=204)
def revoke_share(
    sid: str, user: User = Depends(require_user), db: Session = Depends(get_db)
) -> None:
    link = db.get(ShareLink, sid)
    if link is None or (link.user_id != user.id and user.role != "owner"):
        raise HTTPException(404, "Link not found")
    shares.revoke(db, user, link)
    db.commit()


@router.get("/share/{token}", response_model=SharedChatOut)
def open_share(
    token: str, request: Request, response: Response, db: Session = Depends(get_db)
) -> SharedChatOut:
    for k, v in NO_INDEX.items():
        response.headers[k] = v
    key = f"share-open:{client_ip(request)}"
    if _open_limiter.retry_after(key) > 0:
        raise HTTPException(429, "Too many requests", headers=NO_INDEX)
    _open_limiter.hit(key)
    viewer = user_for_token(db, request.cookies.get(SESSION_COOKIE))
    try:
        link = shares.open_link(db, _prefs(request), token, viewer)
    except shares.ShareNeedsSignIn as exc:
        raise HTTPException(401, str(exc), headers=NO_INDEX) from None
    except shares.ShareError:
        raise HTTPException(404, "Link not found", headers=NO_INDEX) from None
    sharer = db.get(User, link.user_id)
    db.commit()
    return SharedChatOut(
        title=link.title,
        shared_by=sharer.username if sharer else "someone",
        created_at=link.created_at,
        expires_at=link.expires_at,
        messages=[
            SharedMessageOut(
                role=m["role"],
                content=m["content"],
                created_at=datetime.fromisoformat(m["created_at"]) if m.get("created_at") else None,
                attachments=list(m.get("attachments") or []),
            )
            for m in link.messages
        ],
    )
