"""Encryption for secrets stored in the database (Fernet: AES-128-CBC + HMAC-SHA256).

The key comes from VERO_SECRET_KEY. If that is unset, a key is generated once into
<data_dir>/secret.key with owner-only permissions, so a quickstart works without extra
steps. Setting the env var keeps the key out of the data volume (and out of DB backups
that copy the whole volume), which is the stronger setup.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from vero.config import Settings

log = logging.getLogger("vero.crypto")


class DecryptionError(RuntimeError):
    """A stored secret could not be decrypted (wrong key or tampered value)."""


class SecretBox:
    def __init__(self, key: bytes) -> None:
        try:
            self._fernet = Fernet(key)
        except (ValueError, TypeError) as exc:
            raise ValueError(
                "VERO_SECRET_KEY is not a valid Fernet key (32 url-safe base64 bytes). "
                'Generate one with: python -c "from cryptography.fernet import Fernet; '
                'print(Fernet.generate_key().decode())"'
            ) from exc

    def encrypt(self, plaintext: str) -> str:
        return self._fernet.encrypt(plaintext.encode()).decode()

    def decrypt(self, token: str) -> str:
        try:
            return self._fernet.decrypt(token.encode()).decode()
        except InvalidToken as exc:
            raise DecryptionError("stored secret cannot be decrypted") from exc


def _key_file(path: Path) -> bytes:
    if path.exists():
        return path.read_bytes().strip()
    key = Fernet.generate_key()
    # O_EXCL: never overwrite a key that appeared concurrently; 0600: owner-only.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(key)
    log.warning(
        "Generated a new encryption key at %s. Back it up: without it, stored 2FA secrets "
        "cannot be read. Set VERO_SECRET_KEY to keep the key outside the data directory.",
        path,
    )
    return key


def load_secret_box(settings: Settings) -> SecretBox:
    if settings.secret_key is not None:
        return SecretBox(settings.secret_key.get_secret_value().encode())
    return SecretBox(_key_file(settings.data_dir / "secret.key"))
