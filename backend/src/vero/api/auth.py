from __future__ import annotations

import hmac
import math

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from vero.api.deps import client_ip, current_user, get_db
from vero.api.schemas import AuthStatusOut, CsrfOut, LoginIn, SetupIn, UserOut
from vero.models import User
from vero.security.csrf import CSRF_COOKIE, new_csrf_token
from vero.security.passwords import hash_password, needs_rehash, verify_password
from vero.security.sessions import (
    SESSION_COOKIE,
    create_session,
    revoke_token,
    user_for_token,
)
from vero.services.audit import audit

router = APIRouter(prefix="/api/auth", tags=["auth"])


def _user_out(u: User) -> UserOut:
    return UserOut(id=u.id, username=u.username, role=u.role)


def _set_session_cookie(request: Request, response: Response, token: str) -> None:
    s = request.app.state.settings
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=s.session_ttl_hours * 3600,
        httponly=True,
        secure=s.cookie_secure,
        samesite="lax",
        path="/",
    )
    # Rotate the CSRF token on every login.
    response.set_cookie(
        CSRF_COOKIE,
        new_csrf_token(),
        max_age=s.session_ttl_hours * 3600,
        httponly=False,
        secure=s.cookie_secure,
        samesite="lax",
        path="/",
    )


def _user_count(db: Session) -> int:
    return int(db.scalar(select(func.count()).select_from(User)) or 0)


@router.get("/status", response_model=AuthStatusOut)
def status(request: Request, db: Session = Depends(get_db)) -> AuthStatusOut:
    user = user_for_token(db, request.cookies.get(SESSION_COOKIE))
    return AuthStatusOut(
        setup_required=_user_count(db) == 0, user=_user_out(user) if user else None
    )


@router.get("/csrf", response_model=CsrfOut)
def csrf(request: Request, response: Response) -> CsrfOut:
    token = request.cookies.get(CSRF_COOKIE) or new_csrf_token()
    s = request.app.state.settings
    response.set_cookie(
        CSRF_COOKIE,
        token,
        max_age=s.session_ttl_hours * 3600,
        httponly=False,
        secure=s.cookie_secure,
        samesite="lax",
        path="/",
    )
    return CsrfOut(csrf_token=token)


@router.post("/setup", response_model=UserOut, status_code=201)
def setup(
    body: SetupIn, request: Request, response: Response, db: Session = Depends(get_db)
) -> UserOut:
    limiter = request.app.state.login_limiter
    ip_key = f"setup-ip:{client_ip(request)}"
    wait = limiter.retry_after(ip_key)
    if wait > 0:
        raise HTTPException(429, "Too many attempts", headers={"Retry-After": str(math.ceil(wait))})
    if _user_count(db) > 0:
        raise HTTPException(409, "Setup already completed")
    expected: str = request.app.state.setup_token
    if not hmac.compare_digest(body.setup_token.encode(), expected.encode()):
        limiter.hit(ip_key)
        audit(db, None, "auth.setup_failed", ip=client_ip(request))
        db.commit()
        raise HTTPException(403, "Invalid setup token")
    user = User(username=body.username, password_hash=hash_password(body.password), role="owner")
    db.add(user)
    db.flush()
    audit(db, user.id, "auth.owner_created", username=user.username)
    db.commit()
    _set_session_cookie(
        request, response, create_session(db, user, request.app.state.settings.session_ttl_hours)
    )
    return _user_out(user)


@router.post("/login", response_model=UserOut)
def login(
    body: LoginIn, request: Request, response: Response, db: Session = Depends(get_db)
) -> UserOut:
    limiter = request.app.state.login_limiter
    keys = (f"login-ip:{client_ip(request)}", f"login-user:{body.username.lower()}")
    wait = limiter.retry_after(*keys)
    if wait > 0:
        raise HTTPException(
            429,
            "Too many login attempts. Try again later.",
            headers={"Retry-After": str(math.ceil(wait))},
        )
    user = db.scalar(select(User).where(func.lower(User.username) == body.username.lower()))
    if not verify_password(user.password_hash if user else None, body.password) or user is None:
        limiter.hit(*keys)
        audit(db, user.id if user else None, "auth.login_failed", ip=client_ip(request))
        db.commit()
        raise HTTPException(401, "Invalid username or password")
    limiter.reset(f"login-user:{body.username.lower()}")
    if needs_rehash(user.password_hash):
        user.password_hash = hash_password(body.password)
    audit(db, user.id, "auth.login", ip=client_ip(request))
    db.commit()
    _set_session_cookie(
        request, response, create_session(db, user, request.app.state.settings.session_ttl_hours)
    )
    return _user_out(user)


@router.post("/logout", status_code=204)
def logout(request: Request, response: Response, db: Session = Depends(get_db)) -> None:
    revoke_token(db, request.cookies.get(SESSION_COOKIE))
    response.delete_cookie(SESSION_COOKIE, path="/")


@router.get("/me", response_model=UserOut)
def me(user: User = Depends(current_user)) -> UserOut:
    return _user_out(user)
