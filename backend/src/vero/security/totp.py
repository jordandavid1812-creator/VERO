"""Time-based one-time passwords (RFC 6238, HMAC-SHA1, 30 s steps, 6 digits) and
single-use recovery codes. Implemented on the standard library; tested against the
RFC 6238 appendix B vectors."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote, urlencode

STEP_SECONDS = 30
DIGITS = 6
# Accept the previous and next step too, to tolerate small clock drift.
DRIFT_STEPS = 1
RECOVERY_CODE_COUNT = 10
_RECOVERY_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"  # no 0/o/1/i/l look-alikes


def new_secret() -> str:
    """A 160-bit secret, base32 without padding (what authenticator apps expect)."""
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _key(secret_b32: str) -> bytes:
    s = secret_b32.strip().replace(" ", "").upper()
    return base64.b32decode(s + "=" * (-len(s) % 8))


def hotp(key: bytes, counter: int, digits: int = DIGITS, digest: str = "sha1") -> str:
    mac = hmac.new(key, struct.pack(">Q", counter), digest).digest()
    offset = mac[-1] & 0x0F
    value = struct.unpack(">I", mac[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(value % 10**digits).zfill(digits)


def current_step(now: float | None = None) -> int:
    return int((time.time() if now is None else now) // STEP_SECONDS)


def code_at(secret_b32: str, step: int) -> str:
    return hotp(_key(secret_b32), step)


def verify(
    secret_b32: str, code: str, *, last_used_step: int | None, now: float | None = None
) -> int | None:
    """Return the matched time step, or None.

    A code for a step at or before `last_used_step` is rejected, so a code that was
    already used (or an older one) can never be replayed.
    """
    code = code.strip().replace(" ", "")
    if len(code) != DIGITS or not code.isdigit():
        return None
    key = _key(secret_b32)
    now_step = current_step(now)
    matched: int | None = None
    for step in range(now_step - DRIFT_STEPS, now_step + DRIFT_STEPS + 1):
        # Check every candidate (no early exit) so timing does not reveal which matched.
        if hmac.compare_digest(hotp(key, step), code) and matched is None:
            matched = step
    if matched is None or (last_used_step is not None and matched <= last_used_step):
        return None
    return matched


def provisioning_uri(secret_b32: str, account: str, issuer: str = "Vero") -> str:
    label = quote(f"{issuer}:{account}")
    query = urlencode(
        {"secret": secret_b32, "issuer": issuer, "digits": DIGITS, "period": STEP_SECONDS}
    )
    return f"otpauth://totp/{label}?{query}"


# -- recovery codes ---------------------------------------------------------------------
def _normalize_recovery(code: str) -> str:
    return code.strip().lower().replace("-", "").replace(" ", "")


def hash_recovery(code: str) -> str:
    # Codes carry ~50 bits of randomness and are single use, so a fast hash is fine.
    return hashlib.sha256(_normalize_recovery(code).encode()).hexdigest()


def new_recovery_codes(n: int = RECOVERY_CODE_COUNT) -> list[str]:
    def one() -> str:
        raw = "".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(10))
        return f"{raw[:5]}-{raw[5:]}"

    return [one() for _ in range(n)]


def use_recovery_code(stored_hashes: list[str], code: str) -> list[str] | None:
    """If `code` matches, return the remaining hashes (code consumed); else None."""
    if not _normalize_recovery(code):
        return None
    h = hash_recovery(code)
    found = False
    for stored in stored_hashes:
        if hmac.compare_digest(stored, h):
            found = True
    if not found:
        return None
    return [s for s in stored_hashes if s != h]
