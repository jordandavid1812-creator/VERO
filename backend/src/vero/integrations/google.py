"""Google (Gmail and Calendar) for one user: sign-in, tokens, and the few API calls Vero needs.

Security:
- OAuth 2.0 authorization code with PKCE (S256) and a one-time `state` bound to the signed-in
  user, valid for 10 minutes. Only the scopes for what the user picked are requested; the
  scopes Google actually granted are stored and decide which tools exist.
- Tokens are encrypted with the server's secret key (Fernet) and only ever used here, on the
  server; the browser never sees them. Access tokens are refreshed server-side.
- Disconnecting revokes the token at Google, then deletes it.
- Every call goes to fixed Google hosts over HTTPS; nothing the model writes becomes a URL.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from vero.config import Settings
from vero.models import ConnectedAccount, OAuthState

__all__ = ["OAuthState"]
from vero.security.crypto import DecryptionError, SecretBox
from vero.services import connectors
from vero.services.connectors import new_expiry

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105 (an address, not a secret)
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me"
CALENDAR = "https://www.googleapis.com/calendar/v3/calendars/primary"

IDENTITY = ("openid", "email")
SCOPES = {
    # Read and search mail; write drafts and send (sending always needs the user's approval).
    "email": (
        "https://www.googleapis.com/auth/gmail.readonly",
        "https://www.googleapis.com/auth/gmail.compose",
    ),
    # Events on the user's calendars (list and create); no calendar settings or sharing.
    "calendar": ("https://www.googleapis.com/auth/calendar.events",),
    # Read-only copy of chosen Drive folders into a knowledge base (see integrations/sync.py).
    "drive": ("https://www.googleapis.com/auth/drive.readonly",),
}
STATE_TTL = timedelta(minutes=10)
MAX_DOWNLOAD = 10_000_000
TIMEOUT = 20.0


class GoogleError(RuntimeError):
    pass


class NotConnectedError(GoogleError):
    pass


def configured(settings: Settings) -> bool:
    return bool(settings.google_client_id and settings.google_client_secret)


def redirect_uri(settings: Settings) -> str:
    return f"{settings.public_origin.rstrip('/')}/api/integrations/google/callback"


def requested_scopes(services: list[str]) -> list[str]:
    scopes = list(IDENTITY)
    for s in services:
        if s not in SCOPES:
            raise GoogleError(f"Unknown service: {s}")
        scopes += SCOPES[s]
    return scopes


def services_of(scopes: list[str]) -> list[str]:
    """Which services the granted scopes fully cover."""
    have = set(scopes)
    return [s for s, needed in SCOPES.items() if set(needed) <= have]


def _hash(state: str) -> str:
    return hashlib.sha256(state.encode()).hexdigest()


# -- sign-in ----------------------------------------------------------------------------------
def start(
    db: Session, settings: Settings, box: SecretBox, user_id: str, services: list[str]
) -> str:
    """The Google sign-in address for this user and these services."""
    if not configured(settings):
        raise GoogleError("Google isn't set up on this server.")
    if not services:
        raise GoogleError("Pick email, calendar or both.")
    scopes = requested_scopes(services)
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=")
    now = datetime.now(UTC)
    for old in db.scalars(select(OAuthState).where(OAuthState.expires_at < now)):
        db.delete(old)
    db.add(
        OAuthState(
            id=_hash(state),
            user_id=user_id,
            provider="google",
            verifier=box.encrypt(verifier),
            scopes=scopes,
            expires_at=now + STATE_TTL,
        )
    )
    params = {
        "client_id": settings.google_client_id,
        "redirect_uri": redirect_uri(settings),
        "response_type": "code",
        "scope": " ".join(scopes),
        "state": state,
        "code_challenge": challenge.decode(),
        "code_challenge_method": "S256",
        "access_type": "offline",  # a refresh token, kept on the server
        "prompt": "consent",
        "include_granted_scopes": "false",  # only what is asked now
    }
    return f"{AUTH_URL}?{urlencode(params)}"


def _client(transport: httpx.AsyncBaseTransport | None) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=transport, timeout=TIMEOUT, trust_env=False)


def _email_from_id_token(token: str | None) -> str | None:
    # Received straight from Google's token endpoint over TLS: read, not re-verified.
    if not token or token.count(".") != 2:
        return None
    payload = token.split(".")[1]
    try:
        data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except ValueError:
        return None
    email = data.get("email")
    return str(email)[:320] if isinstance(email, str) else None


async def finish(
    db: Session,
    settings: Settings,
    box: SecretBox,
    user_id: str,
    state: str,
    code: str,
    transport: httpx.AsyncBaseTransport | None = None,
) -> ConnectedAccount:
    """Check the state, swap the code for tokens and keep them (encrypted)."""
    row = db.get(OAuthState, _hash(state or ""))
    if row is None or row.user_id != user_id or row.provider != "google":
        raise GoogleError("This sign-in link isn't valid. Start again from Settings.")
    db.delete(row)  # one use only
    db.flush()
    expires = row.expires_at if row.expires_at.tzinfo else row.expires_at.replace(tzinfo=UTC)
    if expires < datetime.now(UTC):
        raise GoogleError("This sign-in took too long. Start again from Settings.")
    try:
        verifier = box.decrypt(row.verifier)
    except DecryptionError:
        raise GoogleError("This sign-in can't be finished. Start again from Settings.") from None
    secret = settings.google_client_secret
    async with _client(transport) as http:
        r = await http.post(
            TOKEN_URL,
            data={
                "code": code,
                "client_id": settings.google_client_id,
                "client_secret": secret.get_secret_value() if secret else "",
                "redirect_uri": redirect_uri(settings),
                "grant_type": "authorization_code",
                "code_verifier": verifier,
            },
        )
    if r.status_code != 200:
        raise GoogleError("Google refused the sign-in.")
    tok = r.json()
    granted = str(tok.get("scope") or "").split()
    asked = set(row.scopes)
    granted = [s for s in granted if s in asked]  # never keep more than was asked for
    if not tok.get("access_token") or not services_of(granted):
        raise GoogleError("Google didn't grant the access needed. Tick the boxes when asked.")
    account = db.scalar(
        select(ConnectedAccount).where(
            ConnectedAccount.user_id == user_id, ConnectedAccount.provider == "google"
        )
    )
    old_refresh = None
    if account is None:
        account = ConnectedAccount(user_id=user_id, provider="google")
        db.add(account)
    elif account.tokens:
        try:
            old_refresh = json.loads(box.decrypt(account.tokens)).get("refresh_token")
        except (DecryptionError, ValueError):
            old_refresh = None
    account.email = _email_from_id_token(tok.get("id_token"))
    account.scopes = granted
    account.expires_at = new_expiry(settings)
    account.tokens = box.encrypt(
        json.dumps(
            {
                "access_token": tok["access_token"],
                "refresh_token": tok.get("refresh_token") or old_refresh,
                "expires_at": (
                    datetime.now(UTC) + timedelta(seconds=int(tok.get("expires_in", 3600)))
                ).isoformat(),
            }
        )
    )
    db.flush()
    return account


def get_account(db: Session, user_id: str) -> ConnectedAccount | None:
    return db.scalar(
        select(ConnectedAccount).where(
            ConnectedAccount.user_id == user_id, ConnectedAccount.provider == "google"
        )
    )


async def disconnect(
    db: Session,
    box: SecretBox,
    user_id: str,
    transport: httpx.AsyncBaseTransport | None = None,
) -> bool:
    """Revoke at Google, then forget the tokens. True if Google confirmed the revocation."""
    account = get_account(db, user_id)
    if account is None:
        return True
    revoked = False
    try:
        tokens = json.loads(box.decrypt(account.tokens or ""))
    except (DecryptionError, ValueError):
        tokens = {}
    token = tokens.get("refresh_token") or tokens.get("access_token")
    if token:
        try:
            async with _client(transport) as http:
                r = await http.post(REVOKE_URL, data={"token": token})
            revoked = r.status_code == 200
        except httpx.HTTPError:
            revoked = False
    db.delete(account)
    db.flush()
    return revoked


# -- calling Google ---------------------------------------------------------------------------
@dataclass
class Google:
    """Authorised calls for one user (refreshes the access token when needed)."""

    db: Any  # vero.db.Database
    settings: Settings
    box: SecretBox
    user_id: str
    transport: httpx.AsyncBaseTransport | None = None

    def _load(self) -> tuple[dict[str, Any], list[str]]:
        with self.db.session() as s:
            account = get_account(s, self.user_id)
            if account is None or not account.tokens:
                raise NotConnectedError("Google isn't connected. Connect it in Settings.")
            try:
                connectors.check(account, self.settings, "Google")
            except connectors.ConnectionExpiredError as exc:
                raise NotConnectedError(str(exc)) from None
            s.commit()
            try:
                return json.loads(self.box.decrypt(account.tokens)), list(account.scopes or [])
            except (DecryptionError, ValueError):
                raise NotConnectedError("Reconnect Google in Settings.") from None

    def _save(self, tokens: dict[str, Any]) -> None:
        with self.db.session() as s:
            account = get_account(s, self.user_id)
            if account is not None:
                account.tokens = self.box.encrypt(json.dumps(tokens))
                s.commit()

    async def _token(self, http: httpx.AsyncClient, need: str) -> str:
        tokens, scopes = self._load()
        if need not in services_of(scopes):
            raise NotConnectedError(f"Google {need} isn't connected. Connect it in Settings.")
        expires = datetime.fromisoformat(tokens.get("expires_at") or "1970-01-01T00:00:00+00:00")
        if expires - timedelta(seconds=60) > datetime.now(UTC):
            return str(tokens["access_token"])
        if not tokens.get("refresh_token"):
            raise NotConnectedError("Google sign-in expired. Reconnect it in Settings.")
        secret = self.settings.google_client_secret
        r = await http.post(
            TOKEN_URL,
            data={
                "client_id": self.settings.google_client_id,
                "client_secret": secret.get_secret_value() if secret else "",
                "refresh_token": tokens["refresh_token"],
                "grant_type": "refresh_token",
            },
        )
        if r.status_code != 200:
            raise NotConnectedError("Google sign-in expired or was revoked. Reconnect it.")
        tok = r.json()
        tokens["access_token"] = tok["access_token"]
        tokens["expires_at"] = (
            datetime.now(UTC) + timedelta(seconds=int(tok.get("expires_in", 3600)))
        ).isoformat()
        self._save(tokens)
        return str(tok["access_token"])

    async def call(self, need: str, method: str, url: str, **kw: Any) -> dict[str, Any]:
        async with _client(self.transport) as http:
            token = await self._token(http, need)
            r = await http.request(method, url, headers={"authorization": f"Bearer {token}"}, **kw)
        if r.status_code == 401:
            raise NotConnectedError("Google refused the sign-in. Reconnect it in Settings.")
        if r.status_code >= 400:
            raise GoogleError(f"Google answered HTTP {r.status_code}.")
        return dict(r.json()) if r.content else {}

    async def download(self, need: str, url: str, **kw: Any) -> bytes:
        """A file's bytes (capped at MAX_DOWNLOAD)."""
        async with _client(self.transport) as http:
            token = await self._token(http, need)
            headers = {"authorization": f"Bearer {token}"}
            async with http.stream("GET", url, headers=headers, **kw) as r:
                if r.status_code == 401:
                    raise NotConnectedError("Google refused the sign-in. Reconnect it in Settings.")
                if r.status_code >= 400:
                    raise GoogleError(f"Google answered HTTP {r.status_code}.")
                body = bytearray()
                async for chunk in r.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > MAX_DOWNLOAD:
                        raise GoogleError("The file is too large to copy.")
                return bytes(body)
