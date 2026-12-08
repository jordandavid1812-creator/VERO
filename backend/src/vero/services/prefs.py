"""Layered settings: where each value comes from, and who may change it.

Layers, from lowest to highest priority:

1. default    built into Vero (the safe choice)
2. server     <data>/settings.json, written by whoever runs the server
3. workspace  set by the owner in Settings (stored in the database)
4. you        each person's own choice (users.preferences)

A higher layer replaces a lower one, with two exceptions that only the server file and
the owner can use:

* lock   fixes the value for everyone: lower layers can't change it. A server lock beats
         a workspace lock, and the owner can't change a setting the server file locked.
* max    for ordered settings (permission mode, share links), the loosest value anyone
         may pick. Values are listed strictest first, and the strictest limit applies.

Every value is reported with its source, so the UI can say "Locked by the owner" or
"Your choice". A settings.json that can't be used locks every setting at its built-in
default until it is fixed (the same "fail closed" rule as hooks.json).
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from vero.models import User, WorkspaceSetting, utcnow
from vero.services.audit import audit

log = logging.getLogger("vero.prefs")

Kind = Literal["choice", "bool", "int", "model", "shortcuts"]
Source = Literal["default", "server", "workspace", "you"]
MAX_FILE_BYTES = 100_000


class PrefError(ValueError):
    """A setting can't be changed as asked (message shown to the person)."""


@dataclass(frozen=True)
class Pref:
    key: str
    kind: Kind
    default: Any
    label: str
    group: str
    help: str = ""
    choices: tuple[str, ...] = ()
    # Choices are listed strictest first and a "max" limit may be set.
    ordered: bool = False
    # False: only the server file and the owner set it (e.g. share links).
    personal: bool = True
    low: int = 0
    high: int = 0


# Keyboard shortcuts: action -> key combination ("" switches it off).
SHORTCUT_ACTIONS: dict[str, tuple[str, str]] = {
    "new_chat": ("Mod+Shift+O", "Start a new chat"),
    "search": ("Mod+K", "Search chats"),
    "focus_composer": ("/", "Go to the message box"),
    "copy_last": ("Mod+Shift+C", "Copy Vero's last reply"),
    "help": ("Mod+/", "Show keyboard shortcuts"),
}
# Keys the browser or the system already uses: taking them would trap people.
RESERVED_COMBOS = {
    "Mod+T", "Mod+W", "Mod+N", "Mod+Q", "Mod+L", "Mod+R", "Mod+P", "Mod+S", "Mod+F",
    "Mod+Shift+T", "Mod+Shift+N", "Mod+Shift+W", "Mod+Shift+Q", "Mod+Shift+R",
    "Mod+C", "Mod+V", "Mod+X", "Mod+Z", "Mod+A", "Mod+Y", "Mod+Shift+Z",
    "Escape", "Enter", "Tab", "Shift+Tab",
}  # fmt: skip
_COMBO = re.compile(
    r"^(Mod\+)?(Alt\+)?(Shift\+)?([A-Z0-9]|[/.,;'\[\]\\=-]|F([1-9]|1[0-2])|Escape|Enter)$"
)

REGISTRY: dict[str, Pref] = {
    p.key: p
    for p in [
        Pref(
            "appearance.accent", "choice", "night", "Accent colour", "Appearance",
            "The colour of buttons, your messages and highlights.",
            choices=("night", "ocean", "dusk", "ember"),
        ),
        Pref(
            "appearance.text_size", "choice", "default", "Text size", "Appearance",
            choices=("small", "default", "large", "larger"),
        ),
        Pref(
            "appearance.motion", "choice", "system", "Motion", "Appearance",
            "\"Follow my device\" uses your device's reduce-motion setting.",
            choices=("system", "reduce", "full"),
        ),
        Pref(
            "chat.enter_to_send", "bool", True, "Enter sends the message", "Chat",
            "Off: Enter starts a new line and Ctrl+Enter (Cmd+Enter) sends.",
        ),
        Pref(
            "chat.default_model", "model", None, "Model for new chats", "Chat",
            "Empty: the server's default model.",
        ),
        Pref(
            "chat.default_mode", "choice", "think", "Thinking mode for new chats", "Chat",
            "Auto: Vero picks Quick, Think or Deep for each message. Quick: fastest model, "
            "no extended thinking. Think: thinks when it helps. Deep: strongest model, thinks "
            "longer and checks its answer.",
            choices=("auto", "quick", "think", "deep"),
        ),
        Pref(
            "chat.show_reasoning", "bool", True, "Show a summary of Vero's reasoning", "Chat",
            "Folded under the reply. Off: the summary isn't asked for or kept.",
        ),
        Pref(
            "chat.self_check", "choice", "deep", "Self-check answers", "Chat",
            "A second look before you see the answer: one review, and one revision if it finds "
            "a problem. Deep: Deep-mode replies. Factual: also replies with numbers, code, "
            "dates or advice (costs more).",
            choices=("off", "deep", "factual"),
        ),
        Pref(
            "chat.tool_steps", "choice", "collapsed", "Tool steps", "Chat",
            "Whether the steps Vero took are shown open or folded.",
            choices=("collapsed", "expanded"),
        ),
        Pref(
            "tools.permission_mode", "choice", "ask", "Permission mode", "Tools",
            "What Vero may do without asking.",
            choices=("read_only", "ask", "trusted"), ordered=True,
        ),
        Pref(
            "memory.enabled", "bool", True, "Memory", "Memory",
            "Let Vero use and suggest saved memories.",
        ),
        Pref(
            "memory.graph_auto_save", "bool", False, "Save graph facts without asking", "Memory",
            "Off: every fact Vero suggests for your knowledge graph waits for your review. "
            "On: saved at once (never after Vero read a web page or document).",
        ),
        Pref(
            "voice.read_aloud", "bool", False, "Read replies aloud", "Voice",
            "Vero speaks its replies as they arrive. Tap the speaker or start talking to "
            "interrupt.",
        ),
        Pref(
            "voice.keep_recordings", "bool", False, "Keep voice recordings", "Voice",
            "Off: what you say is turned into text and the recording is thrown away at once. "
            "On: recordings are kept with the chat (deleted with it).",
        ),
        Pref(
            "shortcuts.enabled", "bool", True, "Keyboard shortcuts", "Keyboard",
        ),
        Pref(
            "shortcuts.keys", "shortcuts",
            {a: combo for a, (combo, _) in SHORTCUT_ACTIONS.items()},
            "Shortcut keys", "Keyboard",
        ),
        Pref(
            "sharing.links", "choice", "off", "Share links", "Sharing",
            "Read-only links to a chat. \"Members\": only people with an account here can "
            "open them. \"Anyone\": anyone who has the link.",
            choices=("off", "members", "public"), ordered=True, personal=False,
        ),
        Pref(
            "sharing.max_days", "int", 30, "Longest a share link lasts (days)", "Sharing",
            personal=False, low=1, high=365,
        ),
    ]
}  # fmt: skip


# -- validation -----------------------------------------------------------------------------
def validate(pref: Pref, value: Any, models: Iterable[str] = ()) -> Any:
    """The value in its stored form. Raises PrefError."""
    if pref.kind == "choice":
        if value not in pref.choices:
            raise PrefError(f"{pref.label}: choose one of {', '.join(pref.choices)}.")
        return value
    if pref.kind == "bool":
        if not isinstance(value, bool):
            raise PrefError(f"{pref.label}: use true or false.")
        return value
    if pref.kind == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            raise PrefError(f"{pref.label}: use a whole number.")
        if not pref.low <= value <= pref.high:
            raise PrefError(f"{pref.label}: use {pref.low} to {pref.high}.")
        return value
    if pref.kind == "model":
        if value is None:
            return None
        allowed = set(models)
        if not isinstance(value, str) or value not in allowed:
            raise PrefError(f"{pref.label}: that model is not available on this server.")
        return value
    if pref.kind == "shortcuts":
        return _shortcuts(value)
    raise PrefError("Unknown setting type.")  # pragma: no cover


def _shortcuts(value: Any) -> dict[str, str]:
    if not isinstance(value, dict):
        raise PrefError("Shortcut keys: give a list of actions and keys.")
    out = {a: combo for a, (combo, _) in SHORTCUT_ACTIONS.items()}
    seen: dict[str, str] = {}
    for action, combo in value.items():
        if action not in SHORTCUT_ACTIONS:
            raise PrefError(f"Unknown shortcut action {str(action)[:40]!r}.")
        if not isinstance(combo, str):
            raise PrefError("Shortcut keys must be text.")
        combo = combo.strip()
        if combo:
            if not _COMBO.match(combo):
                raise PrefError(f"{combo[:30]!r} is not a key combination Vero understands.")
            if combo in RESERVED_COMBOS:
                raise PrefError(f"{combo} is used by your browser or the message box.")
        out[action] = combo
    for action, combo in out.items():
        if combo and combo in seen:
            raise PrefError(f"{combo} is used for two actions.")
        if combo:
            seen[combo] = action
    return out


def _looser(pref: Pref, a: Any, b: Any) -> bool:
    """True if a allows more than b (ordered settings only)."""
    return pref.choices.index(a) > pref.choices.index(b)


# -- the operator's file ----------------------------------------------------------------------
@dataclass
class ServerLayer:
    defaults: dict[str, Any] = field(default_factory=dict)
    locked: dict[str, Any] = field(default_factory=dict)
    maxima: dict[str, Any] = field(default_factory=dict)
    error: str | None = None


_file_cache: dict[Path, tuple[tuple[int, int] | None, ServerLayer]] = {}


def _signature(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def parse_server_file(data: Any, models: Iterable[str] = ()) -> ServerLayer:
    """{"defaults": {...}, "locked": {...}, "max": {...}}. Raises PrefError."""
    if not isinstance(data, dict):
        raise PrefError("the file must contain a JSON object")
    unknown = set(data) - {"defaults", "locked", "max"}
    if unknown:
        raise PrefError(f"unknown section {sorted(unknown)[0]!r}")
    layer = ServerLayer()
    models = list(models)
    for section, target in (
        ("defaults", layer.defaults),
        ("locked", layer.locked),
        ("max", layer.maxima),
    ):
        part = data.get(section, {})
        if not isinstance(part, dict):
            raise PrefError(f"{section} must be an object")
        for key, value in part.items():
            pref = REGISTRY.get(key)
            if pref is None:
                raise PrefError(f"{section}: unknown setting {str(key)[:60]!r}")
            if section == "max" and not pref.ordered:
                raise PrefError(f"max: {key} has no order, use locked instead")
            try:
                target[key] = validate(pref, value, models)
            except PrefError as exc:
                raise PrefError(f"{section}.{key}: {exc}") from None
    return layer


def load_server_layer(path: Path, models: Iterable[str] = ()) -> ServerLayer:
    """The operator's file, re-read when it changes. Missing: an empty layer. Broken:
    a layer with the error set (resolve() then locks everything at its default)."""
    sig = _signature(path)
    cached = _file_cache.get(path)
    if cached is not None and cached[0] == sig:
        return cached[1]
    if sig is None:
        layer = ServerLayer()
    else:
        try:
            raw = path.read_bytes()
            if len(raw) > MAX_FILE_BYTES:
                raise PrefError("the file is too large")
            layer = parse_server_file(json.loads(raw.decode("utf-8")), models)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, PrefError) as exc:
            layer = ServerLayer(error=f"{path.name}: {exc}")
            log.error("server settings can't be used, every setting is locked: %s", exc)
    _file_cache[path] = (sig, layer)
    return layer


# -- resolution -----------------------------------------------------------------------------
@dataclass
class Resolved:
    key: str
    value: Any
    source: Source
    locked_by: Literal["server", "workspace"] | None = None
    max: Any = None
    max_by: Literal["server", "workspace"] | None = None


@dataclass
class WorkspaceEntry:
    value: Any = None
    has_value: bool = False
    locked: bool = False
    max: Any = None


def workspace_layer(db: Session) -> dict[str, WorkspaceEntry]:
    out: dict[str, WorkspaceEntry] = {}
    for row in db.scalars(select(WorkspaceSetting)):
        if row.key in REGISTRY:
            out[row.key] = WorkspaceEntry(
                value=row.value, has_value=row.has_value, locked=row.locked, max=row.max_value
            )
    return out


def resolve_all(
    server: ServerLayer, workspace: dict[str, WorkspaceEntry], mine: dict[str, Any]
) -> dict[str, Resolved]:
    out: dict[str, Resolved] = {}
    for key, pref in REGISTRY.items():
        if server.error is not None:
            out[key] = Resolved(key, pref.default, "server", locked_by="server")
            continue
        r = Resolved(key, pref.default, "default")
        if key in server.defaults:
            r.value, r.source = server.defaults[key], "server"
        ws = workspace.get(key)
        if ws is not None and ws.has_value:
            r.value, r.source = ws.value, "workspace"
        if pref.personal and key in mine:
            r.value, r.source = mine[key], "you"
        if key in server.locked:
            r.value, r.source, r.locked_by = server.locked[key], "server", "server"
        elif ws is not None and ws.locked and ws.has_value:
            r.value, r.source, r.locked_by = ws.value, "workspace", "workspace"
        if pref.ordered:
            for by, limit in (("server", server.maxima.get(key)), ("workspace", ws and ws.max)):
                if limit is None or limit not in pref.choices:
                    continue
                if r.max is None or _looser(pref, r.max, limit):
                    r.max, r.max_by = limit, by  # type: ignore[assignment]
            if r.max is not None and _looser(pref, r.value, r.max):
                r.value = r.max
                r.source = r.max_by or r.source
        out[key] = r
    return out


class Prefs:
    """Reads and writes layered settings for the app (one per process)."""

    def __init__(self, path: Path, models: Callable[[], Iterable[str]] = lambda: ()) -> None:
        self.path = path
        self._models = models

    def server(self) -> ServerLayer:
        return load_server_layer(self.path, self._models())

    def resolve(self, db: Session, user: User | None) -> dict[str, Resolved]:
        mine = dict(user.preferences or {}) if user is not None else {}
        clean = {k: v for k, v in mine.items() if k in REGISTRY}
        return resolve_all(self.server(), workspace_layer(db), clean)

    def value(self, db: Session, user: User | None, key: str) -> Any:
        return self.resolve(db, user)[key].value

    def allow_rules_ok(self, db: Session, user: User | None) -> bool:
        """Whether a person's own "allow" rules count. Not while the owner or the server
        keeps their permission mode below Trusted (a lock or a limit): an "allow all
        tools" rule would otherwise be Trusted mode under another name."""
        r = self.resolve(db, user)["tools.permission_mode"]
        if r.locked_by is not None and r.value != "trusted":
            return False
        return r.max is None or r.max == "trusted"

    # -- a person's own choices ------------------------------------------------------------
    def set_mine(self, db: Session, user: User, key: str, value: Any) -> Resolved:
        pref = REGISTRY.get(key)
        if pref is None:
            raise PrefError("Unknown setting.")
        if not pref.personal:
            raise PrefError(f"{pref.label} is set by the owner for everyone.")
        current = self.resolve(db, user)[key]
        if current.locked_by is not None:
            who = "the server" if current.locked_by == "server" else "the owner"
            raise PrefError(f"{pref.label} is locked by {who}.")
        value = validate(pref, value, self._models())
        if pref.ordered and current.max is not None and _looser(pref, value, current.max):
            raise PrefError(f"{pref.label}: the most allowed here is {current.max}.")
        prefs = dict(user.preferences or {})
        old = prefs.get(key)
        prefs[key] = value
        user.preferences = prefs
        if old != value:
            audit(db, user.id, "settings.changed", key=key, value=_brief(value))
        return self.resolve(db, user)[key]

    def reset_mine(self, db: Session, user: User, key: str) -> Resolved:
        if key not in REGISTRY:
            raise PrefError("Unknown setting.")
        prefs = dict(user.preferences or {})
        if key in prefs:
            del prefs[key]
            user.preferences = prefs
            audit(db, user.id, "settings.reset", key=key)
        return self.resolve(db, user)[key]

    # -- the owner's workspace layer ----------------------------------------------------------
    def set_workspace(
        self,
        db: Session,
        owner: User,
        key: str,
        *,
        value: Any = None,
        has_value: bool,
        locked: bool = False,
        max_value: Any = None,
    ) -> None:
        pref = REGISTRY.get(key)
        if pref is None:
            raise PrefError("Unknown setting.")
        server = self.server()
        if server.error is not None:
            raise PrefError("The server's settings file can't be used; fix it first.")
        if key in server.locked:
            raise PrefError(f"{pref.label} is locked in the server's settings file.")
        if has_value:
            value = validate(pref, value, self._models())
        elif locked:
            raise PrefError("Choose a value to lock.")
        if max_value is not None:
            if not pref.ordered:
                raise PrefError(f"{pref.label} has no order to limit; lock it instead.")
            max_value = validate(pref, max_value, self._models())
            if has_value and _looser(pref, value, max_value):
                raise PrefError("The default can't allow more than the limit.")
        server_max = server.maxima.get(key)
        if (
            pref.ordered
            and has_value
            and server_max is not None
            and _looser(pref, value, server_max)
        ):
            raise PrefError(f"The server's settings file allows at most {server_max}.")
        row = db.get(WorkspaceSetting, key)
        if row is None:
            row = WorkspaceSetting(key=key)
            db.add(row)
        row.value = value if has_value else None
        row.has_value = has_value
        row.locked = locked
        row.max_value = max_value
        row.updated_by = owner.id
        row.updated_at = utcnow()
        audit(
            db,
            owner.id,
            "settings.workspace_changed",
            key=key,
            value=_brief(value) if has_value else None,
            locked=locked,
            max=max_value,
        )

    def reset_workspace(self, db: Session, owner: User, key: str) -> None:
        row = db.get(WorkspaceSetting, key)
        if row is not None:
            db.delete(row)
            audit(db, owner.id, "settings.workspace_reset", key=key)


def _brief(value: Any) -> Any:
    if isinstance(value, dict):
        return "(shortcuts)"
    return value
