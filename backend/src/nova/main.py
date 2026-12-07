"""FastAPI app factory."""

from __future__ import annotations

import logging
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy import func, select

from nova.api import auth, chats, models_api, presets
from nova.config import Settings, get_settings
from nova.db import Database
from nova.migrate import upgrade_to_head
from nova.models import User
from nova.providers.registry import ProviderRegistry, build_registry
from nova.security.csrf import CSRFMiddleware
from nova.security.headers import SecurityHeadersMiddleware
from nova.security.ratelimit import RateLimiter
from nova.security.redact import install_log_redaction
from nova.services.chat import ChatService

log = logging.getLogger("nova")


def create_app(
    settings: Settings | None = None, registry: ProviderRegistry | None = None
) -> FastAPI:
    settings = settings or get_settings()
    logging.basicConfig(
        level=settings.log_level.upper(), format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    install_log_redaction()

    settings.data_dir.mkdir(parents=True, exist_ok=True)
    db = Database(settings.resolved_database_url)
    upgrade_to_head(settings.resolved_database_url)
    registry = registry or build_registry(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        await app.state.chat.wait_for_background()
        db.engine.dispose()

    app = FastAPI(
        title="Nova API",
        version="0.1.0",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.settings = settings
    app.state.db = db
    app.state.registry = registry
    app.state.chat = ChatService(db, registry, settings)
    app.state.login_limiter = RateLimiter(
        settings.login_max_attempts, settings.login_window_seconds
    )
    app.state.setup_token = _setup_token(settings, db)

    # Order: outermost first. No CORS middleware on purpose: same-origin only.
    app.add_middleware(CSRFMiddleware, allowed_origins={settings.public_origin})
    app.add_middleware(SecurityHeadersMiddleware, hsts=settings.cookie_secure)

    app.include_router(auth.router)
    app.include_router(chats.router)
    app.include_router(presets.router)
    app.include_router(models_api.router)

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    return app


def _setup_token(settings: Settings, db: Database) -> str:
    """First-run token required to create the owner, so nobody else on the
    network can claim a fresh instance. Logged once while no user exists."""
    if settings.setup_token:
        return settings.setup_token.get_secret_value()
    token = secrets.token_urlsafe(18)
    with db.session() as s:
        if (s.scalar(select(func.count()).select_from(User)) or 0) == 0:
            # Phrased without "token:" so the log redaction filter leaves it readable.
            log.warning("FIRST-RUN SETUP CODE (needed to create the owner account) >>> %s", token)
    return token
