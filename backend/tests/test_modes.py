"""Thinking modes: Quick / Think / Deep pick the model, thinking and cost cap of a turn."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from claude_agent_sdk import AssistantMessage, TextBlock, ThinkingBlock
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.test_chat import fake, new_chat, send
from tests.test_providers import FakeSDKClient, collect, make_provider, req, result
from vero.providers.base import ModelInfo, Reasoning
from vero.services.modes import pick_model, turn_mode

MODELS = [
    ModelInfo("claude:claude-opus-5-5", "claude", "claude-opus-5-5", "Opus"),
    ModelInfo("claude:claude-sonnet-5-5", "claude", "claude-sonnet-5-5", "Sonnet"),
    ModelInfo("claude:claude-haiku-5-5", "claude", "claude-haiku-5-5", "Haiku"),
    ModelInfo("fake:echo", "fake", "echo", "Echo"),
]


def test_each_mode_picks_its_model() -> None:
    sonnet = "claude:claude-sonnet-5-5"
    assert pick_model("quick", sonnet, MODELS) == "claude:claude-haiku-5-5"
    assert pick_model("think", sonnet, MODELS) == sonnet
    assert pick_model("deep", sonnet, MODELS) == "claude:claude-opus-5-5"
    # Other providers keep the model the person picked.
    for mode in ("quick", "think", "deep"):
        assert pick_model(mode, "fake:echo", MODELS) == "fake:echo"  # type: ignore[arg-type]
    # Only one Claude model configured: every mode uses it.
    only = [MODELS[1]]
    assert pick_model("deep", sonnet, only) == pick_model("quick", sonnet, only) == sonnet


def test_each_mode_sets_thinking_effort_and_budget() -> None:
    def tm(mode: str, show: bool = True) -> Any:
        return turn_mode(
            mode,
            "claude:claude-sonnet-5-5",
            MODELS,
            max_budget_usd=0.5,
            deep_max_budget_usd=1.5,
            show_reasoning=show,
        )

    q, t, d = tm("quick"), tm("think"), tm("deep")
    assert q.thinking == {"type": "disabled"} and q.effort == "low" and not q.self_check
    assert t.thinking == {"type": "adaptive", "display": "summarized"} and t.effort == "medium"
    assert d.thinking == {"type": "adaptive", "display": "summarized"} and d.effort == "high"
    assert (q.max_budget_usd, t.max_budget_usd, d.max_budget_usd) == (0.5, 0.5, 1.5)
    assert d.self_check and not t.self_check
    # Not wanting the summary means it isn't asked for at all.
    assert tm("deep", show=False).thinking == {"type": "adaptive", "display": "omitted"}
    assert tm("nonsense").mode == "think"


def test_claude_gets_thinking_options(tmp_path: Path) -> None:
    p, _ = make_provider(tmp_path, [])
    o = p.build_options(
        model="claude-opus-5-5",
        system_prompt="s",
        max_turns=2,
        max_budget_usd=1.0,
        resume=None,
        partial=True,
        thinking={"type": "adaptive", "display": "summarized"},
        effort="high",
    )
    assert o.thinking == {"type": "adaptive", "display": "summarized"} and o.effort == "high"
    plain = p.build_options(
        model="m", system_prompt="s", max_turns=1, max_budget_usd=None, resume=None, partial=False
    )
    assert plain.thinking is None and plain.effort is None


async def test_claude_reasoning_summary_becomes_an_event(tmp_path: Path) -> None:
    msgs = [
        AssistantMessage(
            content=[ThinkingBlock("Weighed two options.", "sig"), TextBlock("Answer")],
            model="claude-opus-5-5",
        ),
        result(result="Answer"),
    ]
    p, _ = make_provider(tmp_path, msgs)
    events = await collect(p.stream(req()))
    assert Reasoning("Weighed two options.") in events
    # A helper's (subagent's) thinking is not the reply's reasoning.
    sub = AssistantMessage(
        content=[ThinkingBlock("helper thoughts", "sig")],
        model="m",
        parent_tool_use_id="tool-1",
    )
    p2, _ = make_provider(tmp_path, [sub, result()])
    assert not [e for e in await collect(p2.stream(req())) if isinstance(e, Reasoning)]


def test_chat_mode_reaches_the_model_and_reasoning_is_kept(app: FastAPI, owner: TestClient) -> None:
    f = fake(app)
    cid = new_chat(owner, model="fake:echo")
    assert owner.get(f"/api/chats/{cid}").json()["mode"] == "think"  # the default
    events = send(owner, cid, "plan my week")
    assert f.requests[-1].thinking == {"type": "adaptive", "display": "summarized"}
    assert f.requests[-1].effort == "medium"
    assert ("reasoning", {"text": "Considered: plan my week"}) in events
    reply = owner.get(f"/api/chats/{cid}").json()["messages"][-1]
    assert reply["mode"] == "think" and reply["reasoning"] == "Considered: plan my week"

    assert owner.patch(f"/api/chats/{cid}", json={"mode": "deep"}).status_code == 200
    send(owner, cid, "again")
    assert f.requests[-1].effort == "high"
    assert f.requests[-1].max_budget_usd == app.state.settings.deep_max_budget_usd
    assert owner.patch(f"/api/chats/{cid}", json={"mode": "quick"}).json()["mode"] == "quick"
    events = send(owner, cid, "fast one")
    assert f.requests[-1].thinking == {"type": "disabled"}
    assert not [e for e in events if e[0] == "reasoning"]
    assert owner.patch(f"/api/chats/{cid}", json={"mode": "turbo"}).status_code == 422

    # Turning the summary off: not asked for, not shown, not kept.
    owner.put("/api/settings/chat.show_reasoning", json={"value": False})
    owner.patch(f"/api/chats/{cid}", json={"mode": "think"})
    events = send(owner, cid, "private")
    assert f.requests[-1].thinking == {"type": "adaptive", "display": "omitted"}
    assert not [e for e in events if e[0] == "reasoning"]
    assert owner.get(f"/api/chats/{cid}").json()["messages"][-1]["reasoning"] is None

    # Your own export carries each chat's mode and each reply's reasoning summary.
    data = owner.post("/api/account/export").json()
    conv = next(c for c in data["conversations"] if c["id"] == cid)
    assert conv["mode"] == "think"
    assert "Considered: plan my week" in [m["reasoning"] for m in conv["messages"]]


def test_new_chats_take_the_preset_or_personal_default(owner: TestClient) -> None:
    owner.put("/api/settings/chat.default_mode", json={"value": "quick"})
    cid = new_chat(owner, model="fake:echo")
    assert owner.get(f"/api/chats/{cid}").json()["mode"] == "quick"
    preset = owner.post("/api/presets", json={"name": "Thinker", "mode": "deep"}).json()
    assert preset["mode"] == "deep"
    cid = new_chat(owner, model="fake:echo", preset_id=preset["id"])
    assert owner.get(f"/api/chats/{cid}").json()["mode"] == "deep"
    cid = new_chat(owner, model="fake:echo", preset_id=preset["id"], mode="think")
    assert owner.get(f"/api/chats/{cid}").json()["mode"] == "think"  # asked for explicitly


def test_deep_mode_moves_a_claude_chat_to_the_strongest_model(
    app: FastAPI, owner: TestClient
) -> None:
    claude, _ = app.state.registry.resolve("claude:claude-sonnet-5-5")
    made: list[FakeSDKClient] = []

    def factory(options: Any) -> FakeSDKClient:
        c = FakeSDKClient(options, [result(result="ok")])
        made.append(c)
        return c

    claude._client_factory = factory
    cid = new_chat(owner, model="claude:claude-sonnet-5-5", mode="deep")
    events = send(owner, cid, "hard question")
    assert events[0][1]["model"] == "claude:claude-opus-5-5" and events[0][1]["mode"] == "deep"
    main = made[0].options
    assert main.model == "claude-opus-5-5" and main.effort == "high"
    owner.patch(f"/api/chats/{cid}", json={"mode": "quick"})
    send(owner, cid, "easy one")
    quick = next(c.options for c in made if c.options.effort == "low")
    assert quick.model == "claude-haiku-5-5" and quick.thinking == {"type": "disabled"}
    detail = owner.get(f"/api/chats/{cid}").json()
    assert detail["model"] == "claude:claude-sonnet-5-5"  # the person's pick is kept
    assert detail["messages"][-1]["model"] == "claude:claude-haiku-5-5"
