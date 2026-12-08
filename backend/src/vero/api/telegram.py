"""Telegram: pairing for the signed-in user, the owner's webhook setup, and the webhook.

The webhook is the one POST under /api/ without a session or CSRF token: Telegram can't
send those. It is checked by the secret header instead (services/telegram.py).
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from vero.api.deps import current_user, get_db
from vero.integrations.telegram import TelegramError
from vero.models import User
from vero.security.ratelimit import RateLimiter
from vero.services import telegram as svc
from vero.services.audit import audit

WEBHOOK_PATH = "/api/telegram/webhook"
MAX_UPDATE_BYTES = 1_000_000

router = APIRouter(prefix="/api/telegram", tags=["telegram"])
_codes = RateLimiter(5, 600)  # pairing codes per user


def _service(request: Request) -> svc.TelegramService:
    s: svc.TelegramService = request.app.state.telegram
    return s


@router.get("")
def status(
    request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> dict[str, Any]:
    settings = request.app.state.settings
    link = svc.get_link(db, user.id)
    return {
        "available": svc.configured(settings),
        "bot_username": settings.telegram_bot_username,
        "paired": link is not None,
        "username": link.username if link else None,
        "paired_at": link.created_at.isoformat() if link else None,
    }


@router.post("/pair")
def pair(
    request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> dict[str, Any]:
    settings = request.app.state.settings
    if not svc.configured(settings):
        raise HTTPException(400, "Telegram isn't set up on this server.")
    if _codes.retry_after(user.id):
        raise HTTPException(429, "Too many codes. Try again in a few minutes.")
    _codes.hit(user.id)
    code, expires = svc.new_code(db, user)
    db.commit()
    bot = settings.telegram_bot_username
    return {
        "code": code,
        "expires_at": expires.isoformat(),
        "link": f"https://t.me/{bot}?start={code}" if bot else None,
    }


@router.delete("", status_code=204)
def unpair(user: User = Depends(current_user), db: Session = Depends(get_db)) -> None:
    svc.unpair(db, user.id)
    db.commit()


@router.post("/setup")
async def setup(
    request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> dict[str, bool]:
    """The owner points the bot at this server (Telegram's setWebhook, with the secret)."""
    if user.role != "owner":
        raise HTTPException(403, "Only the owner can set up the Telegram bot.")
    settings = request.app.state.settings
    if not svc.configured(settings) or settings.telegram_webhook_secret is None:
        raise HTTPException(400, "Telegram isn't set up on this server.")
    if not settings.public_origin.startswith("https://"):
        raise HTTPException(400, "Telegram needs an https address (VERO_PUBLIC_ORIGIN).")
    url = settings.public_origin.rstrip("/") + WEBHOOK_PATH
    try:
        await (
            _service(request)
            .bot()
            .set_webhook(url, settings.telegram_webhook_secret.get_secret_value())
        )
    except TelegramError as exc:
        raise HTTPException(502, str(exc)) from None
    audit(db, user.id, "telegram.webhook_set")
    db.commit()
    return {"ok": True}


@router.post("/webhook")
async def webhook(request: Request) -> dict[str, bool]:
    service = _service(request)
    if not service.available:
        raise HTTPException(404, "Not found")
    if not service.verify(request.headers.get("x-telegram-bot-api-secret-token")):
        raise HTTPException(401, "Unauthorized")
    body = await request.body()
    if len(body) > MAX_UPDATE_BYTES:
        raise HTTPException(413, "Too large")
    try:
        update = json.loads(body)
    except ValueError:
        raise HTTPException(400, "Bad update") from None
    if isinstance(update, dict):
        await service.accept(update)
    return {"ok": True}
