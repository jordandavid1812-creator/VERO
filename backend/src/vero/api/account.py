"""The signed-in user's own account: password, 2FA, data export and deletion."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import delete
from sqlalchemy.orm import Session

from vero.api.auth import start_session
from vero.api.deps import current_user, enforce_rate, get_db, reauthenticate
from vero.api.schemas import (
    AccountDeleteIn,
    AccountOut,
    PasswordChangeIn,
    ReauthIn,
    RecoveryCodesOut,
    TotpEnableIn,
    TotpSetupOut,
)
from vero.models import MfaChallenge, User
from vero.security import totp
from vero.security.csrf import CSRF_COOKIE
from vero.security.passwords import hash_password
from vero.security.sessions import SESSION_COOKIE, revoke_all_for_user
from vero.services.accounts import (
    delete_user,
    export_user,
    issue_setup_token,
    totp_enabled,
    user_count,
)
from vero.services.audit import audit

router = APIRouter(prefix="/api/account", tags=["account"])


def _account_out(u: User) -> AccountOut:
    return AccountOut(
        id=u.id,
        username=u.username,
        role=u.role,
        created_at=u.created_at,
        totp_enabled=totp_enabled(u),
        recovery_codes_left=len(u.recovery_codes or []) if totp_enabled(u) else 0,
    )


@router.get("", response_model=AccountOut)
def get_account(user: User = Depends(current_user)) -> AccountOut:
    return _account_out(user)


@router.post("/password", status_code=204)
def change_password(
    body: PasswordChangeIn,
    request: Request,
    response: Response,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> None:
    # The session already passed 2FA; changing the password needs the current one.
    reauthenticate(request, db, user, body.current_password, None, require_code=False)
    user.password_hash = hash_password(body.new_password)
    audit(db, user.id, "account.password_changed")
    db.commit()
    # Sign out every other session; keep this browser signed in with a fresh session.
    revoke_all_for_user(db, user.id)
    start_session(request, response, db, user)


# -- 2FA ------------------------------------------------------------------------------
@router.post("/2fa/setup", response_model=TotpSetupOut)
def totp_setup(
    body: ReauthIn,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> TotpSetupOut:
    """Start enrolment: a new secret is held as pending until a code confirms it."""
    if totp_enabled(user):
        raise HTTPException(409, "Two-factor authentication is already on")
    reauthenticate(request, db, user, body.password, None)
    secret = totp.new_secret()
    user.totp_pending_enc = request.app.state.secret_box.encrypt(secret)
    db.commit()
    return TotpSetupOut(secret=secret, otpauth_uri=totp.provisioning_uri(secret, user.username))


@router.post("/2fa/enable", response_model=RecoveryCodesOut)
def totp_enable(
    body: TotpEnableIn,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> RecoveryCodesOut:
    if totp_enabled(user):
        raise HTTPException(409, "Two-factor authentication is already on")
    if user.totp_pending_enc is None:
        raise HTTPException(400, "Start two-factor setup first")
    box = request.app.state.secret_box
    key = f"totp-enable:{user.id}"
    enforce_rate(request, key)
    step = totp.verify(box.decrypt(user.totp_pending_enc), body.code, last_used_step=None)
    if step is None:
        request.app.state.login_limiter.hit(key)
        raise HTTPException(400, "That code is not right. Check the time on your device.")
    codes = totp.new_recovery_codes()
    user.totp_secret_enc = user.totp_pending_enc
    user.totp_pending_enc = None
    user.totp_last_step = step
    user.recovery_codes = [totp.hash_recovery(c) for c in codes]
    audit(db, user.id, "account.2fa_enabled")
    db.commit()
    return RecoveryCodesOut(recovery_codes=codes)


@router.post("/2fa/disable", status_code=204)
def totp_disable(
    body: ReauthIn,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> None:
    if not totp_enabled(user):
        raise HTTPException(409, "Two-factor authentication is off")
    reauthenticate(request, db, user, body.password, body.code)
    user.totp_secret_enc = None
    user.totp_pending_enc = None
    user.totp_last_step = None
    user.recovery_codes = []
    db.execute(delete(MfaChallenge).where(MfaChallenge.user_id == user.id))
    audit(db, user.id, "account.2fa_disabled")
    db.commit()


@router.post("/2fa/recovery-codes", response_model=RecoveryCodesOut)
def regenerate_recovery_codes(
    body: ReauthIn,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> RecoveryCodesOut:
    if not totp_enabled(user):
        raise HTTPException(409, "Two-factor authentication is off")
    reauthenticate(request, db, user, body.password, body.code)
    codes = totp.new_recovery_codes()
    user.recovery_codes = [totp.hash_recovery(c) for c in codes]
    audit(db, user.id, "account.recovery_codes_regenerated")
    db.commit()
    return RecoveryCodesOut(recovery_codes=codes)


# -- export and delete -----------------------------------------------------------------
@router.post("/export")
def export(user: User = Depends(current_user), db: Session = Depends(get_db)) -> Response:
    """Download everything Vero stores about you as JSON (POST: CSRF-protected)."""
    data = export_user(db, user)
    audit(db, user.id, "account.exported")
    db.commit()
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    return Response(
        content=json.dumps(data, ensure_ascii=False, indent=2),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="vero-export-{stamp}.json"'},
    )


@router.post("/delete", status_code=204)
def delete_account(
    body: AccountDeleteIn,
    request: Request,
    response: Response,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> None:
    """Permanently erase the signed-in account and all of its data."""
    if user.role == "owner" and user_count(db) > 1:
        raise HTTPException(
            409, "The owner can delete their account only after removing every other user"
        )
    reauthenticate(request, db, user, body.password, body.code)
    was_owner = user.role == "owner"
    delete_user(db, request.app.state.settings, user)
    audit(db, None, "account.deleted")  # anonymous tombstone: no id, no username
    db.commit()
    if was_owner and user_count(db) == 0:
        # The instance is back to first-run state; issue a fresh setup code.
        request.app.state.setup_token = issue_setup_token(request.app.state.settings)
    response.delete_cookie(SESSION_COOKIE, path="/")
    response.delete_cookie(CSRF_COOKIE, path="/")
