from __future__ import annotations

import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.conftest import login, make_user, parse_sse
from vero.providers.fake import FakeProvider


def new_chat(c: TestClient, **body: object) -> str:
    r = c.post("/api/chats", json=body)
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def send(
    c: TestClient, cid: str, content: str, **extra: object
) -> list[tuple[str, dict[str, object]]]:
    r = c.post(f"/api/chats/{cid}/messages", json={"content": content, **extra})
    assert r.status_code == 200, r.text
    # Without no-transform the Next.js proxy gzips and buffers the whole stream.
    assert "no-transform" in r.headers["cache-control"]
    assert r.headers["content-type"].startswith("text/event-stream")
    return parse_sse(r.text)


def fake(app: FastAPI) -> FakeProvider:
    provider, _ = app.state.registry.resolve("fake:echo")
    assert isinstance(provider, FakeProvider)
    return provider


def wait_for_title(c: TestClient, cid: str, timeout: float = 5.0) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        title = str(c.get(f"/api/chats/{cid}").json()["title"])
        if title != "New chat":
            return title
        time.sleep(0.05)
    raise AssertionError("title was not generated")


def test_streaming_chat_persists_history(owner: TestClient) -> None:
    cid = new_chat(owner, model="fake:echo")
    events = send(owner, cid, "hello vero")
    kinds = [k for k, _ in events]
    assert kinds[0] == "start" and kinds[-1] == "done"
    assert kinds.count("delta") > 1  # really streamed in pieces
    text = "".join(str(d["text"]) for k, d in events if k == "delta")
    assert text == "Echo: hello vero (history=0)"

    events = send(owner, cid, "second")
    text = "".join(str(d["text"]) for k, d in events if k == "delta")
    assert text.endswith("(history=2)")  # previous user + assistant turns were passed

    detail = owner.get(f"/api/chats/{cid}").json()
    assert [m["role"] for m in detail["messages"]] == ["user", "assistant", "user", "assistant"]
    assert [m["seq"] for m in detail["messages"]] == [1, 2, 3, 4]
    assert all(m["status"] == "complete" for m in detail["messages"])


def test_cost_accumulates_per_conversation(owner: TestClient) -> None:
    cid = new_chat(owner, model="fake:echo")
    done = next(d for k, d in send(owner, cid, "a") if k == "done")
    assert done["cost_usd"] == pytest.approx(0.001)
    send(owner, cid, "b")
    wait_for_title(owner, cid)
    total = owner.get(f"/api/chats/{cid}").json()["total_cost_usd"]
    # two turns + one title completion
    assert total == pytest.approx(0.0021)


def test_title_generated_in_background(owner: TestClient) -> None:
    cid = new_chat(owner, model="fake:echo")
    send(owner, cid, "plan my trip to lisbon next spring")
    assert wait_for_title(owner, cid) == "Plan My Trip To Lisbon"


def test_user_rename_is_not_overwritten(owner: TestClient) -> None:
    cid = new_chat(owner, model="fake:echo")
    assert owner.patch(f"/api/chats/{cid}", json={"title": "Mine"}).status_code == 200
    send(owner, cid, "hello there")
    time.sleep(0.3)
    assert owner.get(f"/api/chats/{cid}").json()["title"] == "Mine"


def test_provider_error_is_reported_and_saved(owner: TestClient) -> None:
    cid = new_chat(owner, model="fake:error")
    events = send(owner, cid, "boom")
    assert events[-1] == ("error", {"message": "Fake provider error."})
    msgs = owner.get(f"/api/chats/{cid}").json()["messages"]
    assert msgs[-1]["status"] == "error"


def test_model_switch_per_message(owner: TestClient) -> None:
    cid = new_chat(owner, model="fake:echo")
    events = send(owner, cid, "x", model="fake:markdown")
    text = "".join(str(d["text"]) for k, d in events if k == "delta")
    assert "```python" in text
    assert owner.get(f"/api/chats/{cid}").json()["model"] == "fake:markdown"


def test_unknown_model_rejected(owner: TestClient) -> None:
    assert owner.post("/api/chats", json={"model": "nope:model"}).status_code == 400
    cid = new_chat(owner, model="fake:echo")
    r = owner.post(f"/api/chats/{cid}/messages", json={"content": "x", "model": "nope:x"})
    assert r.status_code == 400


def test_message_size_limit(owner: TestClient, app: FastAPI) -> None:
    cid = new_chat(owner, model="fake:echo")
    big = "x" * (app.state.settings.max_message_chars + 1)
    assert owner.post(f"/api/chats/{cid}/messages", json={"content": big}).status_code == 413


def test_chats_are_scoped_to_owner(owner: TestClient, app: FastAPI) -> None:
    cid = new_chat(owner, model="fake:echo")
    send(owner, cid, "owner secret pineapple")
    make_user(app, "mallory")
    m = login(app, "mallory")
    assert m.get(f"/api/chats/{cid}").status_code == 404
    assert m.patch(f"/api/chats/{cid}", json={"title": "pwned"}).status_code == 404
    assert m.delete(f"/api/chats/{cid}").status_code == 404
    assert m.post(f"/api/chats/{cid}/messages", json={"content": "hi"}).status_code == 404
    assert m.get("/api/chats").json() == []
    assert m.get("/api/search", params={"q": "pineapple"}).json() == []
    # still intact for the owner
    assert owner.get(f"/api/chats/{cid}").json()["title"] != "pwned"


def test_search_finds_messages_and_titles(owner: TestClient) -> None:
    a = new_chat(owner, model="fake:echo")
    send(owner, a, "my sourdough starter recipe needs more rye flour")
    b = new_chat(owner, model="fake:echo")
    send(owner, b, "kubernetes ingress question")
    owner.patch(f"/api/chats/{b}", json={"title": "Cluster notes"})
    wait_for_title(owner, a)

    # "flour" is only in the message body (title is the first five words): FTS hit
    hits = owner.get("/api/search", params={"q": "flou"}).json()  # prefix match
    assert [h["conversation_id"] for h in hits] == [a]
    assert hits[0]["message_id"] is not None
    assert "[flour]" in hits[0]["snippet"]

    # title hits come first and carry no message id
    hits = owner.get("/api/search", params={"q": "sourdough"}).json()
    assert hits[0]["conversation_id"] == a and hits[0]["message_id"] is None

    hits = owner.get("/api/search", params={"q": "cluster"}).json()
    assert hits[0]["conversation_id"] == b


@pytest.mark.parametrize("q", ['"', "a OR b", "NEAR(a b)", "content:x", "*", "^start", "') --"])
def test_search_query_syntax_cannot_break_fts(owner: TestClient, q: str) -> None:
    cid = new_chat(owner, model="fake:echo")
    send(owner, cid, "hello world")
    r = owner.get("/api/search", params={"q": q})
    assert r.status_code == 200


def test_delete_chat(owner: TestClient) -> None:
    cid = new_chat(owner, model="fake:echo")
    send(owner, cid, "temporary")
    assert owner.delete(f"/api/chats/{cid}").status_code == 204
    assert owner.get(f"/api/chats/{cid}").status_code == 404
    assert owner.get("/api/search", params={"q": "temporary"}).json() == []


def test_models_endpoint_lists_claude_and_fake(owner: TestClient) -> None:
    data = owner.get("/api/models").json()
    ids = {m["id"] for m in data["models"]}
    assert "claude:claude-opus-5-5" in ids and "fake:echo" in ids
    assert data["default"] == "fake:echo"


# -- presets ----------------------------------------------------------------------------


def test_preset_crud_and_system_prompt_used(owner: TestClient, app: FastAPI) -> None:
    r = owner.post(
        "/api/presets",
        json={
            "name": "Pirate",
            "system_prompt": "Talk like a pirate.",
            "model": "fake:echo",
            "tools": ["web_search"],
        },
    )
    assert r.status_code == 201, r.text
    pid = r.json()["id"]
    assert owner.patch(f"/api/presets/{pid}", json={"name": "Captain"}).json()["name"] == "Captain"

    cid = new_chat(owner, preset_id=pid)  # model comes from the preset
    assert owner.get(f"/api/chats/{cid}").json()["model"] == "fake:echo"
    send(owner, cid, "ahoy")
    assert fake(app).requests[-1].system_prompt == "Talk like a pirate."

    assert owner.delete(f"/api/presets/{pid}").status_code == 204
    assert owner.get("/api/presets").json() == []
    # chat survives preset deletion
    assert owner.get(f"/api/chats/{cid}").json()["preset_id"] is None


def test_preset_validation(owner: TestClient) -> None:
    bad = [
        {"name": ""},
        {"name": "x", "model": "nope:model"},
        {"name": "x", "tools": ["Bad Tool!"]},
        {"name": "x", "knowledge": ["../../etc"]},
        {"name": "x", "unexpected": 1},
    ]
    for body in bad:
        assert owner.post("/api/presets", json=body).status_code in (400, 422), body


def test_presets_are_scoped(owner: TestClient, app: FastAPI) -> None:
    pid = owner.post("/api/presets", json={"name": "Mine"}).json()["id"]
    make_user(app, "eve")
    e = login(app, "eve")
    assert e.get("/api/presets").json() == []
    assert e.patch(f"/api/presets/{pid}", json={"name": "x"}).status_code == 404
    assert e.delete(f"/api/presets/{pid}").status_code == 404
    assert e.post("/api/chats", json={"preset_id": pid}).status_code == 404
