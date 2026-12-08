"""Scheduled tasks and the actions they queued for approval.

Only the signed-in user (session + CSRF) creates, changes or runs a task, and only they
approve a queued action; every query is scoped to them.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy.orm import Session

from vero.api.deps import current_user, get_db
from vero.api.schemas import ObjId
from vero.models import PendingAction, ScheduledTask, TaskRun, User
from vero.services import tasks as svc
from vero.services.schedule import describe

router = APIRouter(prefix="/api", tags=["tasks"])

# SQLite gives times back without a zone; they are all UTC, so say so in every answer.
Utc = Annotated[datetime, AfterValidator(lambda d: d if d.tzinfo else d.replace(tzinfo=UTC))]


class TaskIn(BaseModel):
    # Either one sentence ("every weekday at 7am, brief me on …") or schedule + prompt.
    request: str | None = Field(default=None, max_length=svc.MAX_PROMPT + 200)
    schedule: str | None = Field(default=None, max_length=200)
    prompt: str | None = Field(default=None, max_length=svc.MAX_PROMPT)
    name: str | None = Field(default=None, max_length=120)
    timezone: str = Field(default="UTC", max_length=64)
    tools: list[str] = Field(default_factory=list, max_length=50)
    model: str | None = Field(default=None, max_length=200)


class TaskPatch(BaseModel):
    schedule: str | None = Field(default=None, max_length=200)
    prompt: str | None = Field(default=None, max_length=svc.MAX_PROMPT)
    name: str | None = Field(default=None, max_length=120)
    timezone: str | None = Field(default=None, max_length=64)
    tools: list[str] | None = Field(default=None, max_length=50)
    model: str | None = Field(default=None, max_length=200)
    enabled: bool | None = None


class RunOut(BaseModel):
    id: str
    task_id: str
    trigger: str
    attempt: int
    status: str
    output: str
    error: str | None
    cost_usd: float | None
    actions: int
    message_id: int | None
    started_at: Utc
    finished_at: Utc | None


class TaskOut(BaseModel):
    id: str
    name: str
    prompt: str
    kind: str
    schedule: str
    schedule_label: str
    timezone: str
    tools: list[str]
    model: str | None
    review: str | None = None
    enabled: bool
    next_run_at: Utc | None
    last_run_at: Utc | None
    retries: int
    conversation_id: str | None
    last_run: RunOut | None = None
    notify_channels: list[str] | None = None


class ActionOut(BaseModel):
    id: str
    task_id: str | None
    task_name: str | None = None
    conversation_id: str | None
    tool: str
    input: dict[str, Any]
    risk: str
    tainted: bool
    status: str
    result: str | None
    created_at: Utc
    decided_at: Utc | None


def _run(r: TaskRun) -> RunOut:
    return RunOut.model_validate(r, from_attributes=True)


def _task(db: Session, t: ScheduledTask) -> TaskOut:
    runs = svc.list_runs(db, t.user_id, t.id, limit=1)
    return TaskOut(
        id=t.id,
        name=t.name,
        prompt=t.prompt,
        kind=t.kind,
        schedule=t.schedule_text,
        schedule_label=describe(svc.schedule_of(t), t.timezone),
        timezone=t.timezone,
        tools=list(t.tools or []),
        model=t.model,
        review=t.review,
        enabled=t.enabled,
        next_run_at=t.next_run_at,
        last_run_at=t.last_run_at,
        retries=t.retries,
        conversation_id=t.conversation_id,
        last_run=_run(runs[0]) if runs else None,
        notify_channels=t.notify_channels,
    )


def _action(db: Session, a: PendingAction) -> ActionOut:
    out = ActionOut.model_validate(a, from_attributes=True)
    if a.task_id:
        t = db.get(ScheduledTask, a.task_id)
        out.task_name = t.name if t is not None else None
    return out


def _owned(db: Session, user: User, tid: str) -> ScheduledTask:
    t = svc.get_task(db, user.id, tid)
    if t is None:
        raise HTTPException(404, "Task not found")
    return t


@router.get("/tasks", response_model=list[TaskOut])
def tasks(user: User = Depends(current_user), db: Session = Depends(get_db)) -> list[TaskOut]:
    return [_task(db, t) for t in svc.list_tasks(db, user.id)]


@router.post("/tasks", response_model=TaskOut, status_code=201)
def create(
    body: TaskIn,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> TaskOut:
    try:
        if body.request:
            data = svc.from_request(body.request, body.timezone)
        elif body.schedule and body.prompt:
            data = svc.TaskInput(schedule=body.schedule, prompt=body.prompt, timezone=body.timezone)
        else:
            raise svc.TaskError("Give a schedule and what to do.")
        data.name, data.tools, data.model = body.name, body.tools, body.model
        t = svc.create_task(db, request.app.state.settings, user, data)
    except (svc.TaskError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from None
    db.commit()
    return _task(db, t)


@router.patch("/tasks/{tid}", response_model=TaskOut)
def edit(
    tid: ObjId,
    body: TaskPatch,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> TaskOut:
    t = _owned(db, user, tid)
    try:
        svc.update_task(
            db, request.app.state.settings, user, t, body.model_dump(exclude_unset=True)
        )
    except (svc.TaskError, ValueError) as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from None
    db.commit()
    return _task(db, t)


@router.delete("/tasks/{tid}", status_code=204)
def delete(tid: ObjId, user: User = Depends(current_user), db: Session = Depends(get_db)) -> None:
    t = _owned(db, user, tid)
    db.delete(t)
    from vero.services.audit import audit

    audit(db, user.id, "task.deleted", task=tid)
    db.commit()


@router.post("/tasks/{tid}/run", response_model=RunOut)
async def run_now(
    tid: ObjId, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> RunOut:
    _owned(db, user, tid)
    run_id = await request.app.state.tasks.run(tid, "manual")
    if run_id is None:
        raise HTTPException(409, "This task is running already.")
    db.expire_all()
    run = db.get(TaskRun, run_id)
    assert run is not None
    return _run(run)


@router.get("/tasks/{tid}/runs", response_model=list[RunOut])
def runs(
    tid: ObjId, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> list[RunOut]:
    _owned(db, user, tid)
    return [_run(r) for r in svc.list_runs(db, user.id, tid)]


@router.get("/actions", response_model=list[ActionOut])
def actions(
    status: str | None = "pending",
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> list[ActionOut]:
    if status not in (None, "pending", "done", "failed", "denied"):
        raise HTTPException(400, "Unknown status")
    return [_action(db, a) for a in svc.list_actions(db, user.id, status)]


@router.post("/actions/{aid}/approve", response_model=ActionOut)
async def approve(
    aid: ObjId, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> ActionOut:
    try:
        a = await svc.carry_out(request.app.state.chat, user.id, aid)
    except svc.TaskError as exc:
        raise HTTPException(404 if "No such" in str(exc) else 409, str(exc)) from None
    return _action(db, a)


@router.post("/actions/{aid}/deny", response_model=ActionOut)
def deny(
    aid: ObjId, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> ActionOut:
    try:
        a = svc.deny_action(db, user.id, aid)
    except svc.TaskError as exc:
        raise HTTPException(404 if "No such" in str(exc) else 409, str(exc)) from None
    db.commit()
    return _action(db, a)


# -- reviews ----------------------------------------------------------------------------------
class ReviewIn(BaseModel):
    enabled: bool
    time: str = Field(default="18:00", max_length=5)
    day: str | None = Field(default=None, max_length=10)
    timezone: str = Field(default="UTC", max_length=64)


@router.get("/reviews")
def reviews(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    from vero.services.reviews import get_reviews

    return get_reviews(db, user.id)


@router.put("/reviews/{kind}")
def set_review(
    kind: Literal["daily", "weekly"],
    body: ReviewIn,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from vero.services.reviews import ReviewError, get_reviews
    from vero.services.reviews import set_review as save

    try:
        save(db, request.app.state.settings, user, kind, body.enabled, body.time, body.day,
             body.timezone)  # fmt: skip
    except (ReviewError, ValueError) as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from None
    db.commit()
    return get_reviews(db, user.id)
