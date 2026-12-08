"""Prompt caching: the stable parts of a request come first and stay byte-identical from
turn to turn (caching matches from the start of the prompt), a replayed history goes
before new attachments, cache reads and writes reported by Claude are recorded and shown
as a hit rate, and a server that turns caching off is flagged."""

from __future__ import annotations

import logging
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.test_chat import fake, new_chat, send
from tests.test_providers import FakeSDKClient, req, result
from vero.models import UsageEvent
from vero.providers.base import ChatTurn, DocumentInput, ImageInput
from vero.providers.claude import prompt_caching_disabled, user_content
from vero.providers.registry import build_registry


def test_stable_parts_first_and_unchanged_between_turns(app: FastAPI, owner: TestClient) -> None:
    assert owner.post("/api/memory", json={"content": "I live in Lagos"}).status_code == 201
    skill = {
        "name": "weekly-report",
        "description": "My weekly report",
        "instructions": "Be brief.",
    }
    assert owner.post("/api/skills", json=skill).status_code == 201
    cid = new_chat(owner)
    send(owner, cid, "first")
    send(owner, cid, "second")
    a, b = fake(app).requests[-2], fake(app).requests[-1]
    # Same system prompt and extras on both turns: the cached prefix can be reused.
    assert (a.system_prompt, a.system_extra) == (b.system_prompt, b.system_extra)
    extra = a.system_extra
    # Most stable first: skills, then memories.
    assert "weekly-report" in extra and "I live in Lagos" in extra
    assert extra.index("weekly-report") < extra.index("I live in Lagos")


def test_the_summary_changes_only_the_end(app: FastAPI, owner: TestClient) -> None:
    assert owner.post("/api/memory", json={"content": "I like tea"}).status_code == 201
    cid = new_chat(owner)
    for i in range(3):
        send(owner, cid, f"message {i}")
    before = fake(app).requests[-1].system_extra
    assert owner.post(f"/api/chats/{cid}/compact").status_code == 200
    send(owner, cid, "after the summary")
    after = fake(app).requests[-1].system_extra
    # The summary is appended: everything before it is unchanged.
    assert after != before and after.startswith(before)
    assert "<conversation_summary>" in after[len(before) :]


def test_replayed_history_goes_before_new_attachments() -> None:
    history = [ChatTurn("user", "earlier question"), ChatTurn("assistant", "earlier answer")]
    r = req(
        history=history,
        user_message="/look at this",
        documents=[DocumentInput("a.pdf", "application/pdf", b"%PDF-1")],
        images=[ImageInput("b.png", "image/png", b"\x89PNG")],
    )
    content = user_content("ignored", r, "<earlier_conversation>…</earlier_conversation>")
    assert isinstance(content, list)
    assert [c["type"] for c in content] == ["text", "document", "image", "text"]
    assert content[0]["text"].startswith("<earlier_conversation>")
    # The message itself is still never read as a CLI command.
    assert content[-1]["text"] == "User message:\n/look at this"
    # Without a replayed history the order is unchanged: files, then the text.
    plain = user_content("hello", req(images=[ImageInput("b.png", "image/png", b"\x89PNG")]))
    assert [c["type"] for c in plain] == ["image", "text"]  # type: ignore[index]


def test_cache_reads_from_claude_are_recorded_and_shown(app: FastAPI, owner: TestClient) -> None:
    claude, _ = app.state.registry.resolve("claude:claude-sonnet-5-5")
    usage = {
        "input_tokens": 50,
        "output_tokens": 5,
        "cache_read_input_tokens": 900,
        "cache_creation_input_tokens": 50,
    }

    def factory(options: Any) -> FakeSDKClient:
        return FakeSDKClient(options, [result(result="ok", usage=usage)])

    claude._client_factory = factory
    app.state.meter.settings = app.state.settings.model_copy(
        update={"model_input_prices": {"claude-sonnet-5-5": 3.0}}
    )
    cid = new_chat(owner, model="claude:claude-sonnet-5-5")
    send(owner, cid, "hello")
    with app.state.db.session() as db:
        row = db.query(UsageEvent).filter(UsageEvent.feature == "chat").one()
        assert (row.cache_read_tokens, row.cache_write_tokens, row.input_tokens) == (900, 50, 50)
    cache = owner.get("/api/usage").json()["cache"]
    assert cache["read_tokens"] >= 900
    assert 0 < cache["hit_rate"] <= 1 and cache["saved_usd"] > 0
    assert cache["disabled"] is False


def test_turning_caching_off_is_flagged(
    app: FastAPI, owner: TestClient, monkeypatch: pytest.MonkeyPatch, caplog: Any
) -> None:
    assert prompt_caching_disabled() is False
    monkeypatch.setenv("DISABLE_PROMPT_CACHING", "1")
    assert prompt_caching_disabled() is True
    assert owner.get("/api/usage").json()["cache"]["disabled"] is True
    with caplog.at_level(logging.WARNING):
        build_registry(app.state.settings)
    assert "DISABLE_PROMPT_CACHING" in caplog.text
    monkeypatch.setenv("DISABLE_PROMPT_CACHING", "0")
    assert prompt_caching_disabled() is False
