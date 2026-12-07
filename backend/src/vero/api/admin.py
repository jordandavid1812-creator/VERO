"""User and invite management.

Role rules (nobody can grant more than they hold):
- owner: invite admins or users, change roles between admin and user, remove anyone but
  themselves.
- admin: invite users only, remove users only, see and revoke only their own invites.
- The owner's role can never be changed or removed here.
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from vero.api.deps import get_db, require_admin
from vero.api.schemas import (
    AdminUserOut,
    InviteCreatedOut,
    InviteIn,
    InviteOut,
    ObjId,
    RolePatch,
)
from vero.models import Invite, User
from vero.security.sessions import revoke_all_for_user
from vero.services.accounts import delete_user, totp_enabled
from vero.services.audit import audit

router = APIRouter(prefix="/api/admin", tags=["admin"])


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _invite_status(inv: Invite) -> Literal["pending", "used", "expired"]:
    if inv.used_at is not None:
        return "used"
    return "expired" if _aware(inv.expires_at) <= datetime.now(UTC) else "pending"


def _invite_out(inv: Invite, creator: str | None) -> InviteOut:
    return InviteOut(
        id=inv.id,
        role=inv.role,
        created_by=creator,
        created_at=inv.created_at,
        expires_at=inv.expires_at,
        used_at=inv.used_at,
        status=_invite_status(inv),
    )


def _user_out(u: User) -> AdminUserOut:
    return AdminUserOut(
        id=u.id,
        username=u.username,
        role=u.role,
        created_at=u.created_at,
        totp_enabled=totp_enabled(u),
    )


# -- users ---------------------------------------------------------------------------
@router.get("/users", response_model=list[AdminUserOut])
def list_users(
    admin: User = Depends(require_admin), db: Session = Depends(get_db)
) -> list[AdminUserOut]:
    return [_user_out(u) for u in db.scalars(select(User).order_by(User.created_at))]


def _target(db: Session, uid: str) -> User:
    user = db.get(User, uid)
    if user is None:
        raise HTTPException(404, "User not found")
    return user


@router.patch("/users/{uid}", response_model=AdminUserOut)
def change_role(
    uid: ObjId,
    body: RolePatch,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> AdminUserOut:
    if admin.role != "owner":
        raise HTTPException(403, "Only the owner can change roles")
    target = _target(db, uid)
    if target.id == admin.id or target.role == "owner":
        raise HTTPException(403, "The owner's role cannot be changed")
    if target.role != body.role:
        old = target.role
        target.role = body.role
        audit(db, admin.id, "admin.role_changed", target=target.id, old=old, new=body.role)
        db.commit()
    return _user_out(target)


@router.delete("/users/{uid}", status_code=204)
def remove_user(
    uid: ObjId,
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> None:
    target = _target(db, uid)
    if target.id == admin.id:
        raise HTTPException(403, "Use account settings to delete your own account")
    if target.role == "owner" or (admin.role == "admin" and target.role != "user"):
        raise HTTPException(403, "You cannot remove this user")
    revoke_all_for_user(db, target.id)
    target_id = target.id
    delete_user(db, request.app.state.settings, target)
    # Record who removed whom by id only; the username is erased with the account.
    audit(db, admin.id, "admin.user_removed", target=target_id)
    db.commit()


# -- invites --------------------------------------------------------------------------
@router.post("/invites", response_model=InviteCreatedOut, status_code=201)
def create_invite(
    body: InviteIn,
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> InviteCreatedOut:
    if body.role == "admin" and admin.role != "owner":
        raise HTTPException(403, "Only the owner can invite admins")
    hours = body.expires_hours or request.app.state.settings.invite_ttl_hours
    code = secrets.token_urlsafe(24)
    inv = Invite(
        token_hash=hashlib.sha256(code.encode()).hexdigest(),
        role=body.role,
        created_by=admin.id,
        expires_at=datetime.now(UTC) + timedelta(hours=hours),
    )
    db.add(inv)
    db.flush()
    audit(db, admin.id, "admin.invite_created", invite=inv.id, role=inv.role, hours=hours)
    db.commit()
    return InviteCreatedOut(**_invite_out(inv, admin.username).model_dump(), code=code)


def _visible_invites(db: Session, admin: User) -> list[tuple[Invite, str | None]]:
    q = select(Invite, User.username).join(User, User.id == Invite.created_by, isouter=True)
    if admin.role != "owner":
        q = q.where(Invite.created_by == admin.id)
    return [(inv, name) for inv, name in db.execute(q.order_by(Invite.created_at.desc()))]


@router.get("/invites", response_model=list[InviteOut])
def list_invites(
    admin: User = Depends(require_admin), db: Session = Depends(get_db)
) -> list[InviteOut]:
    return [_invite_out(inv, name) for inv, name in _visible_invites(db, admin)]


@router.delete("/invites/{iid}", status_code=204)
def revoke_invite(
    iid: ObjId, admin: User = Depends(require_admin), db: Session = Depends(get_db)
) -> None:
    q = select(Invite).where(Invite.id == iid)
    if admin.role != "owner":
        q = q.where(Invite.created_by == admin.id)
    inv = db.scalar(q)
    if inv is None:
        raise HTTPException(404, "Invite not found")
    db.delete(inv)
    audit(db, admin.id, "admin.invite_revoked", invite=iid)
    db.commit()
