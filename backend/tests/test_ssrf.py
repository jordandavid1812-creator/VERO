"""SSRF defenses of web_fetch: URL validation, address blocking (IPv4, IPv6, mapped
forms), redirects to internal hosts, DNS rebinding, deny list, and size/time caps.

A real HTTP server runs on 127.0.0.1. The "internet" is simulated by a resolver that
maps test hostnames to public IPs and an inner network backend that routes connections
for those public IPs to the local server. Every connection still passes through the
real SafeNetworkBackend checks.
"""

from __future__ import annotations

import ipaddress
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpcore
import pytest

from vero.net.ssrf import (
    BlockedURLError,
    FetchPolicy,
    SafeNetworkBackend,
    is_blocked_ip,
    safe_fetch,
    validate_url,
)

PUBLIC_IP = "93.184.216.34"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args: Any) -> None:
        pass

    def do_GET(self) -> None:
        path = self.path
        if path.startswith("/redirect?to="):
            self.send_response(302)
            self.send_header("Location", path.split("=", 1)[1])
            self.end_headers()
        elif path == "/big":
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"x" * 300_000)
        elif path == "/slow":
            time.sleep(2)
            self.send_response(200)
            self.end_headers()
        else:
            body = (
                b"<html><head><title>Hello page</title><script>alert(1)</script></head>"
                b"<body><h1>Welcome</h1><p>Public content.</p></body></html>"
            )
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)


@pytest.fixture(scope="module")
def server() -> Iterator[int]:
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield srv.server_address[1]
    srv.shutdown()


class RouteToLocal(httpcore.AsyncNetworkBackend):
    """Simulated internet: connections to PUBLIC_IP reach the local test server."""

    def __init__(self, port: int) -> None:
        self.port = port
        self.inner = httpcore.AnyIOBackend()

    async def connect_tcp(self, host: str, port: int, **kw: Any) -> httpcore.AsyncNetworkStream:
        assert host == PUBLIC_IP, f"connection attempted to non-public {host}"
        return await self.inner.connect_tcp("127.0.0.1", self.port, **kw)

    async def sleep(self, seconds: float) -> None:
        await self.inner.sleep(seconds)


def backend(port: int, dns: dict[str, list[str] | list[list[str]]]) -> SafeNetworkBackend:
    calls: dict[str, int] = {}

    async def resolve(host: str, _port: int) -> list[str]:
        if host not in dns:
            raise OSError("NXDOMAIN")
        answers = dns[host]
        if answers and isinstance(answers[0], list):  # sequence of answers over time
            i = calls.get(host, 0)
            calls[host] = i + 1
            return list(answers[min(i, len(answers) - 1)])  # type: ignore[arg-type]
        return list(answers)  # type: ignore[arg-type]

    return SafeNetworkBackend(resolver=resolve, inner=RouteToLocal(port))


POLICY = FetchPolicy(timeout_seconds=5)


# -- URL validation --------------------------------------------------------------------
@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "gopher://example.com/",
        "ftp://example.com/",
        "javascript:alert(1)",
        "http://exa\\mple.com/",
        "http://example.com/\tx",
        "http://example.com/\r\nHost: evil",
        "http://example.com/\nx",
        "http://exa mple.com/",
        "http://user:pw@example.com/",
        "http://@example.com/",
        "http:///nohost",
        "http://127.0.0.1/",
        "http://[::1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/",
        "http://100.64.0.1/",
        "http://0.0.0.0/",
        "http://example.com:99999/",
        "http://2130706433/",
        "http://0x7f000001/",
        "http://0x7f.1/",
        "http://127.1/",
        "http://0177.0.0.1/",
        "http://127.000.000.001/",
        "",
        "http://" + "a" * 3000 + ".com/",
    ],
)
def test_validate_url_rejects(url: str) -> None:
    with pytest.raises(BlockedURLError):
        validate_url(url)


def test_validate_url_accepts_normal_urls() -> None:
    v = validate_url("https://Example.com/a?b=c#d")
    assert (v.scheme, v.host, v.port) == ("https", "example.com", 443)
    assert validate_url("http://example.com:8080/").port == 8080


def test_deny_list_includes_subdomains() -> None:
    for url in ("https://evil.test/", "https://a.b.evil.test/x"):
        with pytest.raises(BlockedURLError, match="deny list"):
            validate_url(url, ["evil.test"])
    validate_url("https://notevil.test/", ["evil.test"])


@pytest.mark.parametrize(
    "ip",
    [
        "127.0.0.1", "127.255.255.254", "10.1.2.3", "172.16.0.1", "172.31.255.255",
        "192.168.1.1", "169.254.169.254", "100.64.0.1", "100.127.255.254", "0.0.0.0",  # noqa: S104
        "255.255.255.255", "224.0.0.1", "198.18.0.1", "192.0.2.1",
        "::1", "::", "fe80::1", "fc00::1", "fd12:3456::1", "ff02::1",
        "::ffff:127.0.0.1", "::ffff:10.0.0.1", "::ffff:169.254.169.254",
        "64:ff9b::7f00:1", "64:ff9b::a9fe:a9fe", "2002:7f00:1::1", "2002:a00:1::1",
        "2001:db8::1", "fd00:ec2::254", "2001::1",
    ],
)  # fmt: skip
def test_blocked_ips(ip: str) -> None:
    assert is_blocked_ip(ipaddress.ip_address(ip))


@pytest.mark.parametrize(
    "ip", ["93.184.216.34", "1.1.1.1", "8.8.8.8", "2606:4700:4700::1111", "::ffff:8.8.8.8"]
)
def test_public_ips_allowed(ip: str) -> None:
    assert not is_blocked_ip(ipaddress.ip_address(ip))


# -- fetching ----------------------------------------------------------------------------
async def test_fetch_public_page_and_pinned_ip(server: int) -> None:
    b = backend(server, {"example.test": [PUBLIC_IP]})
    res = await safe_fetch(f"http://example.test:{server}/", POLICY, backend=b)
    assert res.status == 200 and b"Public content" in res.body
    # The connection went to exactly the address that was validated.
    assert b.connected == [("example.test", PUBLIC_IP, server)]


async def test_hostname_resolving_to_loopback_is_blocked(server: int) -> None:
    b = backend(server, {"sneaky.test": ["127.0.0.1"]})
    with pytest.raises(BlockedURLError):
        await safe_fetch(f"http://sneaky.test:{server}/", POLICY, backend=b)
    assert b.connected == []


async def test_mixed_dns_answers_are_blocked(server: int) -> None:
    b = backend(server, {"mixed.test": [PUBLIC_IP, "10.0.0.7"]})
    with pytest.raises(BlockedURLError):
        await safe_fetch(f"http://mixed.test:{server}/", POLICY, backend=b)


@pytest.mark.parametrize(
    "target",
    [
        "http://127.0.0.1:{port}/",
        "http://localhost.test:{port}/",
        "http://[::1]:{port}/",
        "http://169.254.169.254/latest/meta-data/",
        "file:///etc/passwd",
    ],
)
async def test_redirect_to_internal_is_blocked(server: int, target: str) -> None:
    b = backend(server, {"example.test": [PUBLIC_IP], "localhost.test": ["127.0.0.1"]})
    url = f"http://example.test:{server}/redirect?to={target.format(port=server)}"
    with pytest.raises(BlockedURLError):
        await safe_fetch(url, POLICY, backend=b)
    # Only the first (public) hop ever connected.
    assert [ip for _, ip, _ in b.connected] == [PUBLIC_IP]


async def test_dns_rebinding_is_blocked(server: int) -> None:
    # First lookup: public. Second lookup (after a same-host redirect): loopback.
    b = backend(server, {"rebind.test": [[PUBLIC_IP], ["127.0.0.1"]]})
    url = f"http://rebind.test:{server}/redirect?to=/secret"
    with pytest.raises(BlockedURLError):
        await safe_fetch(url, POLICY, backend=b)
    assert [ip for _, ip, _ in b.connected] == [PUBLIC_IP]


async def test_too_many_redirects(server: int) -> None:
    b = backend(server, {"example.test": [PUBLIC_IP]})
    loop_url = f"http://example.test:{server}/redirect?to=/redirect?to=/redirect?to=/x"
    with pytest.raises(BlockedURLError, match="redirects"):
        await safe_fetch(loop_url, FetchPolicy(max_redirects=1, timeout_seconds=5), backend=b)


async def test_response_size_is_capped(server: int) -> None:
    b = backend(server, {"example.test": [PUBLIC_IP]})
    res = await safe_fetch(
        f"http://example.test:{server}/big", FetchPolicy(max_bytes=10_000), backend=b
    )
    assert len(res.body) == 10_000 and res.truncated


async def test_fetch_times_out(server: int) -> None:
    import httpx

    b = backend(server, {"example.test": [PUBLIC_IP]})
    with pytest.raises((httpx.TimeoutException, TimeoutError)):
        await safe_fetch(
            f"http://example.test:{server}/slow", FetchPolicy(timeout_seconds=0.5), backend=b
        )


async def test_real_resolver_blocks_localhost() -> None:
    # With the real OS resolver, "localhost" resolves to loopback and is refused.
    with pytest.raises(BlockedURLError):
        await safe_fetch("http://localhost/", FetchPolicy(timeout_seconds=5))
