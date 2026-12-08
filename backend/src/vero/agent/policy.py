"""Approval policy: one place that decides which actions always need the user's click.

Every tool belongs to an action class. Four classes are *protected*: sending (email,
messages, posts), deleting, paying and booking. A protected action always asks the person,
in every permission mode, whatever their own allow rules, a hook, "Always allow", a
trusted chat or a Research run say, and is queued (never run) when nobody is watching.
The owner can't loosen that either; they can only make other tools stricter or looser
(workspace tool policy: ask / deny / allow, see api/admin.py).

Built-in tools have a fixed class. Tools from connections (MCP) are classed from their
name and description: anything that looks like it sends, deletes, pays or books is
treated as protected. A wrong guess can only add a question, never skip one.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Literal

from vero.agent.permissions import Decision, Effect
from vero.agent.tools.base import ToolSpec

ActionClass = Literal["read", "write", "run", "send", "delete", "pay", "book"]
PROTECTED: frozenset[str] = frozenset({"send", "delete", "pay", "book"})
POLICY_EFFECTS: tuple[str, ...] = ("ask", "deny", "allow")

BUILTIN: dict[str, ActionClass] = {
    "email_send": "send",
    "calendar_create": "book",  # invites people by email, too
    "notes_delete": "delete",
    "todo_delete": "delete",
    "memory_forget": "delete",
    "email_draft": "write",
    # Suggestions and documents the person reviews: writes, though they need no click.
    "memory_propose": "write",
    "memory_graph_propose": "write",
    "artifact_create": "write",
    "artifact_update": "write",
    "notes_create": "write",
    "notes_update": "write",
    "todo_add": "write",
    "todo_complete": "write",
    "files_write": "run",
    "shell_run": "run",
    "python_run": "run",
}

# Word stems, matched on word boundaries in a connection tool's name and description.
_WORDS: dict[ActionClass, tuple[str, ...]] = {
    "pay": (
        "pay", "payment", "purchase", "buy", "checkout", "charge", "transfer", "refund",
        "invoice", "order", "subscribe", "donate", "withdraw", "wire", "tip",
    ),
    "book": (
        "book", "booking", "reserve", "reservation", "rsvp", "appointment", "schedule_event",
        "create_event", "invite",
    ),
    "send": (
        "send", "email", "mail", "message", "sms", "text_message", "post", "publish", "tweet",
        "reply", "forward", "share", "notify", "dm", "comment", "upload", "submit",
    ),
    "delete": (
        "delete", "remove", "erase", "destroy", "drop", "purge", "trash", "wipe", "unlink",
        "revoke", "cancel", "archive",
    ),
}  # fmt: skip
_PATTERNS = {
    cls: re.compile(r"(?<![a-z])(" + "|".join(map(re.escape, words)) + r")(?![a-z])")
    for cls, words in _WORDS.items()
}


def classify(spec: ToolSpec) -> ActionClass:
    """The action class of a tool (see module docstring)."""
    known = BUILTIN.get(spec.name)
    if known is not None:
        return known
    if spec.json_schema is not None:  # from a connection: judge by what it says it does
        text = f"{spec.name} {spec.description}".lower().replace("-", "_")
        words = re.sub(r"[^a-z_]+", " ", text).replace("_", " ")
        for cls in ("pay", "book", "send", "delete"):
            if _PATTERNS[cls].search(words):
                return cls
    if spec.always_ask:
        return "send"  # the safest reading of a tool that already insists on asking
    if spec.risk == "exec":
        return "run"
    if spec.risk == "write":
        return "write"
    return "read"


def is_protected(spec: ToolSpec) -> bool:
    return classify(spec) in PROTECTED


def apply(d: Decision, spec: ToolSpec, workspace: Mapping[str, str], *, tainted: bool) -> Decision:
    """The policy on top of the person's own decision (permissions.evaluate)."""
    cls = classify(spec)
    owner = workspace.get(spec.name)
    if owner == "deny":
        return Decision("deny", "policy", "the server's tool policy blocks this tool")
    if d.effect == "deny":
        return d
    if cls in PROTECTED:
        # Never "allow" without a click, whoever said so.
        return Decision("ask", "policy", f"{cls} actions always need your approval")
    if owner == "ask" and d.effect == "allow":
        return Decision("ask", "policy", "the server's tool policy asks for this tool")
    if (
        owner == "allow"
        and d.effect == "ask"
        and d.source == "mode"  # never over the person's own ask rules or hooks
        and not (spec.risk == "web" and tainted)
    ):
        return Decision("allow", "policy", "allowed by the server's tool policy")
    return d


def check_owner_choice(spec: ToolSpec | None, tool: str, effect: str) -> str | None:
    """Why the owner can't set this policy, or None if they can."""
    if effect not in POLICY_EFFECTS:
        return "The policy must be ask, deny or allow."
    if effect == "allow":
        cls = BUILTIN.get(tool) if spec is None else classify(spec)
        if cls in PROTECTED:
            return f"{tool} {cls}s on your behalf: it always needs approval."
    return None


def effects(rows: Mapping[str, str]) -> dict[str, Effect]:
    return {k: v for k, v in rows.items() if v in POLICY_EFFECTS}  # type: ignore[misc]
