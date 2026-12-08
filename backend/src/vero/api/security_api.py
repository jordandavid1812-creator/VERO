"""Security settings: the approval policy for tools.

Everyone signed in can read the policy (the Tools settings show which tools always ask).
Only the owner can change it, and never so that sending, deleting, paying or booking runs
without a click (agent/policy.py). Every change is in the audit log.
"""

from __future__ import annotations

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
from vero.models import ToolPolicy, User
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
