from __future__ import annotations

import math
from collections.abc import Iterator

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from vero.models import User
from vero.security.passwords import verify_password
from vero.security.sessions import SESSION_COOKIE, user_for_token
from vero.services.accounts import check_second_factor, totp_enabled
from vero.services.audit import audit


def get_db(request: Request) -> Iterator[Session]:
    with request.app.state.db.session() as s:
        yield s


def current_user(request: Request, db: Session = Depends(get_db)) -> User:
    user = user_for_token(db, request.cookies.get(SESSION_COOKIE))
    if user is None:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return user


def require_admin(user: User = Depends(current_user)) -> User:
    if user.role not in ("owner", "admin"):
        raise HTTPException(status_code=403, detail="Admin only")
    return user


def client_ip(request: Request) -> str:
    if request.app.state.settings.trust_forwarded_for:
        fwd = request.headers.get("x-forwarded-for")
        if fwd:
            # Rightmost entry is the one appended by our own proxy.
            return fwd.split(",")[-1].strip()
    return request.client.host if request.client else "unknown"


def enforce_rate(request: Request, *keys: str, message: str = "Too many attempts") -> None:
    """Raise 429 (with Retry-After) if any key is over its limit."""
    wait = request.app.state.login_limiter.retry_after(*keys)
    if wait > 0:
        raise HTTPException(429, message, headers={"Retry-After": str(math.ceil(wait))})


def reauthenticate(
    request: Request,
    db: Session,
    user: User,
    password: str,
    code: str | None,
    *,
    require_code: bool = True,
) -> str:
    """Confirm the signed-in user for a sensitive action: password, plus a 2FA code when
    2FA is on (unless require_code=False). Rate-limited per user; failures are audited.
    Returns the factor used."""
    key = f"reauth-user:{user.id}"
    enforce_rate(request, key)
    ok = verify_password(user.password_hash, password)
    method = "password"
    if ok and require_code and totp_enabled(user):
        used = check_second_factor(request.app.state.secret_box, user, code) if code else None
        ok = used is not None
        method = used or method
    if not ok:
        request.app.state.login_limiter.hit(key)
        audit(db, user.id, "auth.reauth_failed", ip=client_ip(request))
        db.commit()
        raise HTTPException(403, "Password or code is incorrect")
    return method
