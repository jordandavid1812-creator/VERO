"""Deterministic offline provider for tests and E2E. Enabled only by
VERO_ENABLE_FAKE_PROVIDER=true; never registered otherwise."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

from vero.providers.base import (
    ChatRequest,
    Completion,
    ModelInfo,
    ProviderEvent,
    StorageScope,
    TextDelta,
    TurnDone,
    TurnError,
)

MARKDOWN_REPLY = (
    "Here is **bold** text and a list:\n\n- one\n- two\n\n"
    "```python\nprint('hello from vero')\n```\n"
)


class FakeProvider:
    name = "fake"

    def __init__(self, delay: float = 0.0) -> None:
        self.delay = delay
        self.requests: list[ChatRequest] = []

    def models(self) -> list[ModelInfo]:
        return [
            ModelInfo(id="fake:echo", provider="fake", model="echo", label="Fake echo (test)"),
            ModelInfo(id="fake:markdown", provider="fake", model="markdown", label="Fake markdown"),
            ModelInfo(id="fake:error", provider="fake", model="error", label="Fake error"),
        ]

    async def stream(self, request: ChatRequest) -> AsyncIterator[ProviderEvent]:
        self.requests.append(request)
        if request.model == "error":
            yield TurnError("Fake provider error.")
            return
        reply = (
            MARKDOWN_REPLY
            if request.model == "markdown"
            else f"Echo: {request.user_message} (history={len(request.history)})"
        )
        for i in range(0, len(reply), 8):
            if self.delay:
                await asyncio.sleep(self.delay)
            yield TextDelta(reply[i : i + 8])
        yield TurnDone(text=reply, cost_usd=0.001, session_id=f"fake-session-{len(self.requests)}")

    async def complete(
        self, model: str, system_prompt: str, prompt: str, scope: StorageScope | None = None
    ) -> Completion:
        first_line = prompt.split("User:", 1)[-1].strip().splitlines()[0]
        words = first_line.split()[:5]
        return Completion(text='"' + " ".join(words).title() + '"', cost_usd=0.0001)
