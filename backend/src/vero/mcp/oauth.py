"""Signing in to a remote MCP connection with OAuth (authorization code + PKCE).

The MCP SDK runs the protocol (discovery, client registration, PKCE, token refresh).
Vero supplies:
  * storage: tokens and the client registration, encrypted with the server's secret key;
  * the redirect step: the sign-in address is shown to the owner in Settings, who opens it;
  * the callback step: the authorization server sends the browser back to
    <public origin>/api/mcp/oauth/callback, which hands the code to the waiting flow.
    Only a callback whose `state` matches the flow in progress (and from the signed-in
    owner) is accepted.
"""

from __future__ import annotations

import asyncio
from typing import Any

from sqlalchemy import select

from vero.db import Database
from vero.models import McpCredential
from vero.security.crypto import DecryptionError, SecretBox

SIGN_IN_SECONDS = 600.0


class DbTokenStorage:
    """The SDK's TokenStorage, kept in the mcp_credentials table (encrypted)."""

    def __init__(self, db: Database, box: SecretBox, server: str) -> None:
        self.db, self.box, self.server = db, box, server

    def _read(self, field: str) -> str | None:
        with self.db.session() as s:
            row = s.get(McpCredential, self.server)
            raw = getattr(row, field) if row is not None else None
        if not raw:
            return None
        try:
            return self.box.decrypt(raw)
        except DecryptionError:
            return None  # key changed: sign in again

    def _write(self, field: str, value: str) -> None:
        with self.db.session() as s:
            row = s.get(McpCredential, self.server)
            if row is None:
                row = McpCredential(server=self.server)
                s.add(row)
            setattr(row, field, self.box.encrypt(value))
            s.commit()

    async def get_tokens(self) -> Any:
        from mcp.shared.auth import OAuthToken

        raw = await asyncio.to_thread(self._read, "tokens")
        return OAuthToken.model_validate_json(raw) if raw else None

    async def set_tokens(self, tokens: Any) -> None:
        await asyncio.to_thread(self._write, "tokens", tokens.model_dump_json())

    async def get_client_info(self) -> Any:
        from mcp.shared.auth import OAuthClientInformationFull

        raw = await asyncio.to_thread(self._read, "client_info")
        return OAuthClientInformationFull.model_validate_json(raw) if raw else None

    async def set_client_info(self, client_info: Any) -> None:
        await asyncio.to_thread(self._write, "client_info", client_info.model_dump_json())


def has_tokens(db: Database, server: str) -> bool:
    with db.session() as s:
        row = s.get(McpCredential, server)
        return row is not None and bool(row.tokens)


def forget(db: Database, server: str) -> None:
    with db.session() as s:
        row = s.get(McpCredential, server)
        if row is not None:
            s.delete(row)
            s.commit()


def known_servers(db: Database) -> set[str]:
    with db.session() as s:
        return set(s.scalars(select(McpCredential.server)))
