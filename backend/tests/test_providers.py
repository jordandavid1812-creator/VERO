from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock
from claude_agent_sdk.types import StreamEvent

from vero.config import OpenAICompatEndpoint
from vero.providers.base import ChatRequest, ChatTurn, TextDelta, TurnDone, TurnError
from vero.providers.claude import ClaudeProvider
from vero.providers.openai_compat import OpenAICompatProvider

# -- Claude (Agent SDK) -------------------------------------------------------------------


class FakeSDKClient:
    """Stands in for ClaudeSDKClient; replays real SDK message objects."""

    def __init__(self, options: Any, messages: list[Any]) -> None:
        self.options = options
        self.messages = messages
        self.prompts: list[str] = []

    async def __aenter__(self) -> FakeSDKClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def query(self, prompt: str) -> None:
        self.prompts.append(prompt)

    async def receive_response(self) -> AsyncIterator[Any]:
        for m in self.messages:
            yield m


def delta(text: str, parent: str | None = None) -> StreamEvent:
    return StreamEvent(
        uuid="u",
        session_id="s",
        parent_tool_use_id=parent,
        event={
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "text_delta", "text": text},
        },
    )


def result(**kw: Any) -> ResultMessage:
    base: dict[str, Any] = dict(
        subtype="success",
        duration_ms=10,
        duration_api_ms=8,
        is_error=False,
        num_turns=1,
        session_id="sess-123",
        total_cost_usd=0.0123,
        usage={"output_tokens": 5},
        result="Hi there",
    )
    base.update(kw)
    return ResultMessage(**base)


def make_provider(
    tmp_path: Path, messages: list[Any]
) -> tuple[ClaudeProvider, list[FakeSDKClient]]:
    made: list[FakeSDKClient] = []

    def factory(options: Any) -> FakeSDKClient:
        c = FakeSDKClient(options, messages)
        made.append(c)
        return c

    p = ClaudeProvider(
        ["claude-opus-5-5"],
        tmp_path / "home",
        tmp_path / "cwd",
        api_key="sk-ant-test-key-000000000000",
        client_factory=factory,
    )
    return p, made


def req(**kw: Any) -> ChatRequest:
    base: dict[str, Any] = dict(
        model="claude-opus-5-5", system_prompt=None, history=[], user_message="hello"
    )
    base.update(kw)
    return ChatRequest(**base)


async def collect(gen: AsyncIterator[Any]) -> list[Any]:
    return [e async for e in gen]


def test_claude_options_are_isolated(tmp_path: Path) -> None:
    p, _ = make_provider(tmp_path, [])
    o = p.build_options(
        model="claude-opus-5-5",
        system_prompt="sys",
        max_turns=3,
        max_budget_usd=0.25,
        resume=None,
        partial=True,
    )
    # No user/project settings (hooks, MCP, permissions) may leak into Vero's agent.
    assert o.setting_sources == []
    assert o.tools == [] and o.allowed_tools == []
    assert o.mcp_servers == {} and o.strict_mcp_config is True
    assert o.permission_mode == "dontAsk"
    assert o.env["CLAUDE_CONFIG_DIR"] == str(tmp_path / "home")
    assert o.max_turns == 3 and o.max_budget_usd == 0.25
    assert o.include_partial_messages is True
    assert o.system_prompt == "sys"


async def test_claude_streams_deltas_and_result(tmp_path: Path) -> None:
    msgs = [
        delta("Hi "),
        delta("ignored", parent="toolu_1"),
        delta("there"),
        AssistantMessage(content=[TextBlock(text="Hi there")], model="claude-opus-5-5"),
        result(),
    ]
    p, made = make_provider(tmp_path, msgs)
    events = await collect(p.stream(req()))
    assert events[:2] == [TextDelta("Hi "), TextDelta("there")]
    done = events[-1]
    assert isinstance(done, TurnDone)
    assert done.text == "Hi there" and done.cost_usd == 0.0123 and done.session_id == "sess-123"
    assert made[0].prompts == ["hello"]


async def test_claude_falls_back_to_final_text_without_partials(tmp_path: Path) -> None:
    msgs = [AssistantMessage(content=[TextBlock(text="Whole reply")], model="m"), result()]
    p, _ = make_provider(tmp_path, msgs)
    events = await collect(p.stream(req()))
    assert events[0] == TextDelta("Whole reply")
    assert isinstance(events[-1], TurnDone) and events[-1].text == "Whole reply"


async def test_claude_budget_cap_reported(tmp_path: Path) -> None:
    p, _ = make_provider(tmp_path, [result(is_error=True, subtype="error_max_budget_usd")])
    events = await collect(p.stream(req()))
    assert events == [TurnError("Stopped: this run hit the configured cost budget.")]


async def test_claude_history_inlined_only_without_resume(tmp_path: Path) -> None:
    hist = [ChatTurn("user", "earlier q"), ChatTurn("assistant", "earlier a")]
    p, made = make_provider(tmp_path, [result()])
    await collect(p.stream(req(history=hist)))
    assert "<earlier_conversation>" in made[0].prompts[0]
    assert "earlier q" in made[0].prompts[0]

    p, made = make_provider(tmp_path, [result()])
    await collect(p.stream(req(history=hist, resume_session_id="sess-1")))
    assert made[0].prompts == ["hello"]
    assert made[0].options.resume == "sess-1"


async def test_claude_exception_is_safe_message(tmp_path: Path) -> None:
    def boom(options: Any) -> Any:
        raise RuntimeError("leaky sk-ant-api03-SECRETSECRETSECRET details")

    p = ClaudeProvider(["m"], tmp_path / "h", tmp_path / "c", None, client_factory=boom)
    events = await collect(p.stream(req()))
    assert len(events) == 1 and isinstance(events[0], TurnError)
    assert "sk-ant" not in events[0].message


async def test_claude_complete_returns_result(tmp_path: Path) -> None:
    p, made = make_provider(tmp_path, [result(result="Trip Planning")])
    out = await p.complete("claude-opus-5-5", "title sys", "User: x")
    assert out.text == "Trip Planning" and out.cost_usd == 0.0123
    assert made[0].options.max_turns == 1 and made[0].options.include_partial_messages is False


# -- OpenAI-compatible --------------------------------------------------------------------


def sse_body(chunks: list[str]) -> bytes:
    lines = [f"data: {json.dumps({'choices': [{'delta': {'content': c}}]})}\n\n" for c in chunks]
    return ("".join(lines) + "data: [DONE]\n\n").encode()


async def test_openai_compat_streams(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200, content=sse_body(["Hel", "lo"]), headers={"content-type": "text/event-stream"}
        )

    monkeypatch.setenv("TEST_COMPAT_KEY", "sk-or-abc")
    ep = OpenAICompatEndpoint(
        name="local",
        base_url="http://ollama:11434/v1",
        models=["llama3"],
        api_key_env="TEST_COMPAT_KEY",
    )
    p = OpenAICompatProvider(ep, transport=httpx.MockTransport(handler))
    events = await collect(
        p.stream(req(model="llama3", history=[ChatTurn("user", "q0"), ChatTurn("assistant", "a0")]))
    )
    assert events == [TextDelta("Hel"), TextDelta("lo"), TurnDone(text="Hello")]
    assert seen["url"] == "http://ollama:11434/v1/chat/completions"
    assert seen["auth"] == "Bearer sk-or-abc"
    assert [m["role"] for m in seen["body"]["messages"]] == ["system", "user", "assistant", "user"]
    assert p.models()[0].id == "local:llama3"


async def test_openai_compat_http_error() -> None:
    ep = OpenAICompatEndpoint(name="local", base_url="http://x/v1", models=["m"])
    p = OpenAICompatProvider(
        ep, transport=httpx.MockTransport(lambda r: httpx.Response(500, text="boom"))
    )
    events = await collect(p.stream(req(model="m")))
    assert events == [TurnError("local returned HTTP 500.")]


def test_strip_cli_metadata_for_display() -> None:
    from vero.providers.claude import strip_cli_metadata

    raw = (
        "  <tools-used-before-summary>mcp__vero__todo_list</tools-used-before-summary>\n  \n"
        "[Subagent hand-back] The text below is the final report of the helper.\n"
        "You have no to-dos.\nagentId: abc123\n"
    )
    assert strip_cli_metadata(raw) == "You have no to-dos."
    assert strip_cli_metadata("plain result") == "plain result"
