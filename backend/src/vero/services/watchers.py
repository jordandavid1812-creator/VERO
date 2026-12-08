"""Watchers: check a web page on a timer and record when it changes, when a price drops below
a threshold, or when a keyword appears.

Security:
- Every fetch goes through net.ssrf.safe_fetch (http/https only, no private or local
  addresses, checked again at connect time and on every redirect, size and time capped).
- A page is compared as plain text (hash + the value extracted from it). No model reads it,
  so what a page says can't trigger an action, change a setting or reach memory.
- At most MAX_WATCHERS per person, checked at most every MIN_INTERVAL minutes; "check now"
  at most every CHECK_NOW_GAP; at most MAX_CONCURRENT checks at once. A watcher that keeps
  failing, or whose address becomes unreachable, is paused and the user is told.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import httpx
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from vero.agent.tools.base import ToolError
from vero.agent.tools.web import decode_page, fetch_policy
from vero.config import Settings
from vero.db import Database
from vero.models import User, Watcher, WatchEvent, utcnow
from vero.net.ssrf import BlockedURLError, FetchResult, SafeNetworkBackend, safe_fetch, validate_url
from vero.services.audit import audit

if TYPE_CHECKING:
    from vero.notify.service import NotifyService


log = logging.getLogger(__name__)

KINDS = ("change", "price", "keyword")
INTERVALS = (15, 30, 60, 180, 360, 720, 1440)  # minutes
MIN_INTERVAL = INTERVALS[0]
MAX_WATCHERS = 20
MAX_FAILURES = 5
MAX_CONCURRENT = 4
CHECK_NOW_GAP = timedelta(minutes=2)
POLL_SECONDS = 30
SNAPSHOT_CHARS = 100_000
SUMMARY_CHARS = 600
EVENTS_KEPT = 50  # per watcher

Fetcher = Callable[[str], Awaitable[FetchResult]]


class WatchError(ValueError):
    pass


# -- reading a page ---------------------------------------------------------------------------
def normalise(text: str) -> str:
    """Visible text with spacing evened out, so re-flowed markup isn't a change."""
    lines = (" ".join(line.split()) for line in text.splitlines())
    return "\n".join(line for line in lines if line)[:SNAPSHOT_CHARS]


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


_CUR = r"(?:[$€£₦¥₹]|USD|EUR|GBP|NGN|JPY|INR|CAD|AUD)"
_NUM = r"\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?"
_PRICE = re.compile(rf"{_CUR}\s?({_NUM})|({_NUM})\s?{_CUR}")


def find_price(text: str, near: str | None = None) -> float | None:
    """The first amount with a currency on the page, or the first one after `near`."""
    if near:
        at = text.casefold().find(near.casefold())
        if at < 0:
            return None
        text = text[at : at + len(near) + 300]
    m = _PRICE.search(text)
    if not m:
        return None
    return float((m.group(1) or m.group(2)).replace(",", ""))


def has_keyword(text: str, keyword: str) -> bool:
    return keyword.casefold() in text.casefold()


def new_lines(old: str | None, new: str, limit: int = 5) -> list[str]:
    before = set((old or "").splitlines())
    return [line for line in new.splitlines() if line not in before][:limit]


def _clip(s: str, n: int = SUMMARY_CHARS) -> str:
    return s if len(s) <= n else s[: n - 1] + "…"


def _money(v: float) -> str:
    return f"{v:,.2f}"


@dataclass
class Outcome:
    """What one look at a page found: the new state, and an event if there's news."""

    hash: str
    value: str | None
    event: tuple[str, str, str | None] | None  # (kind, summary, value)


def compare(w: Watcher, text: str) -> Outcome:
    h = digest(text)
    event: tuple[str, str, str | None] | None = None
    if w.kind == "price":
        price = find_price(text, w.near)
        if price is None:
            where = f' near "{w.near}"' if w.near else ""
            raise WatchError(f"No price found on the page{where}.")
        threshold = w.threshold or 0.0
        was_below = w.last_value is not None and float(w.last_value) < threshold
        if price < threshold and not was_below:
            event = ("price", f"Price is {_money(price)}, below {_money(threshold)}.", str(price))
        return Outcome(h, str(price), event)
    if w.kind == "keyword":
        found = has_keyword(text, w.keyword or "")
        state = "found" if found else "absent"
        if found and w.last_value != "found":
            at = text.casefold().find((w.keyword or "").casefold())
            context = text[max(0, at - 120) : at + len(w.keyword or "") + 120].replace("\n", " ")
            event = ("keyword", _clip(f'"{w.keyword}" appeared: …{context}…'), state)
        return Outcome(h, state, event)
    # Any change. The first look only sets the baseline.
    if w.last_hash is not None and h != w.last_hash:
        added = new_lines(w.snapshot, text)
        detail = "\n".join(added) if added else "Text was removed or reordered."
        event = ("changed", _clip(f"The page changed.\n{detail}"), None)
    return Outcome(h, None, event)


# -- keeping watchers -------------------------------------------------------------------------
def _check_fields(settings: Settings, data: dict[str, Any]) -> None:
    try:
        validate_url(data["url"], settings.fetch_deny_domains)
    except BlockedURLError as exc:
        raise WatchError(f"Can't watch this address: {exc}") from None
    kind = data["kind"]
    if kind not in KINDS:
        raise WatchError("Watch for a change, a price, or a keyword.")
    if data.get("interval_minutes") not in INTERVALS:
        raise WatchError(f"Check every {', '.join(map(str, INTERVALS))} minutes.")
    if kind == "price":
        t = data.get("threshold")
        if t is None or not 0 < t < 1e12:
            raise WatchError("Give the price to watch for (more than 0).")
    if kind == "keyword" and not (data.get("keyword") or "").strip():
        raise WatchError("Give the word or phrase to look for.")


def _name(data: dict[str, Any]) -> str:
    host = validate_url(data["url"]).host
    if data["kind"] == "price":
        return f"{host}: price below {_money(data['threshold'])}"
    if data["kind"] == "keyword":
        return _clip(f'{host}: "{data["keyword"]}"', 120)
    return f"{host}: any change"


def create_watcher(db: Session, settings: Settings, user: User, data: dict[str, Any]) -> Watcher:
    count = db.scalar(select(func.count()).select_from(Watcher).where(Watcher.user_id == user.id))
    if (count or 0) >= MAX_WATCHERS:
        raise WatchError(f"You can have up to {MAX_WATCHERS} watchers.")
    data = {**data, "keyword": (data.get("keyword") or "").strip() or None}
    data["near"] = (data.get("near") or "").strip() or None
    _check_fields(settings, data)
    w = Watcher(
        user_id=user.id,
        name=(data.get("name") or "").strip() or _name(data),
        url=data["url"],
        kind=data["kind"],
        threshold=data.get("threshold") if data["kind"] == "price" else None,
        keyword=data["keyword"] if data["kind"] == "keyword" else None,
        near=data["near"] if data["kind"] == "price" else None,
        interval_minutes=data["interval_minutes"],
        next_check_at=datetime.now(UTC),  # first look right away: it sets the baseline
    )
    db.add(w)
    db.flush()
    audit(db, user.id, "watcher.created", watcher=w.id, kind=w.kind)
    return w


def update_watcher(db: Session, settings: Settings, w: Watcher, changes: dict[str, Any]) -> None:
    current = {
        "url": w.url,
        "kind": w.kind,
        "threshold": w.threshold,
        "keyword": w.keyword,
        "near": w.near,
        "interval_minutes": w.interval_minutes,
    }
    merged = {**current, **{k: v for k, v in changes.items() if k in current}}
    for k in ("keyword", "near"):
        merged[k] = (merged.get(k) or "").strip() or None
    _check_fields(settings, merged)
    what_changed = any(merged[k] != current[k] for k in ("url", "kind", "keyword", "near"))
    w.url, w.kind, w.interval_minutes = merged["url"], merged["kind"], merged["interval_minutes"]
    w.threshold = merged["threshold"] if w.kind == "price" else None
    w.keyword = merged["keyword"] if w.kind == "keyword" else None
    w.near = merged["near"] if w.kind == "price" else None
    if "name" in changes and (changes["name"] or "").strip():
        w.name = changes["name"].strip()[:120]
    if what_changed:  # watching something else: start again from a fresh look
        w.last_hash = w.last_value = w.snapshot = None
        w.next_check_at = datetime.now(UTC)
    if "enabled" in changes and changes["enabled"] is not None:
        w.enabled = bool(changes["enabled"])
        if w.enabled:
            w.failures = 0
            w.next_check_at = w.next_check_at or datetime.now(UTC)
        else:
            w.next_check_at = None
    elif w.enabled and not what_changed and "interval_minutes" in changes:
        base = w.last_checked_at or datetime.now(UTC)
        w.next_check_at = _aware(base) + timedelta(minutes=w.interval_minutes)


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def get_watcher(db: Session, user_id: str, wid: str) -> Watcher | None:
    w = db.get(Watcher, wid)
    return w if w is not None and w.user_id == user_id else None


def list_watchers(db: Session, user_id: str) -> list[Watcher]:
    return list(
        db.scalars(
            select(Watcher).where(Watcher.user_id == user_id).order_by(Watcher.created_at.desc())
        )
    )


def list_events(
    db: Session, user_id: str, watcher_id: str | None = None, unseen: bool = False, limit: int = 50
) -> list[WatchEvent]:
    q = select(WatchEvent).where(WatchEvent.user_id == user_id)
    if watcher_id:
        q = q.where(WatchEvent.watcher_id == watcher_id)
    if unseen:
        q = q.where(WatchEvent.seen.is_(False))
    return list(db.scalars(q.order_by(WatchEvent.created_at.desc()).limit(limit)))


def unseen_counts(db: Session, user_id: str) -> dict[str, int]:
    rows = db.execute(
        select(WatchEvent.watcher_id, func.count())
        .where(WatchEvent.user_id == user_id, WatchEvent.seen.is_(False))
        .group_by(WatchEvent.watcher_id)
    ).all()
    return {r[0]: int(r[1]) for r in rows}


def mark_seen(db: Session, user_id: str, watcher_id: str | None = None) -> None:
    q = update(WatchEvent).where(WatchEvent.user_id == user_id, WatchEvent.seen.is_(False))
    if watcher_id:
        q = q.where(WatchEvent.watcher_id == watcher_id)
    db.execute(q.values(seen=True))


def _record(db: Session, w: Watcher, kind: str, summary: str, value: str | None = None) -> None:
    db.add(WatchEvent(watcher_id=w.id, user_id=w.user_id, kind=kind, summary=summary, value=value))
    db.flush()
    old = db.scalars(
        select(WatchEvent.id)
        .where(WatchEvent.watcher_id == w.id)
        .order_by(WatchEvent.created_at.desc())
        .offset(EVENTS_KEPT)
    ).all()
    for eid in old:
        e = db.get(WatchEvent, eid)
        if e is not None:
            db.delete(e)


# -- checking ---------------------------------------------------------------------------------
class WatchRunner:
    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings
        self.backend: SafeNetworkBackend | None = None  # tests route the "internet" here
        self.notifier: NotifyService | None = None  # set by the app (notify/service.py)
        self.fetch: Fetcher = self._safe_fetch
        self._gate = asyncio.Semaphore(MAX_CONCURRENT)
        self._checking: set[str] = set()
        self._jobs: set[asyncio.Task[Any]] = set()

    async def _safe_fetch(self, url: str) -> FetchResult:
        return await safe_fetch(url, fetch_policy(self.settings), backend=self.backend)

    def due(self, now: datetime | None = None) -> list[tuple[str, datetime]]:
        now = now or datetime.now(UTC)
        with self.db.session() as db:
            rows = db.execute(
                select(Watcher.id, Watcher.next_check_at).where(
                    Watcher.enabled.is_(True),
                    Watcher.next_check_at.is_not(None),
                    Watcher.next_check_at <= now,
                )
            ).all()
        return [(r[0], r[1]) for r in rows if r[1] is not None]

    def claim(self, wid: str, seen: datetime) -> bool:
        with self.db.session() as db:
            res = db.execute(
                update(Watcher)
                .where(Watcher.id == wid, Watcher.next_check_at == seen)
                .values(next_check_at=None)
            )
            db.commit()
            return bool(res.rowcount)  # type: ignore[attr-defined]

    async def tick(self, now: datetime | None = None) -> list[str]:
        started = []
        for wid, seen in self.due(now):
            if wid in self._checking or not self.claim(wid, seen):
                continue
            started.append(wid)
            job = asyncio.create_task(self.check(wid))
            self._jobs.add(job)
            job.add_done_callback(self._jobs.discard)
        return started

    async def loop(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception:
                log.exception("watcher tick failed")
            await asyncio.sleep(POLL_SECONDS)

    async def check(self, wid: str) -> bool:
        """Looks at the page once and records what changed. False if already checking."""
        if wid in self._checking:
            return False
        self._checking.add(wid)
        try:
            async with self._gate:
                await self._check(wid)
            return True
        finally:
            self._checking.discard(wid)

    async def _check(self, wid: str) -> None:
        with self.db.session() as db:
            w = db.get(Watcher, wid)
            if w is None:
                return
            url = w.url
        error: str | None = None
        blocked = False
        text = ""
        try:
            res = await self.fetch(url)
            text = normalise(decode_page(res)[1])
        except BlockedURLError as exc:
            if str(exc).startswith("Could not resolve"):  # may be passing: count as a failure
                error = f"Couldn't load the page: {exc}."
            else:  # a private or refused address: stop at once
                error, blocked = f"Address not reachable: {exc}", True
        except ToolError as exc:
            error = str(exc)
        except (httpx.HTTPError, TimeoutError) as exc:
            error = f"Couldn't load the page ({type(exc).__name__})."
        now = utcnow()
        with self.db.session() as db:
            w = db.get(Watcher, wid)
            if w is None:
                return
            w.last_checked_at = now
            outcome: Outcome | None = None
            if error is None:
                try:
                    outcome = compare(w, text)
                except WatchError as exc:
                    error = str(exc)
            if outcome is not None:
                w.last_hash, w.last_value, w.snapshot = outcome.hash, outcome.value, text
                w.last_status, w.last_error, w.failures = "ok", None, 0
                if outcome.event:
                    _record(db, w, *outcome.event)
                    if self.notifier is not None:
                        self.notifier.watcher_saw(db, w, outcome.event[0])
            else:
                w.last_status, w.last_error = "error", (error or "")[:300]
                w.failures += 1
                if blocked or w.failures >= MAX_FAILURES:
                    w.enabled = False
                    why = (
                        (error or "")
                        if blocked
                        else f"{w.failures} checks failed in a row: {error}"
                    )
                    _record(db, w, "paused", _clip(f"Paused. {why}"))
                    if self.notifier is not None:
                        self.notifier.watcher_saw(db, w, "paused")
                    audit(db, w.user_id, "watcher.paused", watcher=w.id, reason=_clip(why, 200))
            w.next_check_at = now + timedelta(minutes=w.interval_minutes) if w.enabled else None
            db.commit()
