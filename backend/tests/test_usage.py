"""Usage and cost: every model call is recorded (numbers only, never text), the dashboard
adds them up per day, feature, model and chat, the monthly budget warns and then stops or
downgrades, and Auto mode routes each message to the right mode."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.conftest import login, make_user
from tests.test_chat import fake, new_chat, send, wait_for_title
from vero.models import Message, Notification, UsageEvent, User
from vero.providers.base import (
    ChatRequest,
    Completion,
    ModelInfo,
    ProviderEvent,
    StorageScope,
    TextDelta,
    ToolStart,
    TurnDone,
    TurnError,
)
from vero.providers.fake import FakeProvider
from vero.services.router import by_rules, classify, parse_level
from vero.services.usage import BudgetExceededError, Meter, MeteredProvider, cheapest

CLAUDE = [
    ModelInfo("claude:claude-opus-5-5", "claude", "claude-opus-5-5", "Opus"),
    ModelInfo("claude:claude-sonnet-5-5", "claude", "claude-sonnet-5-5", "Sonnet"),
    ModelInfo("claude:claude-haiku-5-5", "claude", "claude-haiku-5-5", "Haiku"),
]


def _events(app: FastAPI, **where: Any) -> list[UsageEvent]:
    with app.state.db.session() as db:
        q = select(UsageEvent)
        for k, v in where.items():
            q = q.where(getattr(UsageEvent, k) == v)
        rows = list(db.scalars(q.order_by(UsageEvent.id)))
        db.expunge_all()
        return rows


def _budget(app: FastAPI, cap: float, action: str = "stop") -> None:
    app.state.meter.settings = app.state.settings.model_copy(
        update={"monthly_budget_usd": cap, "budget_action": action}
    )


def _spend(app: FastAPI, usd: float, **usage: int) -> None:
    app.state.meter.record(
        scope=None, feature="other", model="fake:echo", status="ok", cost=usd, usage=usage
    )


# -- recording ---------------------------------------------------------------------------------
def test_every_call_is_recorded_without_its_text(app: FastAPI, owner: TestClient) -> None:
    cid = new_chat(owner)
    events = send(owner, cid, "my secret plan is zebra-42")
    assert events[-1][0] == "done"
    wait_for_title(owner, cid)
    rows = _events(app)
    chat = [r for r in rows if r.feature == "chat"]
    title = [r for r in rows if r.feature == "title"]
    assert len(chat) == 1 and len(title) == 1
    r = chat[0]
    assert (r.model, r.status, r.conversation_id) == ("fake:echo", "ok", cid)
    assert r.input_tokens == 100 and r.output_tokens > 0 and r.cache_write_tokens == 300
    assert r.cost_usd == pytest.approx(0.001) and r.latency_ms >= 0 and r.tool_calls == 0
    assert r.user_id is not None
    # Numbers only: nothing the person wrote or the model said is stored.
    for row in rows:
        values = " ".join(str(getattr(row, c.name)) for c in UsageEvent.__table__.columns)
        assert "zebra" not in values and "secret" not in values and "Echo" not in values


def test_tool_calls_errors_and_stops_are_counted(app: FastAPI, owner: TestClient) -> None:
    cid = new_chat(owner, model="fake:tools")
    send(owner, cid, 'tool: calculator {"expression": "2+2"}')
    tools = _events(app, feature="chat", model="fake:tools")
    assert tools[-1].tool_calls == 1
    err = new_chat(owner, model="fake:error")
    assert send(owner, err, "hi")[-1][0] == "error"
    assert _events(app, model="fake:error")[-1].status == "error"


def test_dashboard_adds_up_per_day_feature_model_and_chat(app: FastAPI, owner: TestClient) -> None:
    a, b = new_chat(owner), new_chat(owner)
    send(owner, a, "one")
    send(owner, a, "two")
    send(owner, b, "three")
    d = owner.get("/api/usage?days=7").json()
    assert d["scope"] == "me" and d["days"] == 7 and len(d["per_day"]) == 7
    chat = next(f for f in d["per_feature"] if f["feature"] == "chat")
    assert chat["calls"] == 3 and chat["cost_usd"] == pytest.approx(0.003)
    assert chat["label"] == "Chat"
    model = next(m for m in d["per_model"] if m["model"] == "fake:echo")
    assert model["label"] == "Fake echo (test)"
    chats = {c["id"]: c for c in d["per_chat"]}
    assert chats[a]["calls"] >= 2 and chats[b]["calls"] >= 1
    assert d["per_day"][-1]["calls"] == d["totals"]["calls"] >= 3
    assert d["totals"]["input_tokens"] >= 300
    assert d["budget"]["state"] == "off"
    # A deleted chat keeps its numbers but no longer has a title or a link.
    assert owner.delete(f"/api/chats/{b}").status_code == 204
    gone = [c for c in owner.get("/api/usage").json()["per_chat"] if c["title"] == "Deleted chat"]
    assert gone and gone[0]["id"] is None


def test_people_see_their_own_numbers_admins_see_everyone(app: FastAPI, owner: TestClient) -> None:
    send(owner, new_chat(owner), "owner's message")
    make_user(app, "bob")
    bob = login(app, "bob")
    assert bob.get("/api/usage").json()["totals"]["calls"] == 0
    assert bob.get("/api/usage?scope=all").status_code == 403
    send(bob, new_chat(bob), "bob's message")
    mine = bob.get("/api/usage").json()
    chat = [f for f in mine["per_feature"] if f["feature"] == "chat"]
    assert chat[0]["calls"] == 1 and mine["can_see_all"] is False
    everyone = owner.get("/api/usage?scope=all").json()
    names = {u["name"] for u in everyone["per_user"]}
    assert {"owner", "bob"} <= names
    # The whole-server view never lists other people's chats.
    assert everyone["per_chat"] == []
    assert owner.get("/api/usage?days=0").status_code == 422


def test_cache_hit_rate_and_savings(app: FastAPI, owner: TestClient) -> None:
    app.state.meter.settings = app.state.settings.model_copy(
        update={"model_input_prices": {"echo": 10.0}}
    )
    _spend(app, 0.0, input_tokens=100, cache_read_input_tokens=900)
    d = owner.get("/api/usage?scope=all").json()
    assert d["cache"]["read_tokens"] == 900
    assert d["cache"]["hit_rate"] == pytest.approx(0.9)
    # 900 tokens read from the cache at a tenth of $10 per million: $0.0081 saved.
    assert d["cache"]["saved_usd"] == pytest.approx(0.0081)


# -- budget ------------------------------------------------------------------------------------
def test_budget_warns_at_80_percent_then_stops(app: FastAPI, owner: TestClient) -> None:
    _budget(app, 0.01)
    cid = new_chat(owner)
    _spend(app, 0.0075)
    done = send(owner, cid, "first")[-1]
    assert done[0] == "done"
    wait_for_title(owner, cid)
    # This reply took the month past 80%: the owner is told once, and the reply says so.
    with app.state.db.session() as db:
        notes = list(db.scalars(select(Notification).where(Notification.kind == "budget")))
        assert len(notes) == 1 and "% of this month's budget" in notes[0].title
    assert done[1]["budget"]["state"] == "warn"  # type: ignore[index]
    send(owner, cid, "second")
    with app.state.db.session() as db:
        assert db.scalar(select(Notification).where(Notification.kind == "budget")) is not None
        assert len(list(db.scalars(select(Notification)))) == 1  # not again for the same line

    _spend(app, 0.01)
    before = len(fake(app).requests)
    out = send(owner, cid, "third")
    assert out[-1][0] == "error"
    assert "budget" in str(out[-1][1]["message"])
    assert len(fake(app).requests) == before  # the model was never called
    assert _events(app, status="blocked")
    with app.state.db.session() as db:
        titles = [n.title for n in db.scalars(select(Notification))]
        assert any("used up" in t for t in titles)
    d = owner.get("/api/usage").json()["budget"]
    assert d["state"] == "over" and d["percent"] >= 100


def test_budget_alerts_go_to_owner_and_admins_only(app: FastAPI, owner: TestClient) -> None:
    make_user(app, "carol")
    _budget(app, 0.01)
    _spend(app, 0.02)
    with app.state.db.session() as db:
        carol = db.scalar(select(User.id).where(User.username == "carol"))
        to = {n.user_id for n in db.scalars(select(Notification))}
        assert carol not in to and len(to) == 1


class Recorder:
    """A provider that remembers what it was asked."""

    name = "claude"

    def __init__(self) -> None:
        self.requests: list[ChatRequest] = []
        self.completions: list[str] = []

    def models(self) -> list[ModelInfo]:
        return CLAUDE

    async def stream(self, request: ChatRequest) -> AsyncIterator[ProviderEvent]:
        self.requests.append(request)
        yield ToolStart("t1", "calculator", {})
        yield TextDelta("ok")
        yield TurnDone("ok", cost_usd=0.5, usage={"input_tokens": 7})

    async def complete(self, model: str, *a: Any, **k: Any) -> Completion:
        self.completions.append(model)
        return Completion("ok", 0.25, {"input_tokens": 3})


def _req(uid: str, model: str = "claude-opus-5-5") -> ChatRequest:
    return ChatRequest(
        model=model,
        system_prompt=None,
        history=[],
        user_message="x",
        scope=StorageScope(uid, "c", "task"),
        thinking={"type": "adaptive"},
        effort="high",
    )


async def _collect(it: AsyncIterator[ProviderEvent]) -> list[ProviderEvent]:
    return [ev async for ev in it]


def _user(app: FastAPI) -> str:
    make_user(app, "u")
    with app.state.db.session() as db:
        uid = db.scalar(select(User.id).where(User.username == "u"))
        assert uid is not None
        return uid


def test_over_budget_downgrades_to_the_cheapest_model(app: FastAPI) -> None:
    meter: Meter = app.state.meter
    uid = _user(app)
    _budget(app, 1.0, "downgrade")
    _spend(app, 2.0)
    inner = Recorder()
    p = MeteredProvider(inner, "claude:claude-opus-5-5", meter, CLAUDE)
    asyncio.run(_collect(p.stream(_req(uid))))
    sent = inner.requests[-1]
    assert sent.model == "claude-haiku-5-5"
    assert sent.thinking == {"type": "disabled"} and sent.effort == "low"
    asyncio.run(p.complete("claude-opus-5-5", "s", "p", StorageScope(uid, "c", "title")))
    assert inner.completions[-1] == "claude-haiku-5-5"
    rows = [r for r in _events(app) if r.feature in ("task", "title")]
    assert [r.model for r in rows] == ["claude:claude-haiku-5-5"] * 2
    assert all(r.route == "budget: moved to Haiku" for r in rows)
    assert rows[0].tool_calls == 1 and rows[0].input_tokens == 7
    # Already the cheapest: it carries on as it is.
    assert cheapest(CLAUDE, "claude:claude-haiku-5-5") is None
    assert cheapest([*CLAUDE, ModelInfo("fake:echo", "fake", "echo", "E")], "fake:echo") is None


def test_over_budget_stop_blocks_every_kind_of_call(app: FastAPI) -> None:
    meter: Meter = app.state.meter
    uid = _user(app)
    _budget(app, 1.0, "stop")
    _spend(app, 1.0)
    inner = Recorder()
    p = MeteredProvider(inner, "claude:claude-opus-5-5", meter, CLAUDE)
    out = asyncio.run(_collect(p.stream(_req(uid))))
    assert len(out) == 1 and isinstance(out[0], TurnError) and "budget" in out[0].message
    with pytest.raises(BudgetExceededError):
        asyncio.run(p.complete("claude-opus-5-5", "s", "p"))
    assert inner.requests == [] and inner.completions == []
    # Under the line again (a bigger budget): calls go through.
    _budget(app, 100.0, "stop")
    asyncio.run(_collect(p.stream(_req(uid))))
    assert inner.requests[-1].model == "claude-opus-5-5"


def test_counting_failures_never_break_a_reply(app: FastAPI, owner: TestClient) -> None:
    def boom(*a: Any, **k: Any) -> None:
        raise RuntimeError("db down")

    app.state.meter.on_threshold = boom
    _budget(app, 0.0001)
    cid = new_chat(owner)
    # Crossing the line calls the (broken) alert: the reply is still delivered.
    assert send(owner, cid, "hello")[-1][0] == "done"
    assert _events(app, feature="chat")  # and the call is still counted


# -- Auto mode -----------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("text", "mode"),
    [
        ("hi", "quick"),
        ("Thanks!", "quick"),
        ("12 * (3 + 4)", "quick"),
        ("What is the capital of Peru?", "quick"),
        ("Can you prove that there are infinitely many primes?", "deep"),
        ("Help me debug this crash", "deep"),
        ("x " * 900, "deep"),
        ("```\n" + "line\n" * 40 + "```", "deep"),
    ],
)
def test_rules_route_clear_cases(text: str, mode: str) -> None:
    route = by_rules(text)
    assert route is not None and route.mode == mode and route.how == "rules"


def test_unclear_messages_go_to_the_classifier() -> None:
    assert by_rules("Write me a short poem about autumn leaves for my mum") is None
    assert by_rules("Look at this", attachments=1).mode == "think"  # type: ignore[union-attr]
    assert parse_level("Complex.") == "complex" and parse_level("dunno") is None

    fp = FakeProvider()
    scope = StorageScope("u", "c")

    def run(text: str, model: Any = (fp, "echo")) -> Any:
        return asyncio.run(classify(text, 0, model, scope))

    assert run("plan my week, it is COMPLEX").mode == "deep"
    assert run("a SIMPLE thing about my week").mode == "quick"
    r = run("tell me something about my week")
    assert (r.mode, r.how) == ("think", "default")
    assert run("tell me something about my week", None).reason == "no clear signal"

    class Broken(FakeProvider):
        async def complete(self, *a: Any, **k: Any) -> Completion:
            raise RuntimeError("down")

    assert run("tell me about my week", (Broken(), "echo")).reason == "classifier unavailable"


def test_auto_chat_routes_each_message_and_logs_why(app: FastAPI, owner: TestClient) -> None:
    cid = new_chat(owner, mode="auto")
    assert owner.get(f"/api/chats/{cid}").json()["mode"] == "auto"
    start = send(owner, cid, "hello")[0][1]
    assert start["mode"] == "quick" and start["route"] == "auto: quick, rules: small talk"
    deep = send(owner, cid, "Explain step by step why the sky is blue")
    assert deep[0][1]["mode"] == "deep"
    assert deep[-1][1]["route"].startswith("auto: deep, rules")  # type: ignore[union-attr]
    msgs = owner.get(f"/api/chats/{cid}").json()["messages"]
    replies = [m for m in msgs if m["role"] == "assistant"]
    assert [m["mode"] for m in replies] == ["quick", "deep"]
    assert replies[0]["route"] == "auto: quick, rules: small talk"
    routes = [r.route for r in _events(app, feature="chat")]
    assert routes == ["auto: quick, rules: small talk", replies[1]["route"]]
    # The dashboard lists the latest decisions.
    assert [r["route"] for r in owner.get("/api/usage").json()["routes"]][:2] == routes[::-1]
    # Picking a mode by hand overrides Auto for that chat.
    assert owner.patch(f"/api/chats/{cid}", json={"mode": "think"}).status_code == 200
    start = send(owner, cid, "hello")[0][1]
    assert start["mode"] == "think" and start["route"] is None
    with app.state.db.session() as db:
        last = db.scalars(select(Message).order_by(Message.id.desc())).first()
        assert last is not None and last.route is None


def test_auto_is_a_choice_for_new_chats(owner: TestClient) -> None:
    assert owner.put("/api/settings/chat.default_mode", json={"value": "auto"}).status_code == 200
    cid = new_chat(owner)
    assert owner.get(f"/api/chats/{cid}").json()["mode"] == "auto"
