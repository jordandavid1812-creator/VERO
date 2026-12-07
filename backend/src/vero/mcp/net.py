"""Network rules for a remote connection's HTTP traffic.

The operator chooses the connection's address in mcp.json, so that host may be anything,
including a machine on the local network. During OAuth sign-in, though, the server
itself names further addresses (its authorization server, the token and registration
endpoints). Those are checked like web pages the model asks for: https only, and the
host must resolve to public addresses only. The check happens when the connection is
opened, on the same lookup that is used to connect, so a DNS answer can't change in
between. Redirects are never followed, and proxy variables are ignored.
"""

from __future__ import annotations

import ipaddress
import ssl
from collections.abc import Iterable
from typing import Any
from urllib.parse import urlsplit

import certifi
import httpcore2
import httpx2

from vero.net.ssrf import BlockedURLError, Resolver, is_blocked_ip, system_resolver


def _host(value: str) -> str:
    return value.strip("[]").lower().rstrip(".")


class ConnectionGuard(httpcore2.AsyncNetworkBackend):
    """Connects to the configured host as given; any other host only if every address
    it resolves to is public."""

    def __init__(
        self,
        allowed_host: str,
        resolver: Resolver = system_resolver,
        inner: httpcore2.AsyncNetworkBackend | None = None,
    ) -> None:
        self.allowed = _host(allowed_host)
        self._resolve = resolver
        self._inner = inner or httpcore2.AnyIOBackend()
        self.refused: list[str] = []  # for tests

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,  # noqa: ASYNC109 - signature fixed by httpcore
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore2.AsyncNetworkStream:
        target = host
        if _host(host) != self.allowed:
            try:
                addrs = await self._resolve(host, port)
                ips = [ipaddress.ip_address(a.split("%", 1)[0]) for a in addrs]
            except (OSError, ValueError) as exc:
                self.refused.append(host)
                raise BlockedURLError(f"could not resolve {host}") from exc
            if not ips or any(is_blocked_ip(ip) for ip in ips):
                self.refused.append(host)
                raise BlockedURLError(
                    f"{host} is a private or local address; only the connection's own "
                    "host may be one"
                )
            target = str(ips[0])
        return await self._inner.connect_tcp(
            target,
            port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,
        )

    async def connect_unix_socket(self, *args: Any, **kwargs: Any) -> httpcore2.AsyncNetworkStream:
        raise BlockedURLError("Unix sockets are not allowed")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


class GuardedTransport(httpx2.AsyncHTTPTransport):
    def __init__(self, guard: ConnectionGuard) -> None:
        super().__init__(trust_env=False)
        self.guard = guard
        self._pool = httpcore2.AsyncConnectionPool(
            ssl_context=ssl.create_default_context(cafile=certifi.where()),
            max_connections=10,
            network_backend=guard,
        )

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        url = str(request.url)
        host = _host(request.url.host)
        if host != self.guard.allowed:
            # Addresses the server names (sign-in) must be plain https.
            parts = urlsplit(url)
            if parts.scheme != "https" or parts.username or parts.password:
                self.guard.refused.append(host)
                raise BlockedURLError(f"{host}: addresses a connection names must use https")
        return await super().handle_async_request(request)


def guarded_client(
    url: str,
    headers: dict[str, str],
    seconds: float,
    auth: Any = None,
    resolver: Resolver = system_resolver,
) -> httpx2.AsyncClient:
    guard = ConnectionGuard(urlsplit(url).hostname or "", resolver)
    return httpx2.AsyncClient(
        headers=headers,
        timeout=seconds,
        follow_redirects=False,
        trust_env=False,
        auth=auth,
        transport=GuardedTransport(guard),
    )
