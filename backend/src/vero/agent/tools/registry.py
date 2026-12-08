"""Which tools the operator has made available, and which a chat may use."""

from __future__ import annotations

from collections.abc import Iterable

from vero.agent.tools.artifacts import ARTIFACT_TOOL_NAMES, ARTIFACT_TOOLS
from vero.agent.tools.base import ToolSpec
from vero.agent.tools.calculator import CALCULATOR
from vero.agent.tools.code import PYTHON_RUN
from vero.agent.tools.files import FILE_TOOLS
from vero.agent.tools.graph import GRAPH_TOOLS
from vero.agent.tools.knowledge import KNOWLEDGE_SEARCH
from vero.agent.tools.memory import MEMORY_TOOLS
from vero.agent.tools.notes import NOTE_TOOLS, TODO_TOOLS
from vero.agent.tools.shell import SHELL_RUN, docker_available
from vero.agent.tools.skills import SKILL_USE
from vero.agent.tools.web import WEB_FETCH, WEB_SEARCH, search_backend
from vero.config import Settings

ALL_TOOLS: list[ToolSpec] = [
    CALCULATOR, *NOTE_TOOLS, *TODO_TOOLS, KNOWLEDGE_SEARCH, *MEMORY_TOOLS, *GRAPH_TOOLS, WEB_SEARCH,
    WEB_FETCH, *FILE_TOOLS, SHELL_RUN, SKILL_USE, *ARTIFACT_TOOLS,
]  # fmt: skip
# Memory and the knowledge graph are switched together (the person's Memory setting,
# temporary chats).
MEMORY_TOOL_NAMES = frozenset(t.name for t in [*MEMORY_TOOLS, *GRAPH_TOOLS])


def operator_tools(settings: Settings) -> dict[str, ToolSpec]:
    """Tools this server offers at all (config decides; users cannot add to this)."""
    tools = [CALCULATOR, *NOTE_TOOLS, *TODO_TOOLS, KNOWLEDGE_SEARCH, WEB_FETCH]
    if settings.enable_memory:
        tools.extend(MEMORY_TOOLS)
        tools.extend(GRAPH_TOOLS)
    if settings.enable_artifacts:
        tools.extend(ARTIFACT_TOOLS)
    if search_backend(settings) is not None:
        tools.append(WEB_SEARCH)
    if settings.enable_file_tools:
        tools.extend(FILE_TOOLS)
    if settings.enable_shell_tool and docker_available():
        tools.append(SHELL_RUN)
    if settings.enable_code_runner and docker_available():
        tools.append(PYTHON_RUN)
    return {t.name: t for t in tools}


def tools_for_chat(
    settings: Settings,
    preset_tools: Iterable[str] | None,
    extra: dict[str, ToolSpec] | None = None,
) -> dict[str, ToolSpec]:
    """A preset with a tool list narrows the set; it can never add a tool the operator
    has not enabled. `extra`: tools from approved MCP connections this user may use."""
    offered = {**operator_tools(settings), **(extra or {})}
    wanted = [t for t in (preset_tools or []) if t]
    if not wanted:
        return offered
    chosen = {n: offered[n] for n in wanted if n in offered}
    # Memory is a per-user switch, not a per-preset tool: keep it whenever it is on.
    # Same for artifacts: they are how longer answers are shown, not a capability.
    chosen.update(
        {n: t for n, t in offered.items() if n in MEMORY_TOOL_NAMES | ARTIFACT_TOOL_NAMES}
    )
    return chosen
