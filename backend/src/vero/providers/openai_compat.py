"""Plain chat against any OpenAI-compatible /chat/completions endpoint.

Tool calling for these models arrives in M2; M1 is streaming chat only.
"""

from __future__ import annotations

import base64
import json
import logging
import os
from collections.abc import AsyncIterator
from typing import Any

import httpx

from vero.config import OpenAICompatEndpoint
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
from vero.providers.claude import DEFAULT_SYSTEM_PROMPT
from vero.security.redact import redact

log = logging.getLogger("vero.providers.openai_compat")


class OpenAICompatProvider:
    supports_tools = False  # tool calling for these endpoints is not built yet

    def __init__(
        self,
        endpoint: OpenAICompatEndpoint,
        timeout: float = 300.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.name = endpoint.name
        # On this machine or the owner's network: usable for Private chats, costs nothing.
        self.local = endpoint.local
        self._endpoint = endpoint
        self._timeout = timeout
        self._transport = transport

    def models(self) -> list[ModelInfo]:
        return [
            ModelInfo(
                id=f"{self.name}:{m}", provider=self.name, model=m, label=f"{m} ({self.name})"
            )
            for m in self._endpoint.models
        ]

    def _headers(self) -> dict[str, str]:
        headers = {"content-type": "application/json"}
        if self._endpoint.api_key_env:
            key = os.environ.get(self._endpoint.api_key_env)
            if key:
                headers["authorization"] = f"Bearer {key}"
        return headers

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self._endpoint.base_url.rstrip("/") + "/",
            timeout=httpx.Timeout(self._timeout, connect=10.0),
            transport=self._transport,
            follow_redirects=False,
        )

    @staticmethod
    def _messages(req: ChatRequest) -> list[dict[str, str]]:
        msgs: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": (req.system_prompt or DEFAULT_SYSTEM_PROMPT) + req.system_extra,
            }
        ]
        msgs += [{"role": t.role, "content": t.content} for t in req.history]
        if req.images:
            parts: list[dict[str, Any]] = [{"type": "text", "text": req.user_message}]
            for img in req.images:
                data = base64.b64encode(img.data).decode("ascii")
                parts.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:{img.media_type};base64,{data}"},
                    }
                )
            msgs.append({"role": "user", "content": parts})
        else:
            msgs.append({"role": "user", "content": req.user_message})
        return msgs

    async def stream(self, request: ChatRequest) -> AsyncIterator[ProviderEvent]:
        body: dict[str, Any] = {
            "model": request.model,
            "messages": self._messages(request),
            "stream": True,
        }
        parts: list[str] = []
        usage: dict[str, object] = {}
        try:
            async with (
                self._client() as client,
                client.stream(
                    "POST", "chat/completions", json=body, headers=self._headers()
                ) as resp,
            ):
                if resp.status_code >= 400:
                    await resp.aread()
                    log.warning(
                        "%s returned HTTP %s: %s",
                        self.name,
                        resp.status_code,
                        redact(resp.text[:500]),
                    )
                    yield TurnError(f"{self.name} returned HTTP {resp.status_code}.")
                    return
                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(chunk.get("usage"), dict):
                        usage = _usage(chunk["usage"])
                    for choice in chunk.get("choices") or []:
                        text = (choice.get("delta") or {}).get("content")
                        if text:
                            parts.append(text)
                            yield TextDelta(text)
        except httpx.HTTPError as exc:
            log.warning("%s stream failed: %s", self.name, redact(repr(exc)))
            yield TurnError(f"Could not reach {self.name}.")
            return
        yield TurnDone(text="".join(parts), usage=usage)

    async def complete(
        self,
        model: str,
        system_prompt: str,
        prompt: str,
        scope: StorageScope | None = None,
        max_budget_usd: float | None = None,
    ) -> Completion:
        body = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": prompt},
            ],
            "stream": False,
        }
        async with self._client() as client:
            resp = await client.post("chat/completions", json=body, headers=self._headers())
            resp.raise_for_status()
            data = resp.json()
        return Completion(
            text=str(data["choices"][0]["message"]["content"] or ""),
            usage=_usage(data.get("usage")),
        )


def _usage(raw: Any) -> dict[str, object]:
    """Token counts in the Claude names, when the server reports them."""
    if not isinstance(raw, dict):
        return {}
    out: dict[str, object] = {}
    for src, dst in (("prompt_tokens", "input_tokens"), ("completion_tokens", "output_tokens")):
        if isinstance(raw.get(src), int):
            out[dst] = raw[src]
    return out
