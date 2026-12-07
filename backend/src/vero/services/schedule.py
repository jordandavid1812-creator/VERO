"""When a scheduled task runs: plain-language schedules, a small cron engine, time zones.

A schedule is either one time ("once": an aware datetime) or repeating ("cron": five
fields, minute hour day-of-month month day-of-week, read in the task's time zone).

Plain language understood (case-insensitive), with times like 7, 7am, 7:30, 19:05, noon:
  every day at 7am · every weekday at 7am · every weekend at 10 · every monday at 9
  every mon, wed and fri at 18:00 · every hour · every 2 hours · every 30 minutes
  every month on the 1st at 9am · tomorrow at 8 · today at 17:30 · in 20 minutes
  on 2027-03-01 at 9am · at 2027-03-01 09:00
or a raw cron expression ("0 7 * * 1-5").

Time zones: cron times are wall-clock times in the task's zone. A time that doesn't exist
that day (clocks go forward) is skipped; a time that happens twice (clocks go back) runs
once, at the first.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from datetime import time as dtime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

MIN_INTERVAL = timedelta(minutes=5)

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
_DAY_WORDS = {
    **{d: i for i, d in enumerate(DAYS)},
    **{
        w: i
        for i, w in enumerate(
            ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
        )
    },
    "tues": 1,
    "weds": 2,
    "thur": 3,
    "thurs": 3,
}


class ScheduleError(ValueError):
    pass


def zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise ScheduleError(f"Unknown time zone: {name}") from None


# -- cron ------------------------------------------------------------------------------------
def _field(text: str, lo: int, hi: int, names: dict[str, int] | None = None) -> frozenset[int]:
    out: set[int] = set()
    for part in text.split(","):
        step = 1
        if "/" in part:
            part, s = part.split("/", 1)
            if not s.isdigit() or int(s) < 1:
                raise ScheduleError(f"Bad step in '{text}'")
            step = int(s)

        def num(v: str) -> int:
            v = v.lower()
            if names and v in names:
                return names[v]
            if not v.isdigit():
                raise ScheduleError(f"Bad value '{v}' in '{text}'")
            return int(v)

        if part == "*":
            a, b = lo, hi
        elif "-" in part:
            x, y = part.split("-", 1)
            a, b = num(x), num(y)
        else:
            a = num(part)
            b = hi if step > 1 else a
        if not (lo <= a <= hi and lo <= b <= hi) or a > b:
            raise ScheduleError(f"'{text}' is out of range {lo}-{hi}")
        out.update(range(a, b + 1, step))
    return frozenset(out)


@dataclass(frozen=True)
class Cron:
    minutes: frozenset[int]
    hours: frozenset[int]
    days: frozenset[int]
    months: frozenset[int]
    weekdays: frozenset[int]  # 0 = Monday
    dom_any: bool
    dow_any: bool

    @classmethod
    def parse(cls, expr: str) -> Cron:
        parts = expr.split()
        if len(parts) != 5:
            raise ScheduleError("A cron schedule has five fields: minute hour day month weekday")
        m, h, dom, mon, dow = parts
        # Cron counts Sunday as 0 (or 7); here Monday is 0.
        cron_days = {d: (i + 1) % 7 for i, d in enumerate(DAYS)}
        raw = _field(dow, 0, 7, cron_days)
        weekdays = frozenset((d - 1) % 7 for d in raw)
        return cls(
            _field(m, 0, 59),
            _field(h, 0, 23),
            _field(dom, 1, 31),
            _field(mon, 1, 12),
            weekdays,
            dom == "*",
            dow == "*",
        )

    def _day_ok(self, d: date) -> bool:
        if d.month not in self.months:
            return False
        dom_ok = d.day in self.days
        dow_ok = d.weekday() in self.weekdays
        if self.dom_any or self.dow_any:
            return dom_ok and dow_ok
        return dom_ok or dow_ok  # classic cron: either field may match

    def next_after(self, after: datetime, tz: ZoneInfo) -> datetime | None:
        """The first run strictly after `after` (aware), as an aware UTC datetime."""
        local = after.astimezone(tz)
        day = local.date()
        for _ in range(366 * 5):
            if self._day_ok(day):
                for h in sorted(self.hours):
                    for m in sorted(self.minutes):
                        wall = datetime.combine(day, dtime(h, m), tzinfo=tz)
                        # Skip wall times that don't exist (clocks went forward).
                        if wall.astimezone(UTC).astimezone(tz).replace(tzinfo=None) != (
                            wall.replace(tzinfo=None)
                        ):
                            continue
                        at = wall.astimezone(UTC)
                        if at > after:
                            return at
            day += timedelta(days=1)
        return None


# -- schedules -------------------------------------------------------------------------------
@dataclass(frozen=True)
class Schedule:
    kind: str  # "once" | "cron"
    cron: str | None = None
    run_at: datetime | None = None  # aware UTC, for "once"
    text: str = ""

    def next_after(self, after: datetime, tz: ZoneInfo) -> datetime | None:
        if self.kind == "once":
            return self.run_at if self.run_at and self.run_at > after else None
        assert self.cron
        return Cron.parse(self.cron).next_after(after, tz)


_TIME = r"(?:(noon|midnight)|(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?)"


def _clock(m: re.Match[str], base: int) -> tuple[int, int]:
    word, h, mm, ap = m.group(base), m.group(base + 1), m.group(base + 2), m.group(base + 3)
    if word:
        return (12, 0) if word == "noon" else (0, 0)
    hour, minute = int(h), int(mm or 0)
    if ap:
        ap = ap.replace(".", "")
        if not 1 <= hour <= 12:
            raise ScheduleError("With am/pm, the hour is 1 to 12.")
        hour = hour % 12 + (12 if ap == "pm" else 0)
    if hour > 23 or minute > 59:
        raise ScheduleError("That isn't a valid time.")
    return hour, minute


def _days(text: str) -> list[int]:
    words = re.split(r"\s*(?:,|\band\b|&)\s*", text.strip())
    out = []
    for w in words:
        w = w.strip().rstrip("s") if w.strip() not in _DAY_WORDS else w.strip()
        if w not in _DAY_WORDS:
            raise ScheduleError(f"I don't know the day '{w}'.")
        out.append(_DAY_WORDS[w])
    return sorted(set(out))


def parse_schedule(text: str, tz_name: str, now: datetime | None = None) -> Schedule:
    """A schedule from plain language or cron. Raises ScheduleError with a readable reason."""
    tz = zone(tz_name)
    now = (now or datetime.now(UTC)).astimezone(tz)
    s = " ".join(text.lower().strip().rstrip(".").split())
    if not s:
        raise ScheduleError("Say when, e.g. 'every weekday at 7am'.")

    def once(d: date, h: int, mi: int) -> Schedule:
        at = datetime.combine(d, dtime(h, mi), tzinfo=tz).astimezone(UTC)
        if at <= now:
            raise ScheduleError("That time has already passed.")
        return Schedule("once", run_at=at, text=text.strip())

    def cron(expr: str) -> Schedule:
        Cron.parse(expr)
        sched = Schedule("cron", cron=expr, text=text.strip())
        check_interval(sched, tz)
        return sched

    if re.fullmatch(r"[\d*/,\-a-z]+( [\d*/,\-a-z]+){4}", s) and not s.startswith("every"):
        return cron(s)
    if m := re.fullmatch(r"in (\d+) (minute|minutes|min|mins|hour|hours)", s):
        n = int(m.group(1))
        delta = timedelta(minutes=n) if m.group(2).startswith("m") else timedelta(hours=n)
        if delta < timedelta(minutes=1):
            raise ScheduleError("At least a minute from now.")
        return Schedule("once", run_at=(now + delta).astimezone(UTC), text=text.strip())
    if m := re.fullmatch(rf"(today|tomorrow) at {_TIME}", s):
        d = now.date() + timedelta(days=1 if m.group(1) == "tomorrow" else 0)
        return once(d, *_clock(m, 2))
    if m := re.fullmatch(rf"(?:on |at )?(\d{{4}}-\d{{2}}-\d{{2}})(?: at | )?{_TIME}?", s):
        try:
            d = date.fromisoformat(m.group(1))
        except ValueError:
            raise ScheduleError("Dates look like 2027-03-01.") from None
        h, mi = _clock(m, 2) if (m.group(2) or m.group(3)) else (9, 0)
        return once(d, h, mi)
    if m := re.fullmatch(r"every (\d+) (minute|minutes|min|mins)", s):
        n = int(m.group(1))
        if not 5 <= n <= 59 or 60 % n:
            raise ScheduleError("Every 5, 10, 15, 20 or 30 minutes (5 at the least).")
        return cron(f"*/{n} * * * *")
    if s in ("every hour", "hourly"):
        return cron("0 * * * *")
    if m := re.fullmatch(r"every (\d+) hours?", s):
        n = int(m.group(1))
        if not 1 <= n <= 12 or 24 % n:
            raise ScheduleError("Every 1, 2, 3, 4, 6, 8 or 12 hours.")
        return cron(f"0 */{n} * * *")
    if m := re.fullmatch(rf"every month on the (\d{{1,2}})(?:st|nd|rd|th)?(?: at {_TIME})?", s):
        day_n = int(m.group(1))
        if not 1 <= day_n <= 28:
            raise ScheduleError("Pick a day from 1 to 28, so every month has it.")
        h, mi = _clock(m, 2) if (m.group(2) or m.group(3)) else (9, 0)
        return cron(f"{mi} {h} {day_n} * *")
    if m := re.fullmatch(rf"(?:every|each) (.+?)(?: at {_TIME})?", s):
        what = m.group(1)
        if what in ("minute", "second", "seconds", "few minutes"):
            raise ScheduleError("A repeating task can run at most every 5 minutes.")
        h, mi = _clock(m, 2) if (m.group(2) or m.group(3)) else (9, 0)
        if what in ("day", "morning", "daily"):
            dow = "*"
        elif what in ("weekday", "weekdays", "workday", "workdays"):
            dow = "1-5"
        elif what in ("weekend", "weekends"):
            dow = "0,6"
        else:
            idx = _days(what)
            dow = ",".join(str((i + 1) % 7) for i in idx)
        return cron(f"{mi} {h} * * {dow}")
    if s in ("daily",):
        return cron("0 9 * * *")
    raise ScheduleError(
        "I couldn't read that schedule. Try 'every weekday at 7am', 'every monday at 9', "
        "'tomorrow at 8', 'in 30 minutes' or a cron line like '0 7 * * 1-5'."
    )


def check_interval(sched: Schedule, tz: ZoneInfo) -> None:
    """Repeating tasks run at most every MIN_INTERVAL."""
    if sched.kind != "cron":
        return
    at = datetime.now(UTC)
    prev = None
    for _ in range(30):
        nxt = sched.next_after(at, tz)
        if nxt is None:
            raise ScheduleError("That schedule never runs.")
        if prev is not None and nxt - prev < MIN_INTERVAL:
            raise ScheduleError("A repeating task can run at most every 5 minutes.")
        prev, at = nxt, nxt


def split_request(text: str) -> tuple[str, str]:
    """'every weekday at 7am, brief me on …' → ('every weekday at 7am', 'brief me on …')."""
    head, sep, rest = text.partition(",")
    if not sep or not rest.strip():
        raise ScheduleError("Write it as 'when, what', e.g. 'every weekday at 7am, brief me'.")
    return head.strip(), rest.strip()


def describe(sched: Schedule, tz_name: str) -> str:
    if sched.kind == "once" and sched.run_at:
        local = sched.run_at.astimezone(zone(tz_name))
        return f"Once, {local:%a %d %b %Y at %H:%M} ({tz_name})"
    return f"{sched.text or sched.cron} ({tz_name})"
