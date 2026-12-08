"""Web Push, written from the standards: message encryption (RFC 8291 with the aes128gcm
content coding of RFC 8188) and VAPID sender identification (RFC 8292).

The push service (Google, Mozilla, Apple, Microsoft) only ever sees ciphertext; it can't read
a notification. Subscriptions are accepted only for those services' hosts over HTTPS, and
every POST goes through the SSRF-safe transport, so a forged "subscription" can't make Vero
call an address inside the network.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import struct
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

RECORD_SIZE = 4096
MAX_PAYLOAD = 3000  # well inside one record and every service's limit

# Push services of the browsers people use. Anything else is refused.
PUSH_HOSTS = (
    "fcm.googleapis.com",
    "updates.push.services.mozilla.com",
    "push.services.mozilla.com",
    "web.push.apple.com",
    "api.push.apple.com",
    "notify.windows.com",
)


class PushError(Exception):
    pass


class SubscriptionGone(PushError):
    """The browser unsubscribed or the subscription expired (404/410): delete it."""


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64u(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def allowed_endpoint(url: str) -> bool:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or parts.port not in (None, 443) or parts.username:
        return False
    return any(host == h or host.endswith("." + h) for h in PUSH_HOSTS)


def _hmac(key: bytes, data: bytes) -> bytes:
    return hmac.new(key, data, hashlib.sha256).digest()


def _public_bytes(key: ec.EllipticCurvePublicKey) -> bytes:
    return key.public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )


def encrypt(
    payload: bytes,
    ua_public: bytes,
    auth_secret: bytes,
    *,
    salt: bytes | None = None,
    sender_private: ec.EllipticCurvePrivateKey | None = None,
) -> bytes:
    """One aes128gcm record for the browser that owns ua_public/auth_secret (RFC 8291 §3)."""
    if len(payload) > MAX_PAYLOAD:
        raise PushError("Notification too large")
    if len(auth_secret) != 16 or len(ua_public) != 65 or ua_public[0] != 4:
        raise PushError("Bad subscription keys")
    receiver = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_public)
    sender = sender_private or ec.generate_private_key(ec.SECP256R1())
    as_public = _public_bytes(sender.public_key())
    ecdh = sender.exchange(ec.ECDH(), receiver)
    # IKM = HKDF(auth_secret, ecdh, "WebPush: info" || 0 || ua_public || as_public, 32)
    prk_key = _hmac(auth_secret, ecdh)
    ikm = _hmac(prk_key, b"WebPush: info\x00" + ua_public + as_public + b"\x01")
    salt = salt or os.urandom(16)
    prk = _hmac(salt, ikm)
    cek = _hmac(prk, b"Content-Encoding: aes128gcm\x00\x01")[:16]
    nonce = _hmac(prk, b"Content-Encoding: nonce\x00\x01")[:12]
    # The last (only) record ends with the delimiter 0x02 and no padding.
    ciphertext = AESGCM(cek).encrypt(nonce, payload + b"\x02", None)
    header = salt + struct.pack("!IB", RECORD_SIZE, len(as_public)) + as_public
    return header + ciphertext


@dataclass
class Vapid:
    private: ec.EllipticCurvePrivateKey
    subject: str

    @property
    def public_key(self) -> str:
        """What the browser needs to subscribe (applicationServerKey)."""
        return b64u(_public_bytes(self.private.public_key()))

    def header(self, endpoint: str, now: float | None = None) -> str:
        parts = urlsplit(endpoint)
        claims = {
            "aud": f"{parts.scheme}://{parts.netloc}",
            "exp": int((now or time.time()) + 12 * 3600),
            "sub": self.subject,
        }
        head = b64u(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
        body = b64u(json.dumps(claims, separators=(",", ":")).encode())
        signing_input = f"{head}.{body}".encode()
        r, s = decode_dss_signature(self.private.sign(signing_input, ec.ECDSA(hashes.SHA256())))
        sig = r.to_bytes(32, "big") + s.to_bytes(32, "big")
        return f"vapid t={head}.{body}.{b64u(sig)}, k={self.public_key}"


def load_vapid(key_path: Path, subject: str) -> Vapid:
    """The server's VAPID key, made on first use and kept next to the other secrets (0600)."""
    if key_path.exists():
        key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
        if not isinstance(key, ec.EllipticCurvePrivateKey):
            raise PushError("VAPID key has the wrong type")
        return Vapid(key, subject)
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    key_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(pem)
    return Vapid(key, subject)


async def send(
    vapid: Vapid,
    endpoint: str,
    p256dh: str,
    auth: str,
    payload: dict[str, str],
    transport: httpx.AsyncBaseTransport,
    ttl: int = 24 * 3600,
) -> None:
    if not allowed_endpoint(endpoint):
        raise PushError("Not a known push service")
    try:
        body = encrypt(json.dumps(payload).encode(), unb64u(p256dh), unb64u(auth))
    except ValueError:
        raise PushError("Bad subscription keys") from None
    headers = {
        "authorization": vapid.header(endpoint),
        "content-encoding": "aes128gcm",
        "content-type": "application/octet-stream",
        "ttl": str(ttl),
        "urgency": "normal",
    }
    try:
        async with httpx.AsyncClient(
            transport=transport, timeout=15.0, follow_redirects=False, trust_env=False
        ) as c:
            r = await c.post(endpoint, content=body, headers=headers)
    except httpx.HTTPError as exc:
        raise PushError(f"Push service unreachable ({type(exc).__name__})") from None
    if r.status_code in (404, 410):
        raise SubscriptionGone("Subscription expired")
    if r.status_code >= 300:
        raise PushError(f"Push service refused ({r.status_code})")
