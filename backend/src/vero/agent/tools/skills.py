"""skill_use: read the instructions of one of the user's skills."""

from __future__ import annotations

from pydantic import Field

from vero.agent.tools.base import ToolArgs, ToolContext, ToolError, ToolSpec
from vero.services.skills import NAME_PATTERN, find_skill


class SkillUseArgs(ToolArgs):
    name: str = Field(pattern=NAME_PATTERN, description="The skill's name, as listed.")


async def _use(ctx: ToolContext, args: SkillUseArgs) -> str:
    with ctx.db.session() as db:
        skill = find_skill(db, ctx.user_id, ctx.settings, args.name)
    if skill is None:
        raise ToolError(f"There is no skill called {args.name}.")
    return f"Instructions of the skill '{skill.name}':\n\n{skill.instructions}"


SKILL_USE = ToolSpec(
    name="skill_use",
    description=(
        "Read the full instructions of one of the user's saved skills (listed in the "
        "system prompt under Skills). Use it when the request matches a skill."
    ),
    args=SkillUseArgs,
    risk="safe",
    handler=_use,
    # Written by the user or the server operator, never by a model or a web page.
    untrusted_output=False,
)
