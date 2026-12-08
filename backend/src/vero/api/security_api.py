"""Security settings: the approval policy for tools, and connections.

Everyone signed in can read the policy (the Tools settings show which tools always ask).
Only the owner can change it, and never so that sending, deleting, paying or booking runs
without a click (agent/policy.py). Every change is in the audit log.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import asdict
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from vero.agent import policy
from vero.agent.tools.base import ToolSpec
from vero.agent.tools.code import PYTHON_RUN
from vero.agent.tools.google_tools import (
    CALENDAR_CREATE,
    CALENDAR_LIST,
    EMAIL_DRAFT,
    EMAIL_READ,
    EMAIL_SEARCH,
    EMAIL_SEND,
)
from vero.agent.tools.registry import ALL_TOOLS, operator_tools
from vero.api.deps import current_user, get_db
from vero.api.extensions import require_owner
from vero.api.schemas import In
from vero.integrations import google
from vero.mcp import oauth
from vero.models import (
    ConnectedAccount,
    McpCredential,
    SyncSource,
    TelegramLink,
    ToolPolicy,
    User,
)
from vero.security.crypto import DecryptionError
from vero.services import connectors
from vero.services.audit import audit

router = APIRouter(prefix="/api/security", tags=["security"])

ToolName = Path(pattern=r"^[A-Za-z0-9_.:-]{1,128}$")


class ToolPolicyOut(BaseModel):
    tool: str
    description: str
    risk: str
    action: str
    protected: bool  # send / delete / pay / book: always asks, can't be allowed
    effect: str | None  # the owner's choice: ask | deny | allow, or None (default)


class ToolPolicyIn(In):
    effect: Literal["ask", "deny", "allow", "default"]


def _catalog(request: Request, role: str) -> dict[str, ToolSpec]:
    tools: dict[str, ToolSpec] = {t.name: t for t in ALL_TOOLS}
    for t in (PYTHON_RUN, EMAIL_SEARCH, EMAIL_READ, EMAIL_DRAFT, EMAIL_SEND):
        tools[t.name] = t
    tools[CALENDAR_LIST.name] = CALENDAR_LIST
    tools[CALENDAR_CREATE.name] = CALENDAR_CREATE
    tools.update(operator_tools(request.app.state.settings))
    tools.update(request.app.state.mcp.specs_for(role))
    return tools


@router.get("/tool-policy", response_model=list[ToolPolicyOut])
def get_tool_policy(
    request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> list[ToolPolicyOut]:
    chosen = {p.tool: p.effect for p in db.scalars(select(ToolPolicy))}
    out = [
        ToolPolicyOut(
            tool=t.name,
            description=t.description,
            risk=t.risk,
            action=policy.classify(t),
            protected=policy.is_protected(t),
            effect=chosen.get(t.name),
        )
        for t in _catalog(request, user.role).values()
    ]
    return sorted(out, key=lambda x: (not x.protected, x.tool))


@router.put("/tool-policy/{tool}", response_model=ToolPolicyOut)
def set_tool_policy(
    request: Request,
    body: ToolPolicyIn,
    tool: str = ToolName,
    owner: User = Depends(require_owner),
    db: Session = Depends(get_db),
) -> ToolPolicyOut:
    spec = _catalog(request, owner.role).get(tool)
    if spec is None:
        raise HTTPException(404, "Unknown tool")
    row = db.get(ToolPolicy, tool)
    before = row.effect if row is not None else None
    if body.effect == "default":
        if row is not None:
            db.delete(row)
        effect = None
    else:
        problem = policy.check_owner_choice(spec, tool, body.effect)
        if problem:
            raise HTTPException(400, problem)
        if row is None:
            row = ToolPolicy(tool=tool, effect=body.effect, updated_by=owner.id)
            db.add(row)
        else:
            row.effect, row.updated_by = body.effect, owner.id
        effect = body.effect
    audit(db, owner.id, "policy.changed", tool=tool, before=before, after=effect)
    db.commit()
    return ToolPolicyOut(
        tool=tool,
        description=spec.description,
        risk=spec.risk,
        action=policy.classify(spec),
        protected=policy.is_protected(spec),
        effect=effect,
    )


# -- connections -------------------------------------------------------------------------
class ConnectionOut(BaseModel):
    kind: str
    id: str
    name: str
    scopes: list[str]
    created_at: datetime | None
    last_used_at: datetime | None
    expires_at: datetime | None
    status: str
    owner_only: bool


def _mcp_scopes(request: Request, db: Session) -> dict[str, str]:
    box = request.app.state.secret_box
    out: dict[str, str] = {}
    for cred in db.scalars(select(McpCredential)):
        try:
            data = json.loads(box.decrypt(cred.tokens or ""))
        except (DecryptionError, ValueError):
            continue
        if isinstance(data, dict) and isinstance(data.get("scope"), str):
            out[cred.server] = data["scope"]
    return out


@router.get("/connections", response_model=list[ConnectionOut])
def list_connections(
    request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> list[ConnectionOut]:
    owner = user.role == "owner"
    rows = connectors.list_for(
        db,
        request.app.state.settings,
        user.id,
        owner=owner,
        mcp_scopes=_mcp_scopes(request, db) if owner else {},
    )
    return [ConnectionOut(**asdict(r)) for r in rows]


@router.delete("/connections/{kind}/{cid}", status_code=204)
async def revoke_connection(
    request: Request,
    kind: Literal["google", "notion", "telegram", "mcp"],
    cid: str = Path(pattern=r"^[A-Za-z0-9_.-]{1,64}$"),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> None:
    """Stop a credential working now. Only your own; connection sign-ins: the owner."""
    detail: dict[str, object] = {"kind": kind, "connection": cid}
    if kind == "google":
        acc = db.get(ConnectedAccount, cid)
        if acc is None or acc.user_id != user.id:
            raise HTTPException(404, "No such connection")
        detail["revoked_at_google"] = await google.disconnect(
            db,
            request.app.state.secret_box,
            user.id,
            transport=getattr(request.app.state, "google_transport", None),
        )
    elif kind == "notion":
        src = db.get(SyncSource, cid)
        if src is None or src.user_id != user.id or src.kind != "notion":
            raise HTTPException(404, "No such connection")
        # The token is gone; the read-only copy stays in its knowledge base.
        src.secret, src.enabled, src.next_sync_at = None, False, None
        src.last_status, src.last_error = "error", "The Notion token was revoked."
    elif kind == "telegram":
        link = db.get(TelegramLink, cid)
        if link is None or link.user_id != user.id:
            raise HTTPException(404, "No such connection")
        db.delete(link)
    else:
        if user.role != "owner":
            raise HTTPException(403, "Only the owner can manage connections")
        if db.get(McpCredential, cid) is None:
            raise HTTPException(404, "No such connection")
        db.commit()
        if not await request.app.state.mcp.sign_out(user.id, cid):
            # Not (or no longer) a configured connection: just forget its tokens.
            await asyncio.to_thread(oauth.forget, request.app.state.db, cid)
    audit(db, user.id, "connector.revoked", **detail)
    db.commit()
