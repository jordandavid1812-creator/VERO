from __future__ import annotations

import asyncio
import logging

import pytest
from fastapi import FastAPI

from vero.security.ratelimit import RateLimiter
from vero.security.redact import RedactingFilter, redact
from vero.services.chat import ConversationBusyError, clean_title, fallback_title
from vero.services.search import fts_query


@pytest.mark.parametrize(
    "secret",
    [
        "sk-ant-api03-AbCdEfGhIjKlMnOpQrStUvWx",
        "sk-proj-1234567890abcdefghij",
        "ghp_abcdefghijklmnopqrstuvwxyz0123",
        "AKIAABCDEFGHIJKLMNOP",
        "Bearer abcdefghijklmnopqrstuvwx",
    ],
)
def test_redact_removes_secrets(secret: str) -> None:
    out = redact(f"before {secret} after")
    assert secret not in out and "[REDACTED]" in out and out.startswith("before")


def test_redact_key_value_pairs() -> None:
    out = redact('api_key="hunter2hunter2" password=supersecret1 normal=value')
    assert "hunter2hunter2" not in out and "supersecret1" not in out
    assert "normal=value" in out


def test_log_filter_redacts(caplog: pytest.LogCaptureFixture) -> None:
    logger = logging.getLogger("vero.test")
    logger.addFilter(RedactingFilter())
    with caplog.at_level(logging.INFO, logger="vero.test"):
        logger.info("calling with key %s", "sk-ant-api03-ZZZZZZZZZZZZZZZZZZZZ")
    assert "sk-ant-api03" not in caplog.text and "[REDACTED]" in caplog.text


def test_rate_limiter_window() -> None:
    now = [0.0]
    rl = RateLimiter(2, 10, clock=lambda: now[0])
    assert rl.retry_after("k") == 0
    rl.hit("k")
    rl.hit("k")
    assert rl.retry_after("k") == pytest.approx(10)
    now[0] = 10.01
    assert rl.retry_after("k") == 0


def test_fts_query_quotes_every_term() -> None:
    assert fts_query('foo OR "bar" NEAR(x)') == '"foo"* "OR"* "bar"* "NEAR"* "x"*'
    assert fts_query("!!! ---") is None


@pytest.mark.parametrize(
    "raw,expected",
    [
        ('"Trip to Lisbon."', "Trip to Lisbon"),
        ("Title: Budget Review\nextra line", "Budget Review"),
        ("**Bold Title**", "Bold Title"),
        ("x" * 200, "x" * 60),
    ],
)
def test_clean_title(raw: str, expected: str) -> None:
    assert clean_title(raw) == expected


def test_fallback_title() -> None:
    assert fallback_title("  how do   I bake bread at home quickly ") == "how do I bake bread at"


async def test_concurrent_turns_on_same_chat_rejected(app: FastAPI) -> None:
    from vero.models import Conversation, User

    with app.state.db.session() as db:
        u = User(username="u1", password_hash="x", role="owner")
        db.add(u)
        db.flush()
        c = Conversation(user_id=u.id, model="fake:echo")
        db.add(c)
        db.commit()
        uid, cid = u.id, c.id
    svc = app.state.chat
    gen = await svc.run_turn(uid, cid, "first", None)
    first = await gen.__anext__()
    assert first["event"] == "start"
    with pytest.raises(ConversationBusyError):
        await svc.run_turn(uid, cid, "second", None)
    async for _ in gen:
        pass
    # released after the stream finishes
    gen2 = await svc.run_turn(uid, cid, "third", None)
    events = [e async for e in gen2]
    assert events[-1]["event"] == "done"
    await asyncio.sleep(0)
    await svc.wait_for_background()


async def test_disconnect_saves_partial_reply_as_stopped(app: FastAPI) -> None:
    from sqlalchemy import select

    from vero.models import Conversation, Message, User

    with app.state.db.session() as db:
        u = User(username="u2", password_hash="x", role="owner")
        db.add(u)
        db.flush()
        c = Conversation(user_id=u.id, model="fake:echo")
        db.add(c)
        db.commit()
        uid, cid = u.id, c.id
    gen = await app.state.chat.run_turn(uid, cid, "a fairly long message to echo", None)
    await gen.__anext__()  # start
    while (await gen.__anext__())["event"] != "delta":  # (a reasoning summary may come first)
        pass
    await gen.aclose()  # client went away
    with app.state.db.session() as db:
        msgs = list(
            db.scalars(select(Message).where(Message.conversation_id == cid).order_by(Message.seq))
        )
    assert [m.status for m in msgs] == ["complete", "stopped"]
    assert msgs[1].content == "Echo: a "
    assert cid not in app.state.chat._busy


def test_migrations_keep_search_triggers(tmp_path) -> None:  # type: ignore[no-untyped-def]
    """Later migrations must not rebuild `messages` and silently drop the FTS triggers."""
    from sqlalchemy import create_engine, text

    from vero.migrate import upgrade_to_head

    url = f"sqlite:///{(tmp_path / 'm.db').as_posix()}"
    upgrade_to_head(url)
    with create_engine(url).connect() as c:
        names = {
            r[0] for r in c.execute(text("SELECT name FROM sqlite_master WHERE type='trigger'"))
        }
    assert {"messages_ai", "messages_ad", "messages_au"} <= names
