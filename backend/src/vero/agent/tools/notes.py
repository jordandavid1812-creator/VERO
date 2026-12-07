"""Notes and todos/reminders, stored per user. Every query filters on user_id."""

from __future__ import annotations

from datetime import UTC, datetime

from pydantic import AwareDatetime, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from vero.agent.tools.base import ToolArgs, ToolContext, ToolError, ToolSpec
from vero.models import Note, Todo, utcnow

ObjId = Field(pattern=r"^[a-f0-9]{32}$", description="The id shown by the list tool")


def _aware(dt: datetime | None) -> datetime | None:
    return dt if dt is None or dt.tzinfo else dt.replace(tzinfo=UTC)


# -- notes ------------------------------------------------------------------------------
class NoteList(ToolArgs):
    query: str | None = Field(default=None, max_length=200, description="Filter by text")


class NoteRead(ToolArgs):
    id: str = ObjId


class NoteCreate(ToolArgs):
    title: str = Field(min_length=1, max_length=200)
    content: str = Field(default="", max_length=50_000)


class NoteUpdate(ToolArgs):
    id: str = ObjId
    title: str | None = Field(default=None, min_length=1, max_length=200)
    content: str | None = Field(default=None, max_length=50_000)


class NoteDelete(ToolArgs):
    id: str = ObjId


def _note(ctx: ToolContext, db: Session, nid: str) -> Note:
    n = db.scalar(select(Note).where(Note.id == nid, Note.user_id == ctx.user_id))
    if n is None:
        raise ToolError("No note with that id")
    return n


async def _notes_list(ctx: ToolContext, a: NoteList) -> str:
    with ctx.db.session() as db:
        q = select(Note).where(Note.user_id == ctx.user_id).order_by(Note.updated_at.desc())
        if a.query:
            like = f"%{a.query}%"
            q = q.where(Note.title.ilike(like) | Note.content.ilike(like))
        notes = list(db.scalars(q.limit(50)))
    if not notes:
        return "No notes."
    return "\n".join(f"- [{n.id}] {n.title} ({len(n.content)} chars)" for n in notes)


async def _notes_read(ctx: ToolContext, a: NoteRead) -> str:
    with ctx.db.session() as db:
        n = _note(ctx, db, a.id)
        return f"# {n.title}\n\n{n.content}"


async def _notes_create(ctx: ToolContext, a: NoteCreate) -> str:
    with ctx.db.session() as db:
        n = Note(user_id=ctx.user_id, title=a.title, content=a.content)
        db.add(n)
        db.commit()
        return f"Created note [{n.id}] {n.title}"


async def _notes_update(ctx: ToolContext, a: NoteUpdate) -> str:
    if a.title is None and a.content is None:
        raise ToolError("Nothing to update")
    with ctx.db.session() as db:
        n = _note(ctx, db, a.id)
        if a.title is not None:
            n.title = a.title
        if a.content is not None:
            n.content = a.content
        db.commit()
        return f"Updated note [{n.id}] {n.title}"


async def _notes_delete(ctx: ToolContext, a: NoteDelete) -> str:
    with ctx.db.session() as db:
        n = _note(ctx, db, a.id)
        title = n.title
        db.delete(n)
        db.commit()
        return f"Deleted note {title}"


# -- todos / reminders -------------------------------------------------------------
class TodoList(ToolArgs):
    include_done: bool = False


class TodoAdd(ToolArgs):
    title: str = Field(min_length=1, max_length=300)
    remind_at: AwareDatetime | None = Field(
        default=None, description="Optional reminder time, ISO 8601 with a timezone offset"
    )


class TodoId(ToolArgs):
    id: str = ObjId


def _todo(ctx: ToolContext, db: Session, tid: str) -> Todo:
    t = db.scalar(select(Todo).where(Todo.id == tid, Todo.user_id == ctx.user_id))
    if t is None:
        raise ToolError("No todo with that id")
    return t


def todo_line(t: Todo, now: datetime) -> str:
    when = _aware(t.remind_at)
    tag = ""
    if when is not None:
        tag = f" (reminder {'DUE ' if when <= now and not t.done else ''}{when.isoformat()})"
    return f"- [{t.id}] [{'x' if t.done else ' '}] {t.title}{tag}"


async def _todo_list(ctx: ToolContext, a: TodoList) -> str:
    now = datetime.now(UTC)
    with ctx.db.session() as db:
        q = select(Todo).where(Todo.user_id == ctx.user_id)
        if not a.include_done:
            q = q.where(Todo.done.is_(False))
        todos = list(db.scalars(q.order_by(Todo.created_at).limit(100)))
    if not todos:
        return "No todos."

    # Due reminders first, then everything else in creation order.
    def due(t: Todo) -> bool:
        when = _aware(t.remind_at)
        return when is not None and when <= now and not t.done

    todos = [t for t in todos if due(t)] + [t for t in todos if not due(t)]
    return "\n".join(todo_line(t, now) for t in todos)


async def _todo_add(ctx: ToolContext, a: TodoAdd) -> str:
    with ctx.db.session() as db:
        t = Todo(user_id=ctx.user_id, title=a.title, remind_at=a.remind_at)
        db.add(t)
        db.commit()
        return f"Added {todo_line(t, datetime.now(UTC))[2:]}"


async def _todo_complete(ctx: ToolContext, a: TodoId) -> str:
    with ctx.db.session() as db:
        t = _todo(ctx, db, a.id)
        t.done, t.done_at = True, utcnow()
        db.commit()
        return f"Completed: {t.title}"


async def _todo_delete(ctx: ToolContext, a: TodoId) -> str:
    with ctx.db.session() as db:
        t = _todo(ctx, db, a.id)
        title = t.title
        db.delete(t)
        db.commit()
        return f"Deleted todo: {title}"


NOTE_TOOLS = [
    ToolSpec(
        "notes_list", "List the user's notes (optionally filtered).", NoteList, "safe", _notes_list
    ),
    ToolSpec("notes_read", "Read one note by id.", NoteRead, "safe", _notes_read),
    ToolSpec("notes_create", "Create a note.", NoteCreate, "write", _notes_create),
    ToolSpec(
        "notes_update", "Change a note's title or content.", NoteUpdate, "write", _notes_update
    ),
    ToolSpec("notes_delete", "Delete a note.", NoteDelete, "write", _notes_delete),
]
TODO_TOOLS = [
    ToolSpec(
        "todo_list",
        "List open todos and reminders (due reminders first).",
        TodoList,
        "safe",
        _todo_list,
    ),
    ToolSpec(
        "todo_add",
        "Add a todo; give remind_at to make it a reminder.",
        TodoAdd,
        "write",
        _todo_add,
    ),
    ToolSpec("todo_complete", "Mark a todo done.", TodoId, "write", _todo_complete),
    ToolSpec("todo_delete", "Delete a todo.", TodoId, "write", _todo_delete),
]
