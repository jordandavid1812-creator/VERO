"""SSRF-safe HTTP fetching for URLs chosen by the model or by web content.

Defenses, in order:
1. URL validation: http/https only, no backslash/tab/CR/LF/NUL or other control
   characters, no embedded credentials, a host is required, bounded length.
2. Deny list: operator-configured domains (and their subdomains) are refused.
3. Address check at connect time: a custom network backend resolves the host, rejects
   the connection if ANY resolved address is private, loopback, link-local, CGNAT,
   multicast, reserved, unspecified, a cloud metadata address, or an IPv6 form that
   embeds one of those (IPv4-mapped, NAT64, 6to4), then connects to exactly the address
   it checked. Validation and connection use the same lookup, so DNS rebinding between
   "check" and "use" is impossible, and the address is pinned for the connection.
   TLS still verifies the certificate against the hostname.
4. Redirects are followed manually (bounded), and every hop repeats steps 1-3.
5. Response size and total time are capped; environment proxies are ignored.
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
import ssl
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin, urlsplit

import certifi
import httpcore
import httpx

MAX_URL_LENGTH = 2048
_CONTROL = re.compile(r"[\x00-\x20\x7f\\]")  # includes space, tab, CR, LF, backslash

# Networks that are never reachable from model-chosen URLs, beyond what
# ipaddress.is_global already excludes. Listed explicitly so the policy is readable.
_BLOCKED_V4 = [
    ipaddress.ip_network(n)
    for n in (
        "0.0.0.0/8",  # "this" network
        "10.0.0.0/8",
        "100.64.0.0/10",  # CGNAT
        "127.0.0.0/8",
        "169.254.0.0/16",  # link-local, incl. 169.254.169.254 metadata
        "172.16.0.0/12",
        "192.0.0.0/24",
        "192.0.2.0/24",
        "192.88.99.0/24",
        "192.168.0.0/16",
        "198.18.0.0/15",
        "198.51.100.0/24",
        "203.0.113.0/24",
        "224.0.0.0/4",  # multicast
        "240.0.0.0/4",  # reserved, incl. broadcast
    )
]
_BLOCKED_V6 = [
    ipaddress.ip_network(n)
    for n in (
        "::/128",
        "::1/128",
        "fc00::/7",  # unique local
        "fe80::/10",  # link-local
        "fec0::/10",  # deprecated site-local
        "ff00::/8",  # multicast
        "100::/64",  # discard
        "2001:db8::/32",  # documentation
        "fd00:ec2::254/128",  # AWS metadata (IPv6)
    )
]
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_NAT64_LOCAL = ipaddress.ip_network("64:ff9b:1::/48")
_6TO4 = ipaddress.ip_network("2002::/16")


_NUMERIC_HOST = re.compile(r"(0x[0-9a-f]+|[0-9]+)(\.(0x[0-9a-f]*|[0-9]*))*\.?", re.I)
_DOTTED_QUAD = re.compile(
    r"(25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])(\.(25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])){3}"
)


class BlockedURLError(ValueError):
    """The URL or the address it resolves to is not allowed."""


def is_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:  # ::ffff:a.b.c.d
            return is_blocked_ip(ip.ipv4_mapped)
        if ip in _NAT64:  # 64:ff9b::a.b.c.d
            return is_blocked_ip(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
        if ip in _NAT64_LOCAL:
            return True
        if ip in _6TO4:  # 2002:aabb:ccdd::/48 embeds a.b.c.d
            return is_blocked_ip(ipaddress.IPv4Address((int(ip) >> 80) & 0xFFFFFFFF))
        if ip.teredo is not None:
            return True
        if any(ip in n for n in _BLOCKED_V6):
            return True
    elif any(ip in n for n in _BLOCKED_V4):
        return True
    return not ip.is_global


def _host_denied(host: str, deny_domains: Iterable[str]) -> bool:
    h = host.lower().rstrip(".")
    for d in deny_domains:
        d = d.lower().strip().lstrip(".").rstrip(".")
        if d and (h == d or h.endswith("." + d)):
            return True
    return False


@dataclass(frozen=True)
class ValidURL:
    url: str
    scheme: str
    host: str
    port: int


def validate_url(url: str, deny_domains: Iterable[str] = ()) -> ValidURL:
    """Check a URL's form before any network activity. Raises BlockedURLError."""
    if not isinstance(url, str) or not url or len(url) > MAX_URL_LENGTH:
        raise BlockedURLError("URL is empty or too long")
    if _CONTROL.search(url):
        raise BlockedURLError("URL contains whitespace, control characters or backslashes")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as exc:
        raise BlockedURLError("URL is malformed") from exc
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        raise BlockedURLError("Only http and https URLs are allowed")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise BlockedURLError("URLs with embedded credentials are not allowed")
    host = (parts.hostname or "").strip()
    if not host:
        raise BlockedURLError("URL has no host")
    if _host_denied(host, deny_domains):
        raise BlockedURLError("This domain is on the deny list")
    # Shorthand numeric IPv4 forms (2130706433, 0x7f.1, 127.1, 0177.0.0.1) mean different
    # things to different resolvers; only canonical dotted-quad literals are accepted.
    if _NUMERIC_HOST.fullmatch(host) and not _DOTTED_QUAD.fullmatch(host):
        raise BlockedURLError("Non-standard numeric addresses are not allowed")
    # A literal IP is checked right away (resolution would return it unchanged).
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None and is_blocked_ip(literal):
        raise BlockedURLError("This address is not reachable from tools")
    return ValidURL(
        url=url, scheme=scheme, host=host, port=port or (443 if scheme == "https" else 80)
    )


Resolver = Callable[[str, int], Awaitable[list[str]]]


async def system_resolver(host: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


class SafeNetworkBackend(httpcore.AsyncNetworkBackend):
    """Resolves, validates and connects in one step (see module docstring, step 3)."""

    def __init__(
        self,
        resolver: Resolver = system_resolver,
        inner: httpcore.AsyncNetworkBackend | None = None,
    ) -> None:
        self._resolve = resolver
        self._inner = inner or httpcore.AnyIOBackend()
        self.connected: list[tuple[str, str, int]] = []  # (host, ip, port), for tests/audit

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,  # noqa: ASYNC109 - signature fixed by httpcore
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        try:
            addrs = await self._resolve(host, port)
        except OSError as exc:
            raise BlockedURLError(f"Could not resolve {host}") from exc
        ips = []
        for a in addrs:
            try:
                ips.append(ipaddress.ip_address(a.split("%", 1)[0]))
            except ValueError as exc:
                raise BlockedURLError("Resolver returned an invalid address") from exc
        if not ips:
            raise BlockedURLError(f"Could not resolve {host}")
        if any(is_blocked_ip(ip) for ip in ips):
            raise BlockedURLError("This address is not reachable from tools")
        ip = str(ips[0])
        self.connected.append((host, ip, port))
        return await self._inner.connect_tcp(
            ip, port, timeout=timeout, local_address=local_address, socket_options=socket_options
        )

    async def connect_unix_socket(self, *args: Any, **kwargs: Any) -> httpcore.AsyncNetworkStream:
        raise BlockedURLError("Unix sockets are not allowed")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


class _SafeTransport(httpx.AsyncHTTPTransport):
    def __init__(self, backend: SafeNetworkBackend) -> None:
        super().__init__(trust_env=False)
        # Replace the pool so every connection goes through the validating backend.
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=ssl.create_default_context(cafile=certifi.where()),
            max_connections=4,
            max_keepalive_connections=0,
            network_backend=backend,
        )


@dataclass
class FetchResult:
    url: str  # final URL after redirects
    status: int
    content_type: str
    body: bytes
    truncated: bool


@dataclass
class FetchPolicy:
    deny_domains: tuple[str, ...] = ()
    max_bytes: int = 2_000_000
    timeout_seconds: float = 15.0
    max_redirects: int = 5
    user_agent: str = "VeroFetch/0.1 (+self-hosted assistant)"


async def safe_fetch(
    url: str,
    policy: FetchPolicy,
    backend: SafeNetworkBackend | None = None,
) -> FetchResult:
    """GET a URL under the SSRF policy. Raises BlockedURLError or httpx errors."""
    backend = backend or SafeNetworkBackend()
    deadline = time.monotonic() + policy.timeout_seconds
    current = validate_url(url, policy.deny_domains)
    async with httpx.AsyncClient(
        transport=_SafeTransport(backend),
        follow_redirects=False,
        trust_env=False,
        headers={"user-agent": policy.user_agent, "accept": "text/html,text/plain,*/*;q=0.5"},
    ) as client:
        for _hop in range(policy.max_redirects + 1):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise httpx.TimeoutException("fetch timed out")
            async with asyncio.timeout(remaining):
                async with client.stream(
                    "GET", current.url, timeout=httpx.Timeout(remaining)
                ) as resp:
                    if resp.status_code in (301, 302, 303, 307, 308):
                        loc = resp.headers.get("location")
                        if not loc:
                            raise BlockedURLError("Redirect without a location")
                        current = validate_url(urljoin(current.url, loc), policy.deny_domains)
                        continue
                    body = bytearray()
                    truncated = False
                    async for chunk in resp.aiter_bytes():
                        body.extend(chunk)
                        if len(body) > policy.max_bytes:
                            del body[policy.max_bytes :]
                            truncated = True
                            break
                    return FetchResult(
                        url=current.url,
                        status=resp.status_code,
                        content_type=resp.headers.get("content-type", ""),
                        body=bytes(body),
                        truncated=truncated,
                    )
        raise BlockedURLError("Too many redirects")


def safe_transport(backend: SafeNetworkBackend | None = None) -> httpx.AsyncBaseTransport:
    """An httpx transport that only connects to public addresses (for POSTs to services
    whose URL came from outside, such as Web Push endpoints)."""
    return _SafeTransport(backend or SafeNetworkBackend())
