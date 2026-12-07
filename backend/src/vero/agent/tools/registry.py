"""Which tools the operator has made available, and which a chat may use."""

from __future__ import annotations

from collections.abc import Iterable

from vero.agent.tools.base import ToolSpec
from vero.agent.tools.calculator import CALCULATOR
from vero.agent.tools.files import FILE_TOOLS
from vero.agent.tools.knowledge import KNOWLEDGE_SEARCH
from vero.agent.tools.notes import NOTE_TOOLS, TODO_TOOLS
from vero.agent.tools.shell import SHELL_RUN, docker_available
from vero.agent.tools.web import WEB_FETCH, WEB_SEARCH, search_backend
from vero.config import Settings

ALL_TOOLS: list[ToolSpec] = [
    CALCULATOR, *NOTE_TOOLS, *TODO_TOOLS, KNOWLEDGE_SEARCH, WEB_SEARCH, WEB_FETCH, *FILE_TOOLS,
    SHELL_RUN,
]  # fmt: skip


def operator_tools(settings: Settings) -> dict[str, ToolSpec]:
    """Tools this server offers at all (config decides; users cannot add to this)."""
    tools = [CALCULATOR, *NOTE_TOOLS, *TODO_TOOLS, KNOWLEDGE_SEARCH, WEB_FETCH]
    if search_backend(settings) is not None:
        tools.append(WEB_SEARCH)
    if settings.enable_file_tools:
        tools.extend(FILE_TOOLS)
    if settings.enable_shell_tool and docker_available():
        tools.append(SHELL_RUN)
    return {t.name: t for t in tools}


def tools_for_chat(settings: Settings, preset_tools: Iterable[str] | None) -> dict[str, ToolSpec]:
    """A preset with a tool list narrows the set; it can never add a tool the operator
    has not enabled."""
    offered = operator_tools(settings)
    wanted = [t for t in (preset_tools or []) if t]
    if not wanted:
        return offered
    return {n: offered[n] for n in wanted if n in offered}
