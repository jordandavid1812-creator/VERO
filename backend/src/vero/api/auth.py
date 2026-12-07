from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, cast

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from vero.api.deps import client_ip, current_user, enforce_rate, get_db
from vero.api.schemas import (
    AuthStatusOut,
    CsrfOut,
    LoginIn,
    LoginOut,
    MfaLoginIn,
    RegisterIn,
    SetupIn,
    UserOut,
)
from vero.models import Invite, MfaChallenge, User
from vero.security.csrf import CSRF_COOKIE, new_csrf_token
from vero.security.passwords import hash_password, needs_rehash, verify_password
from vero.security.sessions import (
    SESSION_COOKIE,
    create_session,
    revoke_token,
    user_for_token,
)
from vero.services.accounts import check_second_factor, totp_enabled, user_count
from vero.services.audit import audit

if TYPE_CHECKING:
    from sqlalchemy.engine import CursorResult

router = APIRouter(prefix="/api/auth", tags=["auth"])

MFA_MAX_ATTEMPTS = 5


def _sha(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _user_out(u: User) -> UserOut:
    return UserOut(id=u.id, username=u.username, role=u.role)


def set_session_cookie(request: Request, response: Response, token: str) -> None:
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


def start_session(request: Request, response: Response, db: Session, user: User) -> None:
    ttl = request.app.state.settings.session_ttl_hours
    set_session_cookie(request, response, create_session(db, user, ttl))


@router.get("/status", response_model=AuthStatusOut)
def status(request: Request, db: Session = Depends(get_db)) -> AuthStatusOut:
    user = user_for_token(db, request.cookies.get(SESSION_COOKIE))
    return AuthStatusOut(setup_required=user_count(db) == 0, user=_user_out(user) if user else None)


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
    ip_key = f"setup-ip:{client_ip(request)}"
    enforce_rate(request, ip_key)
    if user_count(db) > 0:
        raise HTTPException(409, "Setup already completed")
    expected: str = request.app.state.setup_token
    if not hmac.compare_digest(body.setup_token.encode(), expected.encode()):
        request.app.state.login_limiter.hit(ip_key)
        audit(db, None, "auth.setup_failed", ip=client_ip(request))
        db.commit()
        raise HTTPException(403, "Invalid setup token")
    user = User(username=body.username, password_hash=hash_password(body.password), role="owner")
    db.add(user)
    db.flush()
    audit(db, user.id, "auth.owner_created", username=user.username)
    db.commit()
    start_session(request, response, db, user)
    return _user_out(user)


@router.post("/register", response_model=UserOut, status_code=201)
def register(
    body: RegisterIn, request: Request, response: Response, db: Session = Depends(get_db)
) -> UserOut:
    """Create an account from a single-use invite code."""
    ip_key = f"register-ip:{client_ip(request)}"
    enforce_rate(request, ip_key)
    now = datetime.now(UTC)
    invite = db.scalar(select(Invite).where(Invite.token_hash == _sha(body.invite_code)))
    if invite is None or invite.used_at is not None or _aware(invite.expires_at) <= now:
        request.app.state.login_limiter.hit(ip_key)
        audit(db, None, "auth.register_failed", ip=client_ip(request))
        db.commit()
        raise HTTPException(403, "This invite is invalid, expired or already used")
    if db.scalar(select(User).where(func.lower(User.username) == body.username.lower())):
        raise HTTPException(409, "That username is taken")
    user = User(
        username=body.username, password_hash=hash_password(body.password), role=invite.role
    )
    db.add(user)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "That username is taken") from None
    # Claim the invite atomically: a concurrent registration with the same code loses.
    result = db.execute(
        update(Invite)
        .where(Invite.id == invite.id, Invite.used_at.is_(None))
        .values(used_at=now, used_by=user.id)
    )
    claimed = cast("CursorResult[Any]", result).rowcount
    if claimed != 1:
        db.rollback()
        raise HTTPException(403, "This invite is invalid, expired or already used")
    audit(db, user.id, "auth.registered", username=user.username, role=user.role, invite=invite.id)
    db.commit()
    start_session(request, response, db, user)
    return _user_out(user)


@router.post("/login", response_model=LoginOut)
def login(
    body: LoginIn, request: Request, response: Response, db: Session = Depends(get_db)
) -> LoginOut:
    limiter = request.app.state.login_limiter
    keys = (f"login-ip:{client_ip(request)}", f"login-user:{body.username.lower()}")
    enforce_rate(request, *keys, message="Too many login attempts. Try again later.")
    user = db.scalar(select(User).where(func.lower(User.username) == body.username.lower()))
    if not verify_password(user.password_hash if user else None, body.password) or user is None:
        limiter.hit(*keys)
        audit(db, user.id if user else None, "auth.login_failed", ip=client_ip(request))
        db.commit()
        raise HTTPException(401, "Invalid username or password")
    if needs_rehash(user.password_hash):
        user.password_hash = hash_password(body.password)
    if totp_enabled(user):
        # Password is right; a second factor is still needed. No session yet.
        token = secrets.token_urlsafe(32)
        db.execute(
            delete(MfaChallenge).where(
                MfaChallenge.user_id == user.id, MfaChallenge.expires_at <= datetime.now(UTC)
            )
        )
        ttl = request.app.state.settings.mfa_challenge_seconds
        db.add(
            MfaChallenge(
                user_id=user.id,
                token_hash=_sha(token),
                expires_at=datetime.now(UTC) + timedelta(seconds=ttl),
            )
        )
        audit(db, user.id, "auth.password_ok_mfa_pending", ip=client_ip(request))
        db.commit()
        return LoginOut(user=None, mfa_required=True, mfa_token=token)
    limiter.reset(keys[1])
    audit(db, user.id, "auth.login", ip=client_ip(request))
    db.commit()
    start_session(request, response, db, user)
    return LoginOut(user=_user_out(user))


@router.post("/login/mfa", response_model=LoginOut)
def login_mfa(
    body: MfaLoginIn, request: Request, response: Response, db: Session = Depends(get_db)
) -> LoginOut:
    limiter = request.app.state.login_limiter
    ch = db.scalar(select(MfaChallenge).where(MfaChallenge.token_hash == _sha(body.mfa_token)))
    if ch is None or _aware(ch.expires_at) <= datetime.now(UTC):
        raise HTTPException(401, "Sign-in expired. Enter your password again.")
    user_key = f"mfa-user:{ch.user_id}"
    enforce_rate(request, user_key, message="Too many codes tried. Try again later.")
    user = db.get(User, ch.user_id)
    if user is None:
        raise HTTPException(401, "Sign-in expired. Enter your password again.")
    method = check_second_factor(request.app.state.secret_box, user, body.code)
    if method is None:
        ch.attempts += 1
        limiter.hit(user_key)
        audit(db, user.id, "auth.mfa_failed", ip=client_ip(request))
        if ch.attempts >= MFA_MAX_ATTEMPTS:
            db.delete(ch)  # force a fresh password entry
        db.commit()
        raise HTTPException(401, "Invalid code")
    db.delete(ch)
    limiter.reset(f"login-user:{user.username.lower()}")
    audit(db, user.id, "auth.login", ip=client_ip(request), mfa=method)
    db.commit()
    start_session(request, response, db, user)
    return LoginOut(user=_user_out(user))


@router.post("/logout", status_code=204)
def logout(request: Request, response: Response, db: Session = Depends(get_db)) -> None:
    revoke_token(db, request.cookies.get(SESSION_COOKIE))
    response.delete_cookie(SESSION_COOKIE, path="/")


@router.get("/me", response_model=UserOut)
def me(user: User = Depends(current_user)) -> UserOut:
    return _user_out(user)
