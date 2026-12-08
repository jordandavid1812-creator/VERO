"""CSRF protection: double-submit token + Origin check on state-changing requests.

The browser gets a random token in a readable (non-httpOnly) cookie and must echo
it in the X-CSRF-Token header. A cross-site page can neither read the cookie nor
set the header without a CORS preflight, which this API never approves.
Pure ASGI so streaming (SSE) responses pass through unbuffered.
"""

from __future__ import annotations

import hmac
import secrets

from starlette.requests import HTTPConnection
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

CSRF_COOKIE = "vero_csrf"
CSRF_HEADER = "x-csrf-token"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def new_csrf_token() -> str:
    return secrets.token_urlsafe(32)


class CSRFMiddleware:
    def __init__(
        self, app: ASGIApp, allowed_origins: set[str], exempt: set[str] | None = None
    ) -> None:
        self.app = app
        self.allowed_origins = {o.rstrip("/") for o in allowed_origins}
        # Exact paths authenticated another way (a webhook's shared secret), never prefixes.
        self.exempt = frozenset(exempt or ())

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or scope["method"] in SAFE_METHODS
            or not scope["path"].startswith("/api/")
            or scope["path"] in self.exempt
        ):
            await self.app(scope, receive, send)
            return

        conn = HTTPConnection(scope)
        origin = conn.headers.get("origin")
        if origin is not None and origin.rstrip("/") not in self.allowed_origins:
            await JSONResponse({"detail": "Cross-origin request rejected"}, status_code=403)(
                scope, receive, send
            )
            return

        cookie = conn.cookies.get(CSRF_COOKIE, "")
        header = conn.headers.get(CSRF_HEADER, "")
        if not cookie or not header or not hmac.compare_digest(cookie, header):
            await JSONResponse({"detail": "CSRF token missing or invalid"}, status_code=403)(
                scope, receive, send
            )
            return
        await self.app(scope, receive, send)
