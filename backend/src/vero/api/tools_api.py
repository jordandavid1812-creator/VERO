"""Tool settings (mode and rules) and the Approve/Deny endpoint for paused tool calls.

These are the only ways to change what tools may do, and every one of them needs the
signed-in user's session plus the CSRF token. Tool output and web content cannot
reach them.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from vero.agent.permissions import url_host
from vero.agent.subagents import subagents_for
from vero.agent.tools.registry import operator_tools
from vero.api.deps import current_user, get_db
from vero.api.schemas import (
    ApprovalIn,
    ModeIn,
    ObjId,
    RuleIn,
    RuleOut,
    ToolInfoOut,
    ToolSettingsOut,
)
from vero.models import PermissionRule, User
from vero.services.audit import audit
from vero.services.chat import ConversationNotFoundError, get_owned_conversation
from vero.services.prefs import PrefError

router = APIRouter(prefix="/api", tags=["tools"])
MAX_RULES = 200


def _rule_out(r: PermissionRule) -> RuleOut:
    return RuleOut(id=r.id, effect=r.effect, tool=r.tool, domain=r.domain, created_at=r.created_at)


@router.get("/tools", response_model=ToolSettingsOut)
def tool_settings(
    request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> ToolSettingsOut:
    settings = request.app.state.settings
    tools = operator_tools(settings)
    # Approved tools from the operator's MCP connections that this user may use.
    tools.update(request.app.state.mcp.specs_for(user.role))
    rules = db.scalars(
        select(PermissionRule)
        .where(PermissionRule.user_id == user.id)
        .order_by(PermissionRule.created_at)
    )
    subs = [s.name for s, _ in subagents_for(set(tools))] if settings.enable_subagents else []
    return ToolSettingsOut(
        mode=request.app.state.prefs.value(db, user, "tools.permission_mode"),
        tools=[
            ToolInfoOut(name=t.name, description=t.description, risk=t.risk) for t in tools.values()
        ],
        rules=[_rule_out(r) for r in rules],
        subagents=subs,
        allow_rules=request.app.state.prefs.allow_rules_ok(db, user),
    )


@router.put("/tools/mode", status_code=204)
def set_mode(
    body: ModeIn,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> None:
    """Kept for the permission card; the same as PUT /api/settings/tools.permission_mode."""
    try:
        request.app.state.prefs.set_mine(db, user, "tools.permission_mode", body.mode)
    except PrefError as exc:
        raise HTTPException(403 if "locked" in str(exc) else 400, str(exc)) from None
    db.commit()


ALLOW_RULES_OFF = (
    "The owner limits what Vero may do without asking, so allow rules are switched off."
)


def _add_rule(
    request: Request, db: Session, user: User, effect: str, tool: str, domain: str | None
) -> PermissionRule:
    if effect == "allow" and not request.app.state.prefs.allow_rules_ok(db, user):
        raise HTTPException(403, ALLOW_RULES_OFF)
    existing = db.scalar(
        select(PermissionRule).where(
            PermissionRule.user_id == user.id,
            PermissionRule.effect == effect,
            PermissionRule.tool == tool,
            PermissionRule.domain.is_(None) if domain is None else PermissionRule.domain == domain,
        )
    )
    if existing:
        return existing
    count = len(
        list(db.scalars(select(PermissionRule.id).where(PermissionRule.user_id == user.id)))
    )
    if count >= MAX_RULES:
        raise HTTPException(409, f"At most {MAX_RULES} rules")
    rule = PermissionRule(user_id=user.id, effect=effect, tool=tool, domain=domain)
    db.add(rule)
    db.flush()
    audit(db, user.id, "settings.rule_added", rule=rule.id, effect=effect, tool=tool, domain=domain)
    return rule


@router.post("/tools/rules", response_model=RuleOut, status_code=201)
def add_rule(
    body: RuleIn,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> RuleOut:
    rule = _add_rule(request, db, user, body.effect, body.tool, body.domain)
    db.commit()
    return _rule_out(rule)


@router.delete("/tools/rules/{rid}", status_code=204)
def delete_rule(
    rid: ObjId, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> None:
    rule = db.scalar(
        select(PermissionRule).where(PermissionRule.id == rid, PermissionRule.user_id == user.id)
    )
    if rule is None:
        raise HTTPException(404, "Rule not found")
    db.delete(rule)
    audit(db, user.id, "settings.rule_removed", rule=rid, effect=rule.effect, tool=rule.tool)
    db.commit()


@router.post("/chats/{cid}/approvals/{aid}", status_code=204)
def decide(
    cid: ObjId,
    aid: str,
    body: ApprovalIn,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> None:
    """Approve or deny a paused tool call. Only the owner of the chat can do this."""
    try:
        get_owned_conversation(db, user.id, cid)
    except ConversationNotFoundError:
        raise HTTPException(404, "Chat not found") from None
    broker = request.app.state.chat.broker
    pending = broker.get(user.id, cid, aid)
    if pending is None:
        raise HTTPException(404, "No such pending approval (it may have expired)")
    if body.decision == "allow" and body.remember:
        if pending.once_only:
            # Commands and file writes are approved one call at a time, never standing.
            raise HTTPException(400, "This kind of tool can only be allowed once")
        domain = url_host(pending.args) if pending.tool == "web_fetch" else None
        _add_rule(request, db, user, "allow", pending.tool, domain)
        db.commit()
    if not broker.resolve(user.id, cid, aid, body.decision):
        raise HTTPException(409, "This approval was already decided")
