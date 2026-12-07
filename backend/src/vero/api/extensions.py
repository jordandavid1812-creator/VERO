"""Skills (every user), and the owner's review of MCP connections and hooks.

Connections and hooks are defined only in files on the server (mcp.json, hooks.json).
Here the owner can see them, approve or withdraw each connection tool, and reconnect;
nothing here can add a connection, run a program or loosen a hook.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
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
    SkillToggleIn,
)
from vero.models import User
from vero.services import skills as sk
from vero.services.audit import audit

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
    out = [_out(v) for v in items]
    taken = {v.name for v in items}
    off = set(user.disabled_skills or [])
    mcp = getattr(request.app.state, "mcp", None)
    for p in mcp.prompts_for(user.role) if mcp is not None else []:
        if p.command in taken:
            continue  # a skill of the same name wins
        out.append(
            SkillOut(
                id=None,
                name=p.command,
                description=p.description or f"Prompt from the connection {p.server}",
                instructions="",
                enabled=p.command not in off,
                source="connection",
                updated_at=None,
                connection=p.server,
                arguments=p.arguments,
            )
        )
    return SkillListOut(available=settings.enable_skills, max_items=sk.MAX_PER_USER, items=out)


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


@router.put("/skills/shared/{name}", response_model=SkillOut)
def toggle_shared_skill(
    name: str,
    body: SkillToggleIn,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> SkillOut:
    """Switch a skill shared by the server operator (or a connection's prompt) on or off,
    for this user only."""
    settings = request.app.state.settings
    shared = next((s for s in sk.server_skills(settings.skills_path) if s.name == name), None)
    mcp = getattr(request.app.state, "mcp", None)
    prompt = None
    if shared is None and mcp is not None:
        prompt = next((p for p in mcp.prompts_for(user.role) if p.command == name), None)
    if shared is None and prompt is None:
        raise HTTPException(404, "Skill not found")
    sk.set_shared_enabled(db, user, name, body.enabled)
    db.commit()
    if prompt is not None:
        return SkillOut(
            id=None,
            name=prompt.command,
            description=prompt.description,
            instructions="",
            enabled=body.enabled,
            source="connection",
            updated_at=None,
            connection=prompt.server,
            arguments=prompt.arguments,
        )
    view = next(v for v in sk.list_skills(db, user.id, settings) if v.name == name)
    return _out(view)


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


@router.post("/mcp/{server}/sign-out", status_code=202)
async def mcp_sign_out(server: str, request: Request, owner: User = Depends(require_owner)) -> None:
    if not await _mcp(request).sign_out(owner.id, server):
        raise HTTPException(404, "No such connection with sign-in")


@router.get("/mcp/oauth/callback", include_in_schema=False)
async def mcp_oauth_callback(
    request: Request,
    state: str = Query(min_length=8, max_length=500),
    code: str | None = Query(default=None, max_length=4000),
    error: str | None = Query(default=None, max_length=200),
    iss: str | None = Query(default=None, max_length=2000),
    owner: User = Depends(require_owner),
) -> RedirectResponse:
    """Where the service sends the browser back after sign-in. Accepted only for the
    sign-in in progress (matching state) and from the signed-in owner."""
    name = _mcp(request).complete_sign_in(state, code, error, iss)
    if name is None:
        raise HTTPException(400, "No sign-in with this state is in progress")
    with request.app.state.db.session() as db:
        audit(db, owner.id, "mcp.signed_in" if not error else "mcp.sign_in_refused", server=name)
        db.commit()
    return RedirectResponse("/?connected=" + name, status_code=303)


@router.post("/extensions/reload")
async def reload_files(request: Request, owner: User = Depends(require_owner)) -> dict[str, Any]:
    """Read mcp.json and hooks.json again now (they are also watched for changes)."""
    from vero.main import reload_hooks

    changes = await _mcp(request).reload()
    reload_hooks(request.app)
    with request.app.state.db.session() as db:
        audit(db, owner.id, "extensions.reloaded", **changes)
        db.commit()
    return {"connections": changes, "hooks": request.app.state.hooks_status.as_dict()}


@router.get("/hooks", response_model=HooksOut)
def hooks_status(request: Request, owner: User = Depends(require_owner)) -> HooksOut:
    return HooksOut.model_validate(request.app.state.hooks_status.as_dict())
