"""Hook registry: code-registered callbacks around the agent loop.

Events: PreToolUse (may return allow/deny/ask or None), PostToolUse (may rewrite the
tool output), UserPromptSubmit (may block a prompt by raising HookBlocked), Stop.
Hooks are registered in code, or by the server operator in hooks.json (see
hook_config.py; those can only refuse, ask or redact). Nothing a model, a web page or a
user setting can add one.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any, Literal

from vero.agent.permissions import Effect
from vero.security.redact import redact

log = logging.getLogger("vero.hooks")

HookEvent = Literal["PreToolUse", "PostToolUse", "UserPromptSubmit", "Stop"]
PreToolHook = Callable[[str, dict[str, Any]], Awaitable[Effect | None]]
PostToolHook = Callable[[str, dict[str, Any], str], Awaitable[str]]
PromptHook = Callable[[str], Awaitable[None]]
StopHook = Callable[[dict[str, Any]], Awaitable[None]]


class HookBlocked(Exception):
    """Raised by a UserPromptSubmit hook to refuse a prompt (message shown to the user)."""


class HookRegistry:
    def __init__(self) -> None:
        self.pre_tool: list[PreToolHook] = []
        self.post_tool: list[PostToolHook] = []
        self.prompt: list[PromptHook] = []
        self.stop: list[StopHook] = []

    async def run_pre_tool(self, tool: str, args: dict[str, Any]) -> list[Effect | None]:
        out: list[Effect | None] = []
        for h in self.pre_tool:
            try:
                out.append(await h(tool, args))
            except Exception:
                # A failing hook must not open a hole: treat it as "deny".
                log.exception("PreToolUse hook failed; denying")
                out.append("deny")
        return out

    async def run_post_tool(self, tool: str, args: dict[str, Any], output: str) -> str:
        for h in self.post_tool:
            output = await h(tool, args, output)
        return output

    async def run_prompt(self, text: str) -> None:
        for h in self.prompt:
            await h(text)

    async def run_stop(self, info: dict[str, Any]) -> None:
        for h in self.stop:
            try:
                await h(info)
            except Exception:
                log.exception("Stop hook failed")


async def redact_secrets_hook(tool: str, args: dict[str, Any], output: str) -> str:
    """Built-in PostToolUse hook: strip API keys and tokens from tool output."""
    return redact(output)


def default_hooks() -> HookRegistry:
    reg = HookRegistry()
    reg.post_tool.append(redact_secrets_hook)
    return reg
