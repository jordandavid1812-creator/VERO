"""Claude via the Claude Agent SDK (ClaudeSDKClient).

Isolation is the point of most options here. By default the SDK's CLI loads the
user's and project's Claude settings (hooks, MCP servers, permissions) and offers
its built-in file/shell tools. Vero turns all of that off explicitly:

* setting_sources=[]       -> no user/project/local settings are loaded
* strict_mcp_config=True   -> only MCP servers Vero passes are used (none in M1)
* tools=[]                 -> no built-in tools (Bash, Read, Edit, ...)
* CLAUDE_CONFIG_DIR        -> a private dir under data/, never the host's ~/.claude
* permission_mode="dontAsk"-> anything not pre-approved is denied, never prompted
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

from vero.providers.base import (
    ChatRequest,
    Completion,
    ModelInfo,
    ProviderEvent,
    StorageScope,
    TextDelta,
    TurnDone,
    TurnError,
    render_history_block,
)
from vero.security.redact import redact
from vero.services.transcripts import scoped_dirs

log = logging.getLogger("vero.providers.claude")

DEFAULT_SYSTEM_PROMPT = (
    "You are Vero, a helpful personal assistant. Answer clearly and concisely. "
    "Use Markdown for structure and fenced code blocks for code."
)

_LABELS = {
    "claude-opus-5-5": "Claude Opus 5.5",
    "claude-sonnet-5-5": "Claude Sonnet 5.5",
    "claude-haiku-5-5": "Claude Haiku 5.5",
}

# Budget caps and run errors the SDK reports in ResultMessage.subtype.
_RESULT_ERRORS = {
    "error_max_budget_usd": "Stopped: this run hit the configured cost budget.",
    "error_max_turns": "Stopped: this run hit the configured turn limit.",
}


class ClaudeProvider:
    name = "claude"

    def __init__(
        self,
        models: list[str],
        claude_home: Path,
        cwd: Path,
        api_key: str | None,
        client_factory: Callable[[Any], Any] | None = None,
    ) -> None:
        self._models = models
        self._claude_home = claude_home
        self._cwd = cwd
        self._api_key = api_key
        self._client_factory = client_factory

    def models(self) -> list[ModelInfo]:
        return [
            ModelInfo(id=f"claude:{m}", provider="claude", model=m, label=_LABELS.get(m, m))
            for m in self._models
        ]

    # -- options -----------------------------------------------------------------
    def build_options(
        self,
        *,
        model: str,
        system_prompt: str,
        max_turns: int,
        max_budget_usd: float | None,
        resume: str | None,
        partial: bool,
        scope: StorageScope | None = None,
    ) -> Any:
        from claude_agent_sdk import ClaudeAgentOptions

        # Per-user config dir and per-conversation cwd: the CLI files each transcript
        # under <config>/projects/<cwd>, so a chat's or user's transcripts can be erased.
        home, cwd = scoped_dirs(self._claude_home, self._cwd, scope)
        home.mkdir(parents=True, exist_ok=True)
        cwd.mkdir(parents=True, exist_ok=True)
        env = {"CLAUDE_CONFIG_DIR": str(home)}
        if self._api_key:
            env["ANTHROPIC_API_KEY"] = self._api_key
        return ClaudeAgentOptions(
            model=model,
            system_prompt=system_prompt,
            tools=[],
            allowed_tools=[],
            mcp_servers={},
            strict_mcp_config=True,
            setting_sources=[],
            permission_mode="dontAsk",
            max_turns=max_turns,
            max_budget_usd=max_budget_usd,
            include_partial_messages=partial,
            resume=resume,
            cwd=str(cwd),
            env=env,
            client_app="vero/0.1.0",
            stderr=lambda line: log.debug("claude-cli: %s", redact(line)),
        )

    def _client(self, options: Any) -> Any:
        if self._client_factory is not None:
            return self._client_factory(options)
        from claude_agent_sdk import ClaudeSDKClient

        return ClaudeSDKClient(options=options)

    # -- streaming chat ------------------------------------------------------------
    async def stream(self, request: ChatRequest) -> AsyncIterator[ProviderEvent]:
        prompt = request.user_message
        if request.history and not request.resume_session_id:
            prompt = f"{render_history_block(request.history)}\n\n{request.user_message}"
        options = self.build_options(
            model=request.model,
            system_prompt=request.system_prompt or DEFAULT_SYSTEM_PROMPT,
            max_turns=request.max_turns,
            max_budget_usd=request.max_budget_usd,
            resume=request.resume_session_id,
            partial=True,
            scope=request.scope,
        )
        streamed: list[str] = []
        final_blocks: list[str] = []
        try:
            async with self._client(options) as client:
                await client.query(prompt)
                async for msg in client.receive_response():
                    kind = type(msg).__name__
                    if kind == "StreamEvent":
                        if getattr(msg, "parent_tool_use_id", None) is not None:
                            continue
                        text = _text_delta(msg.event)
                        if text:
                            streamed.append(text)
                            yield TextDelta(text)
                    elif kind == "AssistantMessage":
                        if getattr(msg, "parent_tool_use_id", None) is not None:
                            continue
                        if getattr(msg, "error", None):
                            yield TurnError(_assistant_error_text(msg.error))
                            return
                        for block in msg.content:
                            if type(block).__name__ == "TextBlock":
                                final_blocks.append(block.text)
                    elif kind == "ResultMessage":
                        text = "".join(streamed) or "".join(final_blocks)
                        if not streamed and text:
                            yield TextDelta(text)  # partial streaming produced nothing
                        if msg.is_error:
                            reason = _RESULT_ERRORS.get(msg.subtype, "The model run failed.")
                            if msg.subtype not in _RESULT_ERRORS:
                                log.warning(
                                    "claude run error subtype=%s errors=%s",
                                    msg.subtype,
                                    redact(str(getattr(msg, "errors", None))),
                                )
                            yield TurnError(reason)
                            return
                        yield TurnDone(
                            text=text,
                            cost_usd=msg.total_cost_usd,
                            session_id=msg.session_id,
                            usage=dict(msg.usage or {}),
                        )
                        return
        except Exception as exc:
            log.warning("claude stream failed: %s", redact(repr(exc)))
            yield TurnError(_exception_text(exc))
            return
        yield TurnError("The model ended without a result.")

    async def complete(
        self, model: str, system_prompt: str, prompt: str, scope: StorageScope | None = None
    ) -> Completion:
        options = self.build_options(
            model=model,
            system_prompt=system_prompt,
            max_turns=1,
            max_budget_usd=None,
            resume=None,
            partial=False,
            scope=scope,
        )
        async with self._client(options) as client:
            await client.query(prompt)
            async for msg in client.receive_response():
                if type(msg).__name__ == "ResultMessage":
                    if msg.is_error:
                        raise RuntimeError(f"completion failed: {msg.subtype}")
                    return Completion(text=msg.result or "", cost_usd=msg.total_cost_usd)
        raise RuntimeError("completion ended without a result")


def _text_delta(event: dict[str, Any]) -> str:
    if event.get("type") != "content_block_delta":
        return ""
    delta = event.get("delta") or {}
    if delta.get("type") == "text_delta":
        return str(delta.get("text") or "")
    return ""


def _assistant_error_text(error: Any) -> str:
    code = str(error)
    if "authentication" in code:
        return "Claude rejected the API key. Check ANTHROPIC_API_KEY."
    if "rate_limit" in code:
        return "Claude is rate limiting requests. Try again shortly."
    if "billing" in code:
        return "Claude reported a billing problem on this API key."
    return "Claude returned an error."


def _exception_text(exc: Exception) -> str:
    name = type(exc).__name__
    if name == "CLINotFoundError":
        return "The Claude Agent SDK runtime is not installed on the server."
    if name in {"CLIConnectionError", "ProcessError"}:
        return "Could not run the Claude agent process. Check the server logs."
    return "The request to Claude failed."
