"""A small Telegram Bot API client: send messages, answer button presses, set the webhook.

- Messages are sent as plain text (no Markdown/HTML parsing), so nothing in a reply can
  become formatting or a hidden link.
- Link previews are turned off: a reply holding a URL (say, one a web page talked the model
  into writing) must not make Telegram's servers fetch it.
- The bot token is part of every request URL; errors never include the URL, and the httpx
  logger is kept at WARNING (main.py) so it isn't logged.
"""

from __future__ import annotations

from typing import Any

import httpx

API = "https://api.telegram.org"
MAX_TEXT = 4000  # Telegram's limit is 4096 characters


class TelegramError(RuntimeError):
    pass


def chunks(text: str, size: int = MAX_TEXT) -> list[str]:
    """Split a long reply on line breaks where possible."""
    text = text.strip() or "(no reply)"
    out: list[str] = []
    while len(text) > size:
        cut = text.rfind("\n", 0, size)
        cut = cut if cut > size // 2 else size
        out.append(text[:cut])
        text = text[cut:].lstrip("\n")
    out.append(text)
    return out


class TelegramBot:
    def __init__(self, token: str, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._base = f"{API}/bot{token}"
        self.transport = transport

    async def call(self, method: str, payload: dict[str, Any]) -> Any:
        try:
            async with httpx.AsyncClient(
                transport=self.transport, timeout=20, trust_env=False
            ) as http:
                r = await http.post(f"{self._base}/{method}", json=payload)
        except httpx.HTTPError as exc:
            raise TelegramError(f"Couldn't reach Telegram ({type(exc).__name__}).") from None
        try:
            data = r.json()
        except ValueError:
            data = {}
        if r.status_code != 200 or not data.get("ok"):
            desc = str(data.get("description") or f"HTTP {r.status_code}")[:200]
            raise TelegramError(f"Telegram refused {method}: {desc}")
        return data.get("result")

    async def send(
        self, chat_id: str, text: str, buttons: list[list[dict[str, str]]] | None = None
    ) -> None:
        parts = chunks(text)
        for i, part in enumerate(parts):
            payload: dict[str, Any] = {
                "chat_id": chat_id,
                "text": part,
                "link_preview_options": {"is_disabled": True},
            }
            if buttons and i == len(parts) - 1:
                payload["reply_markup"] = {"inline_keyboard": buttons}
            await self.call("sendMessage", payload)

    async def answer(self, callback_id: str, text: str) -> None:
        await self.call(
            "answerCallbackQuery", {"callback_query_id": callback_id, "text": text[:190]}
        )

    async def edit(self, chat_id: str, message_id: int, text: str) -> None:
        await self.call(
            "editMessageText",
            {
                "chat_id": chat_id,
                "message_id": message_id,
                "text": chunks(text)[0],
                "link_preview_options": {"is_disabled": True},
            },
        )

    async def set_webhook(self, url: str, secret: str) -> None:
        await self.call(
            "setWebhook",
            {
                "url": url,
                "secret_token": secret,
                "allowed_updates": ["message", "callback_query"],
                "drop_pending_updates": True,
            },
        )
