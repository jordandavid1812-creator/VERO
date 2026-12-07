"""Skills (every user), and the owner's review of MCP connections and hooks.

Connections and hooks are defined only in files on the server (mcp.json, hooks.json).
Here the owner can see them, approve or withdraw each connection tool, and reconnect;
nothing here can add a connection, run a program or loosen a hook.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from vero.api.deps import current_user, get_db
from vero.api.schemas import (
    HooksOut,
    McpApprovalIn,
    McpOverviewOut,
    ObjId,
    SkillIn,
    SkillListOut,
    SkillOut,
    SkillPatchIn,
)
from vero.models import User
from vero.services import skills as sk

router = APIRouter(prefix="/api", tags=["extensions"])


def require_owner(user: User = Depends(current_user)) -> User:
    if user.role != "owner":
        raise HTTPException(403, "Only the owner can manage connections")
    return user


# -- skills ------------------------------------------------------------------------------
def _out(v: sk.SkillView) -> SkillOut:
    return SkillOut(
        id=v.id,
        name=v.name,
        description=v.description,
        instructions=v.instructions,
        enabled=v.enabled,
        source=v.source,
        updated_at=v.updated_at,
    )


def _own(db: Session, user: User, sid: str) -> Any:
    skill = sk.get_own(db, user.id, sid)
    if skill is None:
        raise HTTPException(404, "Skill not found")
    return skill


@router.get("/skills", response_model=SkillListOut)
def list_skills(
    request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> SkillListOut:
    settings = request.app.state.settings
    items = sk.list_skills(db, user.id, settings) if settings.enable_skills else []
    return SkillListOut(
        available=settings.enable_skills,
        max_items=sk.MAX_PER_USER,
        items=[_out(v) for v in items],
    )


@router.post("/skills", response_model=SkillOut, status_code=201)
def create_skill(
    body: SkillIn,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> SkillOut:
    if not request.app.state.settings.enable_skills:
        raise HTTPException(404, "Skills are turned off on this server")
    try:
        skill = sk.create(db, user.id, body.name, body.description, body.instructions)
    except sk.SkillError as exc:
        raise HTTPException(400, str(exc)) from None
    db.commit()
    return _out(sk.view(skill))


@router.patch("/skills/{sid}", response_model=SkillOut)
def update_skill(
    sid: ObjId,
    body: SkillPatchIn,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> SkillOut:
    skill = _own(db, user, sid)
    try:
        sk.update(
            db,
            skill,
            name=body.name,
            description=body.description,
            instructions=body.instructions,
            enabled=body.enabled,
        )
    except sk.SkillError as exc:
        raise HTTPException(400, str(exc)) from None
    db.commit()
    return _out(sk.view(skill))


@router.delete("/skills/{sid}", status_code=204)
def delete_skill(
    sid: ObjId, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> None:
    sk.delete(db, _own(db, user, sid))
    db.commit()


# -- connections (owner) ---------------------------------------------------------------------
def _mcp(request: Request) -> Any:
    return request.app.state.mcp


@router.get("/mcp", response_model=McpOverviewOut)
def mcp_overview(request: Request, owner: User = Depends(require_owner)) -> McpOverviewOut:
    return McpOverviewOut.model_validate(_mcp(request).overview())


@router.post("/mcp/approvals", response_model=McpOverviewOut)
def mcp_approve(
    body: McpApprovalIn, request: Request, owner: User = Depends(require_owner)
) -> McpOverviewOut:
    mcp = _mcp(request)
    if not mcp.set_approval(owner.id, body.server, body.tool, body.approve):
        raise HTTPException(409, "That tool is not offered right now (reconnect and try again)")
    return McpOverviewOut.model_validate(mcp.overview())


@router.post("/mcp/{server}/reconnect", status_code=202)
async def mcp_reconnect(
    server: str, request: Request, owner: User = Depends(require_owner)
) -> None:
    if not _mcp(request).reconnect(server):
        raise HTTPException(404, "No such connection")


@router.get("/hooks", response_model=HooksOut)
def hooks_status(request: Request, owner: User = Depends(require_owner)) -> HooksOut:
    return HooksOut.model_validate(request.app.state.hooks_status.as_dict())
