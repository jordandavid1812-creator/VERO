"""Pluggable web search: SearXNG (self-hosted), Brave Search API or Tavily.

The search endpoint is operator configuration (trusted), so it may be a private address
such as a local SearXNG. Result URLs are untrusted and only ever fetched through
`safe_fetch`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

import httpx

TIMEOUT = 15.0


@dataclass(frozen=True)
class SearchHit:
    title: str
    url: str
    snippet: str


class SearchBackend(Protocol):
    name: str

    async def search(self, query: str, count: int) -> list[SearchHit]: ...


def _clip(s: Any, n: int) -> str:
    return str(s or "").strip()[:n]


def _hits(items: list[dict[str, Any]], title: str, url: str, snippet: str) -> list[SearchHit]:
    out = []
    for it in items:
        u = _clip(it.get(url), 2048)
        if u.startswith(("http://", "https://")):
            out.append(SearchHit(_clip(it.get(title), 300), u, _clip(it.get(snippet), 600)))
    return out


class SearxngSearch:
    name = "searxng"

    def __init__(self, base_url: str, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.base_url = base_url.rstrip("/")
        self._transport = transport

    async def search(self, query: str, count: int) -> list[SearchHit]:
        async with httpx.AsyncClient(
            transport=self._transport, timeout=TIMEOUT, trust_env=False, follow_redirects=False
        ) as c:
            r = await c.get(f"{self.base_url}/search", params={"q": query, "format": "json"})
            r.raise_for_status()
            return _hits(r.json().get("results", []), "title", "url", "content")[:count]


class BraveSearch:
    name = "brave"
    URL = "https://api.search.brave.com/res/v1/web/search"

    def __init__(self, api_key: str, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._key = api_key
        self._transport = transport

    async def search(self, query: str, count: int) -> list[SearchHit]:
        async with httpx.AsyncClient(
            transport=self._transport, timeout=TIMEOUT, trust_env=False, follow_redirects=False
        ) as c:
            r = await c.get(
                self.URL,
                params={"q": query, "count": count},
                headers={"X-Subscription-Token": self._key, "Accept": "application/json"},
            )
            r.raise_for_status()
            items = (r.json().get("web") or {}).get("results", [])
            return _hits(items, "title", "url", "description")[:count]


class TavilySearch:
    name = "tavily"
    URL = "https://api.tavily.com/search"

    def __init__(self, api_key: str, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._key = api_key
        self._transport = transport

    async def search(self, query: str, count: int) -> list[SearchHit]:
        async with httpx.AsyncClient(
            transport=self._transport, timeout=TIMEOUT, trust_env=False, follow_redirects=False
        ) as c:
            r = await c.post(
                self.URL,
                json={"query": query, "max_results": count},
                headers={"Authorization": f"Bearer {self._key}"},
            )
            r.raise_for_status()
            return _hits(r.json().get("results", []), "title", "url", "content")[:count]
