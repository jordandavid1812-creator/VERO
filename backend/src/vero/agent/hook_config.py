"""Operator hooks from a JSON file (default <data dir>/hooks.json).

Hooks here can only make Vero stricter: refuse or pause a tool call, remove text from
tool output, refuse a message, or record that a reply finished. None of them can allow
something the permission settings would not, and none of them runs a program (a hook
that runs commands would be a way to run code on the server; see SECURITY.md).

    {
      "pre_tool_use": [
        {"tools": ["web_fetch"], "match": "intranet\\.example", "action": "deny",
         "reason": "Internal sites are off limits"},
        {"tools": ["mcp_*"], "action": "ask"}
      ],
      "post_tool_use": [
        {"tools": ["*"], "redact": "\\b\\d{3}-\\d{2}-\\d{4}\\b", "replacement": "[removed]"}
      ],
      "user_prompt_submit": [
        {"match": "(?i)\\bpassword\\s*[:=]", "message": "Please don't paste passwords here."}
      ],
      "stop": [{"action": "audit"}]
    }

"match" is a regular expression searched in the tool input (as JSON) or the message.
If the file exists but cannot be used, every tool call is refused until it is fixed:
a broken safety rule must not silently turn into no rule.
"""

from __future__ import annotations

import fnmatch
import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import regex
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from vero.agent.hooks import (
    HookBlocked,
    HookRegistry,
    PostToolHook,
    PreToolHook,
    PromptHook,
    default_hooks,
)
from vero.agent.permissions import Effect
from vero.db import Database
from vero.services.audit import audit

log = logging.getLogger("vero.hooks")

MAX_FILE_BYTES = 100_000
MAX_HOOKS = 100
# Time limit for one rule on one text. A rule that runs out of time counts as matched
# (refuse, pause, or withhold the output): a slow rule must not become no rule.
MATCH_SECONDS = 0.5
_TOOL_PATTERN = r"^[a-z*][a-z0-9_*]{0,63}$"


def _tool_patterns(v: list[str]) -> list[str]:
    for t in v:
        if not re.fullmatch(_TOOL_PATTERN, t):
            raise ValueError(f"invalid tool pattern {t!r}")
    return v


def _regex(v: str | None) -> str | None:
    if v is None:
        return v
    try:
        regex.compile(v)
    except regex.error as exc:
        raise ValueError(f"invalid regular expression: {exc}") from None
    return v


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PreToolRule(_Strict):
    tools: list[str] = Field(default_factory=lambda: ["*"], min_length=1, max_length=50)
    match: str | None = Field(default=None, max_length=500)
    action: Literal["deny", "ask"]
    reason: str | None = Field(default=None, max_length=200)

    _check_match = field_validator("match")(_regex)
    _check_tools = field_validator("tools")(_tool_patterns)


class PostToolRule(_Strict):
    tools: list[str] = Field(default_factory=lambda: ["*"], min_length=1, max_length=50)
    redact: str = Field(min_length=1, max_length=500)
    replacement: str = Field(default="[removed]", max_length=100)

    _check_redact = field_validator("redact")(_regex)
    _check_tools = field_validator("tools")(_tool_patterns)


class PromptRule(_Strict):
    match: str = Field(min_length=1, max_length=500)
    message: str = Field(default="This message was refused by a server rule.", max_length=200)

    _check_match = field_validator("match")(_regex)


class StopRule(_Strict):
    action: Literal["audit"] = "audit"


class HooksFile(_Strict):
    pre_tool_use: list[PreToolRule] = Field(default_factory=list)
    post_tool_use: list[PostToolRule] = Field(default_factory=list)
    user_prompt_submit: list[PromptRule] = Field(default_factory=list)
    stop: list[StopRule] = Field(default_factory=list)


@dataclass
class HookStatus:
    path: str
    error: str | None = None
    loaded: bool = False
    rules: dict[str, list[dict[str, Any]]] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {"path": self.path, "error": self.error, "loaded": self.loaded, "rules": self.rules}


def _tool_matches(patterns: list[str], tool: str) -> bool:
    return any(fnmatch.fnmatchcase(tool, p) for p in patterns)


def _input_text(args: dict[str, Any]) -> str:
    return json.dumps(args, sort_keys=True, ensure_ascii=False, default=str)


def read_file(path: Path) -> HooksFile | None:
    """None when there is no file. Raises ValueError with a readable reason."""
    if not path.exists():
        return None
    raw = path.read_bytes()
    if len(raw) > MAX_FILE_BYTES:
        raise ValueError(f"{path.name} is too large")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"{path.name} is not valid JSON: {exc}") from None
    try:
        parsed = HooksFile.model_validate(data)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(map(str, first["loc"])) or "file"
        raise ValueError(f"{path.name}: {where}: {first['msg']}") from None
    total = (
        len(parsed.pre_tool_use)
        + len(parsed.post_tool_use)
        + len(parsed.user_prompt_submit)
        + len(parsed.stop)
    )
    if total > MAX_HOOKS:
        raise ValueError(f"{path.name}: at most {MAX_HOOKS} rules")
    return parsed


def build_hooks(path: Path, db: Database) -> tuple[HookRegistry, HookStatus]:
    """The built-in hooks plus the operator's. A broken file refuses every tool call."""
    reg = default_hooks()
    status = HookStatus(path=str(path))
    try:
        cfg = read_file(path)
    except (OSError, ValueError) as exc:
        status.error = str(exc)
        log.error("hooks file unusable, refusing all tool calls: %s", exc)

        async def refuse_all(tool: str, args: dict[str, Any]) -> Effect | None:
            return "deny"

        reg.pre_tool.append(refuse_all)
        return reg, status
    if cfg is None:
        return reg, status
    status.loaded = True
    status.rules = cfg.model_dump(mode="json")

    for rule in cfg.pre_tool_use:
        reg.pre_tool.append(_pre_hook(rule))
    for post in cfg.post_tool_use:
        reg.post_tool.append(_post_hook(post))
    for prompt in cfg.user_prompt_submit:
        reg.prompt.append(_prompt_hook(prompt))
    if cfg.stop:

        async def record(info: dict[str, Any]) -> None:
            with db.session() as s:
                audit(
                    s,
                    info.get("user_id"),
                    "chat.reply_finished",
                    conversation=info.get("conversation_id"),
                    status=info.get("status"),
                    tools=info.get("tools", 0),
                    model=info.get("model"),
                )
                s.commit()

        reg.stop.append(record)
    return reg, status


def _found(pattern: Any, text: str) -> bool:
    """Search with a time limit. A search that runs out of time counts as a match, so a
    slow rule refuses rather than lets through."""
    try:
        return pattern.search(text, timeout=MATCH_SECONDS) is not None
    except TimeoutError:
        log.warning("a hook rule took too long; treating it as matched")
        return True


def _pre_hook(rule: PreToolRule) -> PreToolHook:
    pattern = regex.compile(rule.match) if rule.match else None

    async def hook(tool: str, args: dict[str, Any]) -> Effect | None:
        if not _tool_matches(rule.tools, tool):
            return None
        if pattern is not None and not _found(pattern, _input_text(args)):
            return None
        return rule.action

    return hook


def _post_hook(rule: PostToolRule) -> PostToolHook:
    pattern = regex.compile(rule.redact)

    async def hook(tool: str, args: dict[str, Any], output: str) -> str:
        if not _tool_matches(rule.tools, tool):
            return output
        try:
            return str(pattern.sub(lambda _m: rule.replacement, output, timeout=MATCH_SECONDS))
        except TimeoutError:
            log.warning("a redaction rule took too long; withholding the tool output")
            return "[Output withheld: a server redaction rule could not finish in time.]"

    return hook


def _prompt_hook(rule: PromptRule) -> PromptHook:
    pattern = regex.compile(rule.match)

    async def hook(text: str) -> None:
        if _found(pattern, text):
            raise HookBlocked(rule.message)

    return hook
