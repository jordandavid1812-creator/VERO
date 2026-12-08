"""Usage and cost: one record per model call, the monthly budget, and the dashboard numbers.

Every model call goes through `MeteredProvider` (the registry hands out providers wrapped
in it), so chat, research, scheduled tasks, titles, summaries, self-checks, the Auto
router and MCP sampling are all counted the same way. A record holds who, what for
(`StorageScope.feature`), which model, token counts, cost, time taken, tool calls and how
the model was chosen. Never the message text, the prompt or the reply.

The monthly budget (VERO_MONTHLY_BUDGET_USD) covers the whole server. When a call takes
the month past VERO_BUDGET_WARN_PERCENT, and again past 100%, the owner and admins get a
notification. At 100%, calls stop (VERO_BUDGET_ACTION=stop) or move to the cheapest model
of the same provider (downgrade). The check is made before each call, so one call can
end a little past the line; nothing starts after it.
"""

from __future__ import annotations

import dataclasses
import logging
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from vero.config import Settings
from vero.db import Database
from vero.models import Conversation, UsageEvent, User
from vero.providers.base import (
    ChatProvider,
    ChatRequest,
    Completion,
    ModelInfo,
    ProviderEvent,
    StorageScope,
    ToolStart,
    TurnDone,
    TurnError,
)
from vero.providers.claude import prompt_caching_disabled

log = logging.getLogger(__name__)

BudgetState = Literal["off", "ok", "warn", "over"]


class BudgetExceededError(RuntimeError):
    """The month's budget is used up and the server is set to stop."""


@dataclass(frozen=True)
class Budget:
    cap: float  # 0: no budget
    spent: float
    warn_percent: int
    action: str

    @property
    def percent(self) -> float:
        return round(100.0 * self.spent / self.cap, 1) if self.cap else 0.0

    @property
    def state(self) -> BudgetState:
        if not self.cap:
            return "off"
        if self.spent >= self.cap:
            return "over"
        if self.spent >= self.cap * self.warn_percent / 100:
            return "warn"
        return "ok"

    def as_dict(self) -> dict[str, Any]:
        return {
            "cap_usd": self.cap,
            "spent_usd": round(self.spent, 6),
            "percent": self.percent,
            "state": self.state,
            "action": self.action,
            "warn_percent": self.warn_percent,
        }


def month_start(now: datetime | None = None) -> datetime:
    now = now or datetime.now(UTC)
    return now.astimezone(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def _int(usage: dict[str, object], key: str) -> int:
    v = usage.get(key)
    return v if isinstance(v, int) and v >= 0 else 0


def _rank(info: ModelInfo) -> int:
    name = info.model.lower()
    return 0 if "haiku" in name else 2 if "opus" in name else 1


def cheapest(models: list[ModelInfo], model_id: str) -> ModelInfo | None:
    """The cheapest model of the same provider (Claude: by family), or None if this is it
    or nothing is known to be cheaper."""
    me = next((m for m in models if m.id == model_id), None)
    if me is None or me.provider != "claude":
        return None
    low = min((m for m in models if m.provider == "claude"), key=_rank)
    return None if _rank(low) >= _rank(me) else low


class Meter:
    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings
        # Set by the app: tells the owner and admins when the budget line is crossed.
        self.on_threshold: Callable[[Session, str, Budget], None] | None = None

    # -- budget ----------------------------------------------------------------------
    def spent(self, db: Session, since: datetime | None = None) -> float:
        total = db.scalar(
            select(func.coalesce(func.sum(UsageEvent.cost_usd), 0.0)).where(
                UsageEvent.created_at >= (since or month_start())
            )
        )
        return float(total or 0.0)

    def budget(self, db: Session | None = None) -> Budget:
        s = self.settings
        if not s.monthly_budget_usd:
            return Budget(0.0, 0.0, s.budget_warn_percent, s.budget_action)
        if db is None:
            with self.db.session() as own:
                return self.budget(own)
        return Budget(s.monthly_budget_usd, self.spent(db), s.budget_warn_percent, s.budget_action)

    # -- records ---------------------------------------------------------------------
    def record(
        self,
        *,
        scope: StorageScope | None,
        feature: str,
        model: str,
        status: str,
        usage: dict[str, object] | None = None,
        cost: float | None = None,
        latency_ms: int = 0,
        tool_calls: int = 0,
        route: str | None = None,
    ) -> None:
        usage = usage or {}
        try:
            with self.db.session() as db:
                before = self.budget(db)
                db.add(
                    UsageEvent(
                        user_id=scope.user_id if scope else None,
                        conversation_id=(scope.conversation_id or None) if scope else None,
                        feature=feature[:24],
                        model=model[:200],
                        status=status,
                        input_tokens=_int(usage, "input_tokens"),
                        output_tokens=_int(usage, "output_tokens"),
                        cache_read_tokens=_int(usage, "cache_read_input_tokens"),
                        cache_write_tokens=_int(usage, "cache_creation_input_tokens"),
                        cost_usd=max(0.0, float(cost or 0.0)),
                        latency_ms=max(0, latency_ms),
                        tool_calls=tool_calls,
                        route=route[:120] if route else None,
                    )
                )
                db.flush()
                after = self.budget(db)
                crossed = None
                if before.state in ("ok", "off") and after.state in ("warn", "over"):
                    crossed = after.state
                elif before.state == "warn" and after.state == "over":
                    crossed = "over"
                db.commit()
                if crossed and self.on_threshold is not None:
                    try:
                        self.on_threshold(db, crossed, after)
                        db.commit()
                    except Exception:
                        db.rollback()  # the record above is kept
                        log.exception("could not send the budget alert")
        except Exception:
            # Counting must never break a reply; the failure is logged (no content in it).
            log.exception("could not record usage for %s", model)

    # -- wrapping ----------------------------------------------------------------------
    def wrap(self, provider: ChatProvider, model_id: str, models: list[ModelInfo]) -> ChatProvider:
        return MeteredProvider(provider, model_id, self, models)  # type: ignore[return-value]


BUDGET_STOP = (
    "This month's model budget (${cap:.2f}) is used up, so Vero has stopped calling models. "
    "The owner can raise VERO_MONTHLY_BUDGET_USD, or it resets on the 1st."
)


_OWN = frozenset({"_inner", "_model_id", "_meter", "_models"})


class MeteredProvider:
    """A provider that records each call and applies the monthly budget first."""

    def __init__(
        self, inner: ChatProvider, model_id: str, meter: Meter, models: list[ModelInfo]
    ) -> None:
        self._inner = inner
        self._model_id = model_id
        self._meter = meter
        self._models = models

    @property
    def name(self) -> str:
        return self._inner.name

    def __getattr__(self, attr: str) -> Any:
        return getattr(self._inner, attr)

    def __setattr__(self, attr: str, value: Any) -> None:
        # Settings made on the provider handed out land on the real one.
        if attr in _OWN:
            object.__setattr__(self, attr, value)
        else:
            setattr(self._inner, attr, value)

    @property
    def inner(self) -> ChatProvider:
        return self._inner

    def models(self) -> list[ModelInfo]:
        return self._inner.models()

    def _budget_gate(self) -> tuple[str | None, ModelInfo | None, Budget]:
        """(why it's blocked or None, model to use instead or None, the budget)."""
        if getattr(self._inner, "local", False) is True:
            # A local model costs nothing: the budget never stops it (Private chats).
            return None, None, Budget(0.0, 0.0, 0, "stop")
        b = self._meter.budget()
        if b.state != "over":
            return None, None, b
        if b.action == "downgrade":
            low = cheapest(self._models, self._model_id)
            return None, low, b
        return BUDGET_STOP.format(cap=b.cap), None, b

    async def stream(self, request: ChatRequest) -> AsyncIterator[ProviderEvent]:
        scope = request.scope
        feature = scope.feature if scope else "chat"
        blocked, low, _ = self._budget_gate()
        model_id, route = self._model_id, request.route
        if blocked:
            self._meter.record(
                scope=scope, feature=feature, model=model_id, status="blocked", route="budget"
            )
            yield TurnError(blocked)
            return
        if low is not None:
            request = dataclasses.replace(
                request, model=low.model, thinking={"type": "disabled"}, effort="low"
            )
            model_id, route = low.id, f"budget: moved to {low.label}"
        started = time.monotonic()
        tools = 0
        recorded = False

        def record(status: str, done: TurnDone | None = None) -> None:
            nonlocal recorded
            recorded = True
            self._meter.record(
                scope=scope,
                feature=feature,
                model=model_id,
                status=status,
                usage=dict(done.usage) if done else None,
                cost=done.cost_usd if done else None,
                latency_ms=int((time.monotonic() - started) * 1000),
                tool_calls=tools,
                route=route,
            )

        try:
            async for ev in self._inner.stream(request):
                # Recorded as soon as the call ends, before the caller reacts to it (the
                # reply's budget notice must already count this call).
                if isinstance(ev, ToolStart):
                    tools += 1
                elif isinstance(ev, TurnDone) and not recorded:
                    record("ok", ev)
                elif isinstance(ev, TurnError) and not recorded:
                    record("error")
                yield ev
        finally:
            if not recorded:
                record("stopped")

    async def complete(
        self,
        model: str,
        system_prompt: str,
        prompt: str,
        scope: StorageScope | None = None,
        max_budget_usd: float | None = None,
    ) -> Completion:
        feature = scope.feature if scope else "other"
        blocked, low, _ = self._budget_gate()
        model_id, route = self._model_id, None
        if blocked:
            self._meter.record(
                scope=scope, feature=feature, model=model_id, status="blocked", route="budget"
            )
            raise BudgetExceededError(blocked)
        if low is not None:
            model, model_id, route = low.model, low.id, f"budget: moved to {low.label}"
        started = time.monotonic()
        status, result = "error", None
        try:
            result = await self._inner.complete(model, system_prompt, prompt, scope, max_budget_usd)
            status = "ok"
            return result
        except BaseException as exc:
            status = "stopped" if not isinstance(exc, Exception) else "error"
            raise
        finally:
            self._meter.record(
                scope=scope,
                feature=feature,
                model=model_id,
                status=status,
                usage=dict(result.usage) if result else None,
                cost=result.cost_usd if result else None,
                latency_ms=int((time.monotonic() - started) * 1000),
                route=route,
            )


# -- dashboard -------------------------------------------------------------------------
FEATURES = {
    "chat": "Chat",
    "research": "Research",
    "task": "Scheduled tasks",
    "telegram": "Telegram",
    "title": "Chat titles",
    "compaction": "Summaries",
    "self_check": "Self-check",
    "router": "Auto mode",
    "mcp": "Connections",
    "review": "Reviews",
    "other": "Other",
}


def dashboard(
    db: Session,
    meter: Meter,
    *,
    user_id: str | None,
    days: int,
    model_labels: dict[str, str],
    now: datetime | None = None,
) -> dict[str, Any]:
    """Spend per day, chat, feature and model over the last `days` days, the month's
    budget, prompt caching, and the latest Auto routing decisions. `user_id` None: the
    whole server (owner and admins only)."""
    now = now or datetime.now(UTC)
    since = (now - timedelta(days=days - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
    q = select(UsageEvent).where(UsageEvent.created_at >= since)
    if user_id is not None:
        q = q.where(UsageEvent.user_id == user_id)
    rows = list(db.scalars(q.order_by(UsageEvent.created_at)))

    def bucket() -> dict[str, Any]:
        return {"cost_usd": 0.0, "calls": 0, "input_tokens": 0, "output_tokens": 0}

    per_day: dict[str, dict[str, Any]] = {}
    for i in range(days):
        d = (since + timedelta(days=i)).date().isoformat()
        per_day[d] = {"day": d, **bucket()}
    per_feature: dict[str, dict[str, Any]] = {}
    per_model: dict[str, dict[str, Any]] = {}
    per_chat: dict[str, dict[str, Any]] = {}
    per_user: dict[str, dict[str, Any]] = {}
    totals = bucket() | {"latency_ms": 0, "tool_calls": 0, "errors": 0}
    cache_read = cache_write = uncached = 0
    saved_usd = 0.0
    prices = meter.settings.model_input_prices
    for r in rows:
        created = r.created_at if r.created_at.tzinfo else r.created_at.replace(tzinfo=UTC)
        day = created.astimezone(UTC).date().isoformat()
        targets = [
            per_day.setdefault(day, {"day": day, **bucket()}),
            per_feature.setdefault(r.feature, {"feature": r.feature, **bucket()}),
            per_model.setdefault(r.model, {"model": r.model, **bucket()}),
            totals,
        ]
        if r.conversation_id and user_id is not None:
            targets.append(
                per_chat.setdefault(r.conversation_id, {"id": r.conversation_id, **bucket()})
            )
        if user_id is None:
            uid = r.user_id or "-"
            targets.append(per_user.setdefault(uid, {"id": uid, **bucket()}))
        for t in targets:
            t["cost_usd"] += r.cost_usd
            t["calls"] += 1
            t["input_tokens"] += r.input_tokens
            t["output_tokens"] += r.output_tokens
        totals["latency_ms"] += r.latency_ms
        totals["tool_calls"] += r.tool_calls
        totals["errors"] += r.status in ("error", "blocked")
        cache_read += r.cache_read_tokens
        cache_write += r.cache_write_tokens
        uncached += r.input_tokens
        price = prices.get(r.model.split(":", 1)[-1])
        if price:
            # A cache read is billed at a tenth of the input price.
            saved_usd += r.cache_read_tokens * price * 0.9 / 1_000_000

    def done(items: list[dict[str, Any]], key: str = "cost_usd") -> list[dict[str, Any]]:
        for it in items:
            it["cost_usd"] = round(it["cost_usd"], 6)
        return sorted(items, key=lambda it: (-it[key], -it["calls"]))

    chats = done(list(per_chat.values()))[:10]
    if chats:
        # Only the person's own chats (the whole-server view has no per-chat list).
        titles = dict(
            db.execute(
                select(Conversation.id, Conversation.title).where(
                    Conversation.id.in_([c["id"] for c in chats]),
                    Conversation.user_id == user_id,
                )
            ).all()
        )
        for c in chats:
            c["title"] = titles.get(c["id"]) or "Deleted chat"
            if c["id"] not in titles:
                c["id"] = None
    users = done(list(per_user.values()))
    if users:
        names = dict(
            db.execute(
                select(User.id, User.username).where(User.id.in_([u["id"] for u in users]))
            ).all()
        )
        for u in users:
            u["name"] = names.get(u["id"]) or "Deleted account"
            u.pop("id")
    for f in per_feature.values():
        f["label"] = FEATURES.get(f["feature"], f["feature"].replace("_", " ").title())
    for m in per_model.values():
        m["label"] = model_labels.get(m["model"], m["model"])
    calls = totals["calls"]
    prompt_in = cache_read + cache_write + uncached
    routes = [
        {"at": r.created_at.isoformat(), "route": r.route, "model": r.model}
        for r in reversed(rows)
        if r.route and r.feature == "chat"
    ][:20]
    return {
        "days": days,
        "since": since.date().isoformat(),
        "scope": "me" if user_id else "all",
        "budget": meter.budget(db).as_dict(),
        "month_spent_usd": round(
            meter.spent(db) if user_id is None else _user_month(db, user_id), 6
        ),
        "totals": {
            "cost_usd": round(totals["cost_usd"], 6),
            "calls": calls,
            "input_tokens": totals["input_tokens"],
            "output_tokens": totals["output_tokens"],
            "tool_calls": totals["tool_calls"],
            "errors": totals["errors"],
            "avg_latency_ms": round(totals["latency_ms"] / calls) if calls else 0,
        },
        "per_day": [done([d])[0] for d in sorted(per_day.values(), key=lambda d: d["day"])],
        "per_feature": done(list(per_feature.values())),
        "per_model": done(list(per_model.values())),
        "per_chat": chats,
        "per_user": users if user_id is None else [],
        "cache": {
            "read_tokens": cache_read,
            "write_tokens": cache_write,
            "uncached_tokens": uncached,
            "hit_rate": round(cache_read / prompt_in, 4) if prompt_in else 0.0,
            "saved_usd": round(saved_usd, 6) if prices else None,
            "disabled": prompt_caching_disabled(),
        },
        "routes": routes,
    }


def _user_month(db: Session, user_id: str) -> float:
    total = db.scalar(
        select(func.coalesce(func.sum(UsageEvent.cost_usd), 0.0)).where(
            UsageEvent.created_at >= month_start(), UsageEvent.user_id == user_id
        )
    )
    return float(total or 0.0)
