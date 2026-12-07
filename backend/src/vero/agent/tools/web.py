"""web_search and web_fetch. Fetches always go through net.ssrf.safe_fetch."""

from __future__ import annotations

import httpx
from pydantic import Field

from vero.agent.tools.base import ToolArgs, ToolContext, ToolError, ToolSpec
from vero.config import Settings
from vero.net.html_text import html_to_text
from vero.net.search import BraveSearch, SearchBackend, SearxngSearch, TavilySearch
from vero.net.ssrf import BlockedURLError, FetchPolicy, FetchResult, safe_fetch

TEXT_TYPES = ("text/html", "application/xhtml", "text/plain", "text/markdown", "application/json",
              "text/xml", "application/xml", "text/csv")  # fmt: skip


def search_backend(settings: Settings) -> SearchBackend | None:
    p = settings.search_provider
    if p == "searxng" and settings.searxng_url:
        return SearxngSearch(settings.searxng_url)
    if p == "brave" and settings.brave_api_key:
        return BraveSearch(settings.brave_api_key.get_secret_value())
    if p == "tavily" and settings.tavily_api_key:
        return TavilySearch(settings.tavily_api_key.get_secret_value())
    return None


class SearchArgs(ToolArgs):
    query: str = Field(min_length=1, max_length=400)
    count: int = Field(default=5, ge=1, le=10)


class FetchArgs(ToolArgs):
    url: str = Field(min_length=8, max_length=2048, description="http(s) URL to read")
    max_chars: int = Field(default=12_000, ge=500, le=50_000)


async def _search(ctx: ToolContext, a: SearchArgs) -> str:
    backend = ctx.search or search_backend(ctx.settings)
    if backend is None:
        raise ToolError("Web search is not configured")
    try:
        hits = await backend.search(a.query, a.count)
    except httpx.HTTPError as exc:
        raise ToolError(f"Search failed ({type(exc).__name__})") from exc
    if not hits:
        return "No results."
    return "\n\n".join(f"{i}. {h.title}\n   {h.url}\n   {h.snippet}" for i, h in enumerate(hits, 1))


def fetch_policy(s: Settings) -> FetchPolicy:
    return FetchPolicy(
        deny_domains=tuple(s.fetch_deny_domains),
        max_bytes=s.fetch_max_bytes,
        timeout_seconds=s.fetch_timeout_seconds,
        max_redirects=s.fetch_max_redirects,
    )


def decode_page(res: FetchResult) -> tuple[str, str]:
    """(title, text) of a fetched page; ToolError for errors and non-text answers."""
    ctype = res.content_type.split(";")[0].strip().lower()
    if res.status >= 400:
        raise ToolError(f"The server answered HTTP {res.status}")
    if ctype and not ctype.startswith(TEXT_TYPES):
        raise ToolError(f"Not a text page ({ctype})")
    text = res.body.decode(_charset(res.content_type), errors="replace")
    title = ""
    if ctype.startswith(("text/html", "application/xhtml")) or (
        not ctype and "<html" in text[:500].lower()
    ):
        title, text = html_to_text(text)
    return title, text


async def _fetch(ctx: ToolContext, a: FetchArgs) -> str:
    policy = fetch_policy(ctx.settings)
    try:
        res = await safe_fetch(a.url, policy, backend=ctx.fetch_backend)
    except BlockedURLError as exc:
        raise ToolError(f"Blocked: {exc}") from exc
    except (httpx.HTTPError, TimeoutError) as exc:
        raise ToolError(f"Fetch failed ({type(exc).__name__})") from exc
    title, text = decode_page(res)
    clipped = len(text) > a.max_chars
    text = text[: a.max_chars]
    head = f"URL: {res.url}\n" + (f"Title: {title}\n" if title else "")
    tail = "\n[truncated]" if clipped or res.truncated else ""
    return f"{head}\n{text}{tail}"


def _charset(content_type: str) -> str:
    for part in content_type.split(";")[1:]:
        k, _, v = part.strip().partition("=")
        if k.lower() == "charset" and v:
            v = v.strip("\"' ").lower()
            try:
                "".encode(v)
                return v
            except LookupError:
                break
    return "utf-8"


WEB_SEARCH = ToolSpec(
    "web_search",
    "Search the web. Returns titles, URLs and snippets.",
    SearchArgs,
    "web",
    _search,
    external_content=True,
)
WEB_FETCH = ToolSpec(
    "web_fetch",
    "Read a public web page as text. Private and local network addresses are blocked.",
    FetchArgs,
    "web",
    _fetch,
    external_content=True,
)
