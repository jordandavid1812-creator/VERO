"""Private chats: a local model only, and nothing leaves the server.

The key test runs a whole private chat (reply, title, compaction, branching, a file) with
the network blocked at the socket and event-loop level, and asserts no outbound call was
even attempted, and that no cloud provider was asked anything.
"""

from __future__ import annotations

import asyncio
import json
import socket
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from tests.conftest import BASE, SETUP_TOKEN, parse_sse
from tests.test_knowledge import ConceptEmbedder, attach, wait
from vero.config import OpenAICompatEndpoint, Settings, local_host
from vero.main import create_app
from vero.models import Chunk, Conversation

LOCAL = OpenAICompatEndpoint(
    name="ollama", base_url="http://127.0.0.1:11434/v1", models=["llama3"], local=True
)
LOCAL_ID = "ollama:llama3"


class LocalModel:
    """Stands in for Ollama: answers streamed chats and plain completions."""

    def __init__(self) -> None:
        self.bodies: list[dict[str, Any]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.bodies.append(body)
        if body.get("stream"):
            chunks = [{"choices": [{"delta": {"content": "Local "}}]}]
            chunks.append({"choices": [{"delta": {"content": "answer."}}]})
            text = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
            return httpx.Response(
                200, content=text.encode(), headers={"content-type": "text/event-stream"}
            )
        return httpx.Response(
            200, json={"choices": [{"message": {"content": "Local summary title"}}]}
        )


class NetworkGuard:
    """Records (and refuses) every attempt to open a network connection or look up a
    name: plain sockets, socket helpers and asyncio's own connection paths."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.calls: list[str] = []
        guard = self

        def refuse(what: str) -> Any:
            def blocked(*args: Any, **kwargs: Any) -> Any:
                shown = [a for a in args if not isinstance(a, socket.socket)]
                guard.calls.append(f"{what}{tuple(shown)!r}")
                raise OSError(f"network blocked in a private-chat test: {what}")

            return blocked

        async def refuse_async(*args: Any, **kwargs: Any) -> Any:
            guard.calls.append(f"loop.connect{args[1:3]!r}")
            raise OSError("network blocked in a private-chat test")

        monkeypatch.setattr(socket.socket, "connect", refuse("socket.connect"))
        monkeypatch.setattr(socket.socket, "connect_ex", refuse("socket.connect_ex"))
        monkeypatch.setattr(socket, "create_connection", refuse("create_connection"))
        monkeypatch.setattr(socket, "getaddrinfo", refuse("getaddrinfo"))
        monkeypatch.setattr(asyncio.BaseEventLoop, "create_connection", refuse_async)
        monkeypatch.setattr(asyncio.BaseEventLoop, "sock_connect", refuse_async)
        monkeypatch.setattr(asyncio.BaseEventLoop, "getaddrinfo", refuse_async)


class CloudSpy:
    """Records any use of the cloud providers (Claude and the fake stand-in)."""

    def __init__(self, app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> None:
        self.calls: list[str] = []
        for name in ("claude", "fake"):
            inner = app.state.registry.provider(name)
            for method in ("stream", "complete"):
                monkeypatch.setattr(inner, method, self._spy(f"{name}.{method}"))

    def _spy(self, label: str) -> Any:
        def called(*args: Any, **kwargs: Any) -> Any:
            self.calls.append(label)
            raise AssertionError(f"cloud provider used in a private chat: {label}")

        return called


def _settings(tmp_path: Path, **extra: Any) -> Settings:
    base: dict[str, Any] = {
        "data_dir": tmp_path / "data",
        "public_origin": BASE,
        "cookie_secure": True,
        "setup_token": SETUP_TOKEN,
        "enable_fake_provider": True,
        "default_model": "fake:echo",
        "anthropic_api_key": None,
        "enable_scheduler": False,
        "openai_compat": [LOCAL],
    }
    return Settings(**{**base, **extra})


@pytest.fixture
def local() -> LocalModel:
    return LocalModel()


@pytest.fixture
def papp(tmp_path: Path, local: LocalModel) -> FastAPI:
    app = create_app(_settings(tmp_path))
    app.state.registry.provider("ollama")._transport = httpx.MockTransport(local.handler)
    return app


@pytest.fixture
def powner(papp: FastAPI) -> Iterator[TestClient]:
    from tests.conftest import OWNER, with_csrf

    with TestClient(papp, base_url=BASE) as c:
        with_csrf(c)
        r = c.post("/api/auth/setup", json={**OWNER, "setup_token": SETUP_TOKEN})
        assert r.status_code == 201, r.text
        yield with_csrf(c)


def _send(c: TestClient, cid: str, text: str, **extra: Any) -> list[tuple[str, dict[str, Any]]]:
    r = c.post(f"/api/chats/{cid}/messages", json={"content": text, **extra})
    assert r.status_code == 200, r.text
    return parse_sse(r.text)  # type: ignore[return-value]


def test_private_chat_makes_zero_outbound_network_calls(
    powner: TestClient, papp: FastAPI, local: LocalModel, monkeypatch: pytest.MonkeyPatch
) -> None:
    papp.state.knowledge.embedder = ConceptEmbedder()
    powner.post("/api/memory", json={"content": "Lives in Abuja"})
    # Settings that would otherwise call out: deep mode with a self-check, auto routing.
    r = powner.put("/api/settings/chat.self_check", json={"value": "deep"})
    assert r.status_code == 200, r.text
    cid = powner.post("/api/chats", json={"private": True, "mode": "deep"}).json()["id"]

    net = NetworkGuard(monkeypatch)
    cloud = CloudSpy(papp, monkeypatch)

    doc = attach(powner, cid, "plans.txt", b"The car needs new tyres before winter.")
    assert doc.status_code == 201, doc.text
    wait(powner)
    events = _send(powner, cid, "What does my file say?", attachments=[doc.json()["id"]])
    reply = "".join(str(d["text"]) for k, d in events if k == "delta")
    assert reply == "Local answer." and any(k == "done" for k, _ in events)
    # An explicit request for a cloud model is ignored: the local model still answers.
    _send(powner, cid, "And now?", model="fake:echo")
    powner.patch(f"/api/chats/{cid}", json={"mode": "auto"})
    _send(powner, cid, "Please analyse this step by step in depth")
    powner.portal.call(papp.state.chat.wait_for_background)  # type: ignore[attr-defined]
    r = powner.post(f"/api/chats/{cid}/compact")
    assert r.status_code == 200, r.text
    branch = powner.post(f"/api/chats/{cid}/fork", json={}).json()
    _send(powner, branch["id"], "In the branch")
    powner.portal.call(papp.state.chat.wait_for_background)  # type: ignore[attr-defined]

    assert net.calls == []
    assert cloud.calls == []
    # Every model call went to the local model, and it saw no memory and no tools.
    assert local.bodies and all(b["model"] == "llama3" for b in local.bodies)
    assert all("Lives in Abuja" not in json.dumps(b) for b in local.bodies)
    # The file was not embedded (keyword search only) and the title came from the local model.
    with papp.state.db.session() as db:
        conv = db.get(Conversation, cid)
        assert conv is not None and conv.private and conv.model == LOCAL_ID
        assert conv.title == "Local summary title"
        assert all(c.embedding is None for c in db.query(Chunk).all())
        fork = db.get(Conversation, branch["id"])
        assert fork is not None and fork.private


def test_guard_catches_real_connections(monkeypatch: pytest.MonkeyPatch) -> None:
    """The guard itself works: a real attempt is recorded and refused."""
    net = NetworkGuard(monkeypatch)
    with pytest.raises(OSError):
        socket.create_connection(("example.com", 443), timeout=1)
    with pytest.raises(httpx.ConnectError):
        httpx.get("https://example.com", timeout=1)
    assert len(net.calls) >= 2


def test_private_chat_needs_a_local_model(owner: TestClient) -> None:
    # The default test server has no local endpoint: no private chats at all.
    r = owner.post("/api/chats", json={"private": True})
    assert r.status_code == 400 and "local model" in r.json()["detail"]
    assert owner.get("/api/models").json()["private_model"] is None


def test_private_chat_rules(powner: TestClient, papp: FastAPI) -> None:
    models = powner.get("/api/models").json()
    assert models["local"] == [LOCAL_ID] and models["private_model"] == LOCAL_ID
    # A cloud model can't be picked, at creation or later.
    r = powner.post("/api/chats", json={"private": True, "model": "fake:echo"})
    assert r.status_code == 400
    chat = powner.post("/api/chats", json={"private": True}).json()
    assert chat["private"] is True and chat["model"] == LOCAL_ID
    cid = chat["id"]
    assert powner.patch(f"/api/chats/{cid}", json={"model": "fake:echo"}).status_code == 400
    # Nor shared, even with sharing on.
    powner.put("/api/settings/workspace/sharing.links", json={"value": "members"})
    _send(powner, cid, "hello")
    r = powner.post(f"/api/chats/{cid}/shares", json={})
    assert r.status_code == 400 and "Private" in r.json()["detail"]
    # Deep Research needs the web: refused.
    r = powner.post(f"/api/chats/{cid}/messages", json={"content": "x", "research": True})
    assert r.status_code == 400
    # Server voice may be in the cloud: refused for this chat.
    papp.state.voice.tts = object()  # pretend server speech is set up
    r = powner.post(f"/api/voice/speak?conversation_id={cid}", json={"text": "hi"})
    assert r.status_code == 400 and "private" in r.json()["detail"]
    # A normal chat on the same server is unaffected.
    normal = powner.post("/api/chats", json={}).json()
    assert normal["private"] is False and normal["model"] == "fake:echo"


def test_private_chat_without_its_local_model_refuses(powner: TestClient, papp: FastAPI) -> None:
    cid = powner.post("/api/chats", json={"private": True}).json()["id"]
    # The local endpoint disappears (config changed): the chat stops, it doesn't fall
    # back to a cloud model.
    papp.state.registry._providers.pop("ollama")
    r = powner.post(f"/api/chats/{cid}/messages", json={"content": "hi"})
    assert r.status_code == 400 and "local model" in r.json()["detail"]


def test_local_flag_requires_a_local_address() -> None:
    for host in ("127.0.0.1", "localhost", "ollama", "192.168.1.20", "[::1]", "gpu.lan"):
        assert local_host(host.strip("[]")), host
    for host in ("api.openai.com", "8.8.8.8", "example.local.com", ""):
        assert not local_host(host), host
    with pytest.raises(ValidationError):
        OpenAICompatEndpoint(
            name="x", base_url="https://openrouter.ai/api/v1", models=["m"], local=True
        )
    # Not local: fine, just not usable for private chats.
    OpenAICompatEndpoint(name="x", base_url="https://openrouter.ai/api/v1", models=["m"])


def test_budget_never_blocks_the_local_model(tmp_path: Path, local: LocalModel) -> None:
    app = create_app(_settings(tmp_path, monthly_budget_usd=0.01, budget_action="stop"))
    app.state.registry.provider("ollama")._transport = httpx.MockTransport(local.handler)
    from tests.conftest import OWNER, with_csrf

    with TestClient(app, base_url=BASE) as c:
        with_csrf(c)
        c.post("/api/auth/setup", json={**OWNER, "setup_token": SETUP_TOKEN})
        with_csrf(c)
        # Use up the budget on a "cloud" model.
        app.state.meter.record(
            scope=None, feature="chat", model="fake:echo", status="done", cost=5.0
        )
        cid = c.post("/api/chats", json={"private": True}).json()["id"]
        events = _send(c, cid, "hi")
        assert any(k == "done" for k, _ in events), events
