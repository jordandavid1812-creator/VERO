"""Scheduled tasks: create and keep them, run them when due, retry failures, record runs,
and carry out actions only after the user approves them.

Runs are unattended (agent/runtime.py): reading tools work, everything else becomes a
PendingAction. Each task has its own chat, so every run's reply is kept and can be read
or continued like any chat.

Claiming a due task is one UPDATE ... WHERE next_run_at = <the time read>, so even with
several API processes a run starts once.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from vero.agent.permissions import MODES, Mode, Rule, evaluate
from vero.agent.runtime import TOOL_TIMEOUT, Unattended, urls_in
from vero.agent.tools.base import ToolContext, ToolError, ToolInputError
from vero.agent.tools.google_tools import BY_SERVICE, account_tools
from vero.agent.tools.registry import MEMORY_TOOL_NAMES, tools_for_chat
from vero.config import Settings
from vero.db import Database
from vero.models import (
    Conversation,
    PendingAction,
    PermissionRule,
    ScheduledTask,
    TaskRun,
    User,
    utcnow,
)
from vero.security.redact import redact
from vero.services.audit import audit
from vero.services.schedule import (
    Schedule,
    ScheduleError,
    parse_schedule,
    split_request,
    zone,
)

if TYPE_CHECKING:
    from vero.notify.service import NotifyService


if TYPE_CHECKING:
    from vero.services.chat import ChatService

log = logging.getLogger("vero.tasks")

MAX_TASKS = 25
MAX_PROMPT = 4000
MAX_RETRIES = 2  # after the first failure: two more tries, then wait for the next time
RETRY_BASE = timedelta(minutes=2)
POLL_SECONDS = 20.0
RUN_TIMEOUT = 600.0
OUTPUT_CHARS = 20000


class TaskError(ValueError):
    pass


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def schedule_of(t: ScheduledTask) -> Schedule:
    return Schedule(t.kind, cron=t.cron, run_at=_aware(t.run_at), text=t.schedule_text)


# -- create / change ---------------------------------------------------------------------
@dataclass
class TaskInput:
    schedule: str
    prompt: str
    timezone: str
    name: str | None = None
    tools: list[str] | None = None
    model: str | None = None


def from_request(text: str, timezone: str) -> TaskInput:
    """'every weekday at 7am, brief me on my calendar' → schedule + prompt."""
    when, what = split_request(text)
    return TaskInput(schedule=when, prompt=what, timezone=timezone)


def _name(prompt: str) -> str:
    words = prompt.split()
    name = " ".join(words[:7])
    return (name[:1].upper() + name[1:])[:120] + ("…" if len(words) > 7 else "")


def account_tools_of(db: Session, user_id: str) -> dict[str, Any]:
    from vero.integrations.google import get_account, services_of

    account = get_account(db, user_id)
    scopes = list(account.scopes or []) if account is not None else []
    return {t.name: t for svc in services_of(scopes) for t in BY_SERVICE.get(svc, ())}


def _check(db: Session, settings: Settings, user: User, data: TaskInput) -> Schedule:
    prompt = data.prompt.strip()
    if not prompt:
        raise TaskError("Say what Vero should do.")
    if len(prompt) > MAX_PROMPT:
        raise TaskError(f"Keep the task under {MAX_PROMPT} characters.")
    if redact(prompt) != prompt:
        raise TaskError("A task can't contain passwords or keys.")
    try:
        sched = parse_schedule(data.schedule, data.timezone)
    except ScheduleError as exc:
        raise TaskError(str(exc)) from None
    offered = tools_for_chat(settings, None, account_tools_of(db, user.id))
    unknown = [t for t in data.tools or [] if t not in offered]
    if unknown:
        raise TaskError(f"These tools aren't available: {', '.join(unknown)}")
    return sched


def create_task(db: Session, settings: Settings, user: User, data: TaskInput) -> ScheduledTask:
    count = len(list(db.scalars(select(ScheduledTask.id).where(ScheduledTask.user_id == user.id))))
    if count >= MAX_TASKS:
        raise TaskError(f"You can have up to {MAX_TASKS} scheduled tasks.")
    sched = _check(db, settings, user, data)
    now = datetime.now(UTC)
    t = ScheduledTask(
        user_id=user.id,
        name=(data.name or "").strip()[:120] or _name(data.prompt.strip()),
        prompt=data.prompt.strip(),
        kind=sched.kind,
        schedule_text=data.schedule.strip()[:200],
        cron=sched.cron,
        run_at=sched.run_at,
        timezone=data.timezone,
        tools=list(data.tools or []),
        model=data.model,
        enabled=True,
        next_run_at=sched.next_after(now, zone(data.timezone)),
    )
    db.add(t)
    db.flush()
    audit(db, user.id, "task.created", task=t.id, schedule=t.schedule_text, tools=len(t.tools))
    return t


def update_task(
    db: Session, settings: Settings, user: User, t: ScheduledTask, changes: dict[str, Any]
) -> ScheduledTask:
    if t.review and any(k in changes for k in ("prompt", "tools", "model")):
        raise TaskError("Change a review in its review settings.")
    data = TaskInput(
        schedule=changes.get("schedule") or t.schedule_text,
        prompt=changes.get("prompt") or t.prompt,
        timezone=changes.get("timezone") or t.timezone,
        name=changes.get("name") or t.name,
        tools=changes["tools"] if changes.get("tools") is not None else list(t.tools or []),
        model=changes.get("model", t.model),
    )
    sched = _check(db, settings, user, data)
    t.name, t.prompt, t.timezone = data.name or t.name, data.prompt.strip(), data.timezone
    t.kind, t.cron, t.run_at = sched.kind, sched.cron, sched.run_at
    t.schedule_text = data.schedule.strip()[:200]
    t.tools, t.model = list(data.tools or []), data.model
    if "enabled" in changes and changes["enabled"] is not None:
        t.enabled = bool(changes["enabled"])
    t.retries = 0
    t.next_run_at = sched.next_after(datetime.now(UTC), zone(t.timezone)) if t.enabled else None
    if t.enabled and t.next_run_at is None:
        raise TaskError("That time has already passed.")
    audit(db, user.id, "task.updated", task=t.id, enabled=t.enabled)
    return t


def get_task(db: Session, user_id: str, tid: str) -> ScheduledTask | None:
    t = db.get(ScheduledTask, tid)
    return t if t is not None and t.user_id == user_id else None


def list_tasks(db: Session, user_id: str) -> list[ScheduledTask]:
    return list(
        db.scalars(
            select(ScheduledTask)
            .where(ScheduledTask.user_id == user_id)
            .order_by(ScheduledTask.created_at)
        )
    )


def list_runs(db: Session, user_id: str, task_id: str, limit: int = 30) -> list[TaskRun]:
    return list(
        db.scalars(
            select(TaskRun)
            .where(TaskRun.user_id == user_id, TaskRun.task_id == task_id)
            .order_by(TaskRun.started_at.desc())
            .limit(limit)
        )
    )


def list_actions(db: Session, user_id: str, status: str | None = "pending") -> list[PendingAction]:
    q = select(PendingAction).where(PendingAction.user_id == user_id)
    if status:
        q = q.where(PendingAction.status == status)
    return list(db.scalars(q.order_by(PendingAction.created_at.desc()).limit(100)))


def _after_run(t: ScheduledTask, ok: bool, now: datetime) -> None:
    """When the task runs next: retry soon after a failure, else at its next time."""
    if not ok and t.retries < MAX_RETRIES:
        t.retries += 1
        t.next_run_at = now + RETRY_BASE * (2 ** (t.retries - 1))
        return
    t.retries = 0
    # A one-time task is finished once its run ends (done, or out of retries).
    nxt = None if t.kind == "once" else schedule_of(t).next_after(now, zone(t.timezone))
    t.next_run_at = nxt
    if nxt is None:  # a one-time task that has run (or given up)
        t.enabled = False


# -- running -------------------------------------------------------------------------------
class TaskRunner:
    def __init__(self, db: Database, settings: Settings, chat: ChatService) -> None:
        self.db = db
        self.settings = settings
        self.chat = chat
        self._running: set[str] = set()
        self.notifier: NotifyService | None = None  # set by the app (notify/service.py)
        self._tasks: set[asyncio.Task[Any]] = set()

    def due(self, now: datetime | None = None) -> list[tuple[str, datetime]]:
        now = now or datetime.now(UTC)
        with self.db.session() as db:
            rows = db.execute(
                select(ScheduledTask.id, ScheduledTask.next_run_at).where(
                    ScheduledTask.enabled.is_(True),
                    ScheduledTask.next_run_at.is_not(None),
                    ScheduledTask.next_run_at <= now,
                )
            ).all()
        return [(r[0], r[1]) for r in rows if r[1] is not None]

    def claim(self, task_id: str, seen: datetime) -> bool:
        """Takes a due task for this process: only one claimant sees its row change."""
        with self.db.session() as db:
            res = db.execute(
                update(ScheduledTask)
                .where(ScheduledTask.id == task_id, ScheduledTask.next_run_at == seen)
                .values(next_run_at=None)
            )
            db.commit()
            return bool(res.rowcount)  # type: ignore[attr-defined]

    async def tick(self, now: datetime | None = None) -> list[str]:
        """Starts every due task once; returns their ids."""
        started = []
        for tid, seen in self.due(now):
            if tid in self._running or not self.claim(tid, seen):
                continue
            with self.db.session() as db:
                t = db.get(ScheduledTask, tid)
                trigger = "retry" if t is not None and t.retries else "schedule"
            started.append(tid)
            job = asyncio.create_task(self.run(tid, trigger))
            self._tasks.add(job)
            job.add_done_callback(self._tasks.discard)
        return started

    async def loop(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception:
                log.exception("scheduler tick failed")
            await asyncio.sleep(POLL_SECONDS)

    def _conversation(self, db: Session, t: ScheduledTask) -> str:
        conv = db.get(Conversation, t.conversation_id) if t.conversation_id else None
        if conv is None or conv.user_id != t.user_id:
            conv = Conversation(
                user_id=t.user_id,
                model=t.model or self.settings.default_model,
                title=f"Scheduled: {t.name}"[:200],
                title_generated=True,
                mode="think",
            )
            db.add(conv)
            db.flush()
            t.conversation_id = conv.id
        return conv.id

    async def run(self, task_id: str, trigger: str = "schedule") -> str | None:
        """One run of a task. Returns the run id (None if the task is gone or busy)."""
        if task_id in self._running:
            return None
        self._running.add(task_id)
        try:
            return await self._run(task_id, trigger)
        finally:
            self._running.discard(task_id)

    async def _run(self, task_id: str, trigger: str) -> str | None:
        with self.db.session() as db:
            t = db.get(ScheduledTask, task_id)
            if t is None:
                return None
            cid = self._conversation(db, t)
            run = TaskRun(
                task_id=t.id,
                user_id=t.user_id,
                trigger=trigger,
                attempt=t.retries + 1 if trigger == "retry" else 1,
                status="running",
            )
            db.add(run)
            db.commit()
            run_id, user_id, model = run.id, t.user_id, t.model
            unattended = Unattended(t.id, run_id, allowed_urls=urls_in(t.prompt))
            only: list[str] | None
            if t.review:  # facts from the database; the model only writes, with no tools
                from vero.services.reviews import build_prompt

                prompt, only = build_prompt(db, t, datetime.now(UTC)), []
            else:
                local = datetime.now(UTC).astimezone(zone(t.timezone))
                prompt = (
                    f'Scheduled run of the task "{t.name}" at {local:%A %d %B %Y, %H:%M} '
                    f"({t.timezone}). The user isn't watching: reading tools work, and anything "
                    f"that would act is saved for their approval instead.\n\n{t.prompt}"
                )
                only = list(t.tools or []) or None
        parts: list[str] = []
        error: str | None = None
        cost: float | None = None
        message_id: int | None = None
        try:
            gen = await self.chat.run_turn(
                user_id, cid, prompt, model, unattended=unattended, only_tools=only
            )

            async def consume() -> None:
                nonlocal error, cost, message_id
                async for ev in gen:
                    if ev["event"] == "delta":
                        parts.append(ev["data"]["text"])
                    elif ev["event"] == "checked":
                        parts[:] = [ev["data"]["text"]]
                    elif ev["event"] == "done":
                        cost = ev["data"].get("cost_usd")
                        message_id = ev["data"].get("message_id")
                    elif ev["event"] == "error":
                        error = str(ev["data"].get("message") or "failed")

            await asyncio.wait_for(consume(), timeout=RUN_TIMEOUT)
        except TimeoutError:
            error = "The run took too long and was stopped."
        except Exception as exc:
            error = str(exc)[:300] or type(exc).__name__
        now = datetime.now(UTC)
        ok = error is None
        with self.db.session() as db:
            done = db.get(TaskRun, run_id)
            t = db.get(ScheduledTask, task_id)
            if done is not None:
                run = done
                run.status = "ok" if ok else "error"
                run.output = "".join(parts)[:OUTPUT_CHARS]
                run.error = error[:500] if error else None
                run.cost_usd = cost
                run.actions = len(unattended.queued)
                run.message_id = message_id
                run.finished_at = now
            if t is not None and self.notifier is not None and trigger != "manual":
                self.notifier.task_ran(db, t, ok, len(unattended.queued))
            if t is not None:
                t.last_run_at = now
                if trigger != "manual" or not ok:
                    _after_run(t, ok, now)
                elif t.next_run_at is None and t.enabled:
                    t.next_run_at = schedule_of(t).next_after(now, zone(t.timezone))
            audit(
                db,
                user_id,
                "task.ran",
                task=task_id,
                run=run_id,
                trigger=trigger,
                ok=ok,
                actions=len(unattended.queued),
                cost_usd=cost,
            )
            db.commit()
        return run_id


# -- approving queued actions -------------------------------------------------------------
async def carry_out(chat: ChatService, user_id: str, action_id: str) -> PendingAction:
    """The user approved: run the tool once, under the permissions and hooks as they are
    now (a deny rule or hook added since still blocks it)."""
    settings = chat.settings
    with chat.db.session() as db:
        a = db.get(PendingAction, action_id)
        if a is None or a.user_id != user_id:
            raise TaskError("No such action.")
        if a.status != "pending":
            raise TaskError("This action was already decided.")
        user = db.get(User, user_id)
        connected = chat.mcp.specs_for(user.role if user else None) if chat.mcp else {}
        connected = {**connected, **account_tools(chat.db, user_id)}
        tools = tools_for_chat(settings, None, connected)
        memory_on = settings.enable_memory and bool(
            user and chat.prefs.value(db, user, "memory.enabled")
        )
        if not memory_on:
            tools = {n: t for n, t in tools.items() if n not in MEMORY_TOOL_NAMES}
        spec = tools.get(a.tool)
        chosen = chat.prefs.value(db, user, "tools.permission_mode") if user else "ask"
        mode: Mode = chosen if chosen in MODES else "ask"
        rules = [
            Rule(effect=r.effect, tool=r.tool, domain=r.domain)  # type: ignore[arg-type]
            for r in db.scalars(select(PermissionRule).where(PermissionRule.user_id == user_id))
        ]
        tool, args, cid = a.tool, dict(a.input), a.conversation_id
        # Claim it, so a second click can't run it twice.
        a.status = "running"
        db.commit()
    result, status = "", "done"
    if spec is None:
        result, status = "This tool is no longer available.", "failed"
    else:
        effects = await chat.hooks.run_pre_tool(tool, args)
        d = evaluate(tool, spec.risk, args, mode=mode, rules=rules, hook_effects=effects)
        if d.effect == "deny":
            result, status = f"Not allowed now: {d.reason or 'blocked by your settings'}.", "failed"
        else:
            ctx = ToolContext(
                user_id=user_id,
                conversation_id=cid or "",
                db=chat.db,
                settings=settings,
                **chat.tool_context_overrides,
            )
            ctx.extra.setdefault("knowledge", chat.knowledge)
            try:
                parsed = spec.validate(args)
                result = await asyncio.wait_for(spec.handler(ctx, parsed), timeout=TOOL_TIMEOUT)
            except (ToolError, ToolInputError) as exc:
                result, status = str(exc), "failed"
            except TimeoutError:
                result, status = "The tool timed out.", "failed"
            except Exception:
                log.exception("approved action %s failed", action_id)
                result, status = "The tool failed unexpectedly.", "failed"
            result = await chat.hooks.run_post_tool(tool, args, result)
    with chat.db.session() as db:
        a2 = db.get(PendingAction, action_id)
        assert a2 is not None
        a2.status = status
        a2.result = redact(result)[:4000]
        a2.decided_at = utcnow()
        audit(db, user_id, f"action.{'approved' if status == 'done' else 'failed'}",
              pending=action_id, tool=tool)  # fmt: skip
        db.commit()
        db.refresh(a2)
        return a2


def deny_action(db: Session, user_id: str, action_id: str) -> PendingAction:
    a = db.get(PendingAction, action_id)
    if a is None or a.user_id != user_id:
        raise TaskError("No such action.")
    if a.status != "pending":
        raise TaskError("This action was already decided.")
    a.status = "denied"
    a.decided_at = utcnow()
    audit(db, user_id, "action.denied", pending=action_id, tool=a.tool)
    return a
