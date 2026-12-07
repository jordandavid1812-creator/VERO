"""Sliding-window rate limiters: in-memory (tests, single process) and DB-backed."""

from __future__ import annotations

import hashlib
import threading
import time
from collections import defaultdict, deque
from collections.abc import Callable

from sqlalchemy import func

from vero.db import Database
from vero.models import RateEvent


class RateLimiter:
    def __init__(
        self, max_events: int, window_seconds: float, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.max_events = max_events
        self.window = window_seconds
        self._clock = clock
        self._events: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def _prune(self, key: str, now: float) -> deque[float]:
        q = self._events[key]
        while q and q[0] <= now - self.window:
            q.popleft()
        return q

    def retry_after(self, *keys: str) -> float:
        """Seconds until every key is under its limit; 0 if allowed now."""
        now = self._clock()
        wait = 0.0
        with self._lock:
            for key in keys:
                q = self._prune(key, now)
                if len(q) >= self.max_events:
                    wait = max(wait, q[0] + self.window - now)
        return wait

    def hit(self, *keys: str) -> None:
        now = self._clock()
        with self._lock:
            for key in keys:
                self._prune(key, now).append(now)

    def reset(self, *keys: str) -> None:
        with self._lock:
            for key in keys:
                self._events.pop(key, None)


class DbRateLimiter:
    """Sliding-window limiter stored in the database, so limits survive restarts and
    are shared by every API process using the same DB. Same interface as RateLimiter.

    Keys are sha256-hashed before storage so the table holds no IPs or usernames.
    """

    def __init__(
        self,
        db: Database,
        max_events: int,
        window_seconds: float,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.db = db
        self.max_events = max_events
        self.window = window_seconds
        self._clock = clock

    @staticmethod
    def _h(key: str) -> str:
        return hashlib.sha256(key.encode()).hexdigest()

    def retry_after(self, *keys: str) -> float:
        now = self._clock()
        since = now - self.window
        wait = 0.0
        with self.db.session() as s:
            for key in keys:
                rows = (
                    s.query(func.count(RateEvent.id), func.min(RateEvent.ts))
                    .filter(RateEvent.key_hash == self._h(key), RateEvent.ts > since)
                    .one()
                )
                count, oldest = int(rows[0] or 0), rows[1]
                if count >= self.max_events and oldest is not None:
                    # Wait until enough events age out to drop below the limit.
                    nth = (
                        s.query(RateEvent.ts)
                        .filter(RateEvent.key_hash == self._h(key), RateEvent.ts > since)
                        .order_by(RateEvent.ts.desc())
                        .offset(self.max_events - 1)
                        .limit(1)
                        .scalar()
                    )
                    wait = max(wait, float(nth if nth is not None else oldest) + self.window - now)
        return max(wait, 0.0)

    def hit(self, *keys: str) -> None:
        now = self._clock()
        with self.db.session() as s:
            # Housekeeping: drop events that can no longer affect any decision.
            s.query(RateEvent).filter(RateEvent.ts <= now - self.window).delete()
            for key in keys:
                s.add(RateEvent(key_hash=self._h(key), ts=now))
            s.commit()

    def reset(self, *keys: str) -> None:
        with self.db.session() as s:
            s.query(RateEvent).filter(RateEvent.key_hash.in_([self._h(k) for k in keys])).delete()
            s.commit()
