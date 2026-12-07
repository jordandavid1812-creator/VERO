"""Self-check: one review of a reply and at most one revision, recorded with the message."""

from __future__ import annotations

import json
from typing import Any

from claude_agent_sdk import AssistantMessage, TextBlock
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.test_chat import fake, new_chat, send
from tests.test_providers import FakeSDKClient, result
from vero.models import Conversation
from vero.providers.base import Completion, StorageScope
from vero.services import selfcheck
from vero.services.selfcheck import parse_review, wanted

LONG = "please explain this carefully in a few sentences"
SCOPE = StorageScope("u" * 32, "c" * 32)


def test_which_replies_are_checked() -> None:
    plain = "Sure, here is a friendly answer without anything to verify at all."
    numbers = "The bridge is 1280 metres long and opened in 1937, says the guide."
    assert wanted("deep", "deep", plain)
    assert not wanted("deep", "think", numbers)
    assert wanted("factual", "think", numbers) and not wanted("factual", "think", plain)
    assert wanted("factual", "quick", "```python\nprint('hello there, how are you')\n```")
    assert not wanted("off", "deep", plain)
    assert not wanted("deep", "deep", "Short.")  # nothing worth reviewing


def test_the_review_must_be_the_json_asked_for() -> None:
    assert parse_review("Looks fine to me.") is None
    assert parse_review('{"verdict": "maybe"}') is None
    assert parse_review('```json\n{"verdict": "ok", "issues": []}\n```') == ("ok", [])
    many = [{"kind": "logic", "note": f"gap {i}"} for i in range(20)]
    verdict, issues = parse_review(json.dumps({"verdict": "revise", "issues": many})) or ("", [])
    assert verdict == "revise" and len(issues) == selfcheck.MAX_ISSUES
    # Unknown kinds are normalised, notes are capped and secrets removed.
    odd = {"kind": "<script>", "note": "x" * 900 + " sk-ant-api03-" + "A" * 40}
    _, issues = parse_review(json.dumps({"verdict": "revise", "issues": [odd]})) or ("", [])
    assert issues[0]["kind"] == "unsupported" and len(issues[0]["note"]) <= selfcheck.MAX_NOTE
    # "revise" with no usable issue is just "ok".
    assert parse_review('{"verdict": "revise", "issues": [{"kind": "logic"}]}') == ("ok", [])


class Counting:
    """A provider whose complete() replays answers and counts the calls."""

    name = "fake"

    def __init__(self, *answers: str) -> None:
        self.answers = list(answers)
        self.calls: list[str] = []

    async def complete(self, model: str, system_prompt: str, prompt: str, *a: Any) -> Completion:
        self.calls.append(system_prompt[:20])
        return Completion(text=self.answers.pop(0), cost_usd=0.01)


async def test_at_most_one_review_and_one_revision() -> None:
    ok = Counting('{"verdict": "ok", "issues": []}')
    c = await selfcheck.run(ok, "m", "q", "an answer", SCOPE)  # type: ignore[arg-type]
    assert c.status == "ok" and len(ok.calls) == 1 and c.text is None

    bad = json.dumps({"verdict": "revise", "issues": [{"kind": "factual", "note": "n"}]})
    p = Counting(bad, "fixed answer", "never used")
    c = await selfcheck.run(p, "m", "q", "an answer", SCOPE)  # type: ignore[arg-type]
    assert c.status == "revised" and c.text == "fixed answer" and c.original == "an answer"
    assert len(p.calls) == 2 and c.cost_usd == 0.02  # one review, one revision, no loop
    assert c.record() == {
        "status": "revised",
        "issues": [{"kind": "factual", "note": "n"}],
        "original": "an answer",
    }

    junk = Counting("no json here", "never used")
    c = await selfcheck.run(junk, "m", "q", "an answer", SCOPE)  # type: ignore[arg-type]
    assert c.status == "failed" and len(junk.calls) == 1

    class Broken(Counting):
        async def complete(self, *a: Any) -> Completion:
            raise RuntimeError("down")

    c = await selfcheck.run(Broken(), "m", "q", "an answer", SCOPE)  # type: ignore[arg-type]
    assert c.status == "failed"


def _checks(app: FastAPI) -> list[str]:
    """Count the fake model's review and revision calls."""
    f = fake(app)
    seen: list[str] = []
    original = f.complete

    async def spy(model: str, system_prompt: str, prompt: str, *a: Any, **k: Any) -> Completion:
        if system_prompt.startswith(("You review", "You revise")):
            seen.append(system_prompt.split()[1])
        return await original(model, system_prompt, prompt, *a, **k)

    f.complete = spy  # type: ignore[method-assign]
    return seen


def test_a_deep_reply_is_reviewed_revised_and_recorded(app: FastAPI, owner: TestClient) -> None:
    seen = _checks(app)
    cid = new_chat(owner, model="fake:echo", mode="deep")
    events = send(owner, cid, f"WRONG facts, {LONG}")
    names = [e[0] for e in events]
    assert names.index("checking") < names.index("checked") < names.index("done")
    assert seen == ["review", "revise"]
    checked = next(d for n, d in events if n == "checked")
    assert checked["text"].startswith(f"Echo: right facts, {LONG}")
    reply = owner.get(f"/api/chats/{cid}").json()["messages"][-1]
    assert reply["content"] == checked["text"]
    assert reply["check"]["status"] == "revised"
    assert reply["check"]["original"].startswith(f"Echo: WRONG facts, {LONG}")
    assert reply["check"]["issues"][0]["kind"] == "factual"
    # The check's cost is part of the reply's.
    assert reply["cost_usd"] > 0.0007

    # A reply with nothing wrong: reviewed once, kept as it was.
    seen.clear()
    send(owner, cid, f"fine facts, {LONG}")
    assert seen == ["review"]
    reply = owner.get(f"/api/chats/{cid}").json()["messages"][-1]
    assert reply["check"] == {"status": "ok", "issues": []}

    # An unreadable review: the reply stands, marked as not checked.
    send(owner, cid, f"GARBLE {LONG}")
    reply = owner.get(f"/api/chats/{cid}").json()["messages"][-1]
    assert reply["content"].startswith(f"Echo: GARBLE {LONG}")
    assert reply["check"]["status"] == "failed"


def test_who_gets_a_check_follows_the_mode_and_setting(app: FastAPI, owner: TestClient) -> None:
    seen = _checks(app)
    cid = new_chat(owner, model="fake:echo")  # Think
    events = send(owner, cid, f"WRONG in 1937, {LONG}")
    assert "checking" not in [e[0] for e in events] and seen == []
    assert owner.get(f"/api/chats/{cid}").json()["messages"][-1]["check"] is None

    owner.put("/api/settings/chat.self_check", json={"value": "factual"})
    send(owner, cid, f"WRONG in 1937, {LONG}")  # has a date: checked
    assert seen == ["review", "revise"]
    seen.clear()
    send(owner, cid, f"no figures here, {LONG}")
    assert seen == []

    owner.put("/api/settings/chat.self_check", json={"value": "off"})
    deep = new_chat(owner, model="fake:echo", mode="deep")
    send(owner, deep, f"WRONG facts, {LONG}")
    assert seen == []
    assert owner.put("/api/settings/chat.self_check", json={"value": "always"}).status_code == 400


def test_a_revised_claude_reply_is_not_resumed(app: FastAPI, owner: TestClient) -> None:
    claude, _ = app.state.registry.resolve("claude:claude-opus-5-5")
    revise = {"verdict": "revise", "issues": [{"kind": "overconfidence", "note": "hedge it"}]}

    def factory(options: Any) -> FakeSDKClient:
        system = str(options.system_prompt)
        if system.startswith("You review"):
            return FakeSDKClient(options, [result(result=json.dumps(revise))])
        if system.startswith("You revise"):
            return FakeSDKClient(options, [result(result="It is probably fine, but check.")])
        if system.startswith("Write a short title") or "title" in system.lower()[:60]:
            return FakeSDKClient(options, [result(result="A title")])
        first = "It is definitely, certainly fine, no doubt about it at all."
        reply = AssistantMessage(content=[TextBlock(first)], model="claude-opus-5-5")
        return FakeSDKClient(options, [reply, result(result=first)])

    claude._client_factory = factory
    cid = new_chat(owner, model="claude:claude-opus-5-5", mode="deep")
    send(owner, cid, "is it fine?")
    reply = owner.get(f"/api/chats/{cid}").json()["messages"][-1]
    assert reply["content"] == "It is probably fine, but check."
    assert reply["check"]["original"].startswith("It is definitely, certainly fine")
    # The SDK session remembers the first answer, so the next turn starts afresh.
    with app.state.db.session() as db:
        conv = db.get(Conversation, cid)
        assert conv is not None and conv.sdk_session_id is None


def test_checks_are_in_the_export(owner: TestClient) -> None:
    cid = new_chat(owner, model="fake:echo", mode="deep")
    send(owner, cid, f"WRONG facts, {LONG}")
    data = owner.post("/api/account/export").json()
    conv = next(c for c in data["conversations"] if c["id"] == cid)
    assert conv["messages"][-1]["check"]["status"] == "revised"


async def test_the_check_stays_inside_the_turns_cost_cap() -> None:
    assert selfcheck.budget_left(None, 0.3) is None  # no cap configured
    assert selfcheck.budget_left(0.5, 0.2) == 0.3
    assert selfcheck.budget_left(0.5, 0.499) == 0.0  # too little left to run a check
    # Enough for the review but not the revision: report the problems, change nothing.
    bad = json.dumps({"verdict": "revise", "issues": [{"kind": "logic", "note": "gap"}]})
    p = Counting(bad, "never used")
    c = await selfcheck.run(p, "m", "q", "an answer", SCOPE, 0.012)  # type: ignore[arg-type]
    assert len(p.calls) == 1 and c.status == "failed" and c.issues[0]["note"] == "gap"
    assert c.text is None and c.original is None
