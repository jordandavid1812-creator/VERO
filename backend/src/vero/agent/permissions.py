"""Tool permission evaluation.

Order (first match wins):
  0. read-only ceiling: in read-only mode, write and exec tools are denied outright
  1. deny rules
  2. PreToolUse hooks (a hook "deny" denies; "ask" asks; "allow" allows). Because deny
     rules were checked first, a hook can never allow something a deny rule forbids.
  3. ask rules
  4. allow rules
  5. the mode's default for the tool's risk class

The model has no way to change any of this: rules and mode are stored per user and
changed only through authenticated, CSRF-protected API calls.
"""

from __future__ import annotations

import fnmatch
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlsplit

from vero.agent.tools.base import Risk

Mode = Literal["read_only", "ask", "trusted"]
Effect = Literal["allow", "deny", "ask"]
MODES: tuple[Mode, ...] = ("read_only", "ask", "trusted")

MODE_DEFAULTS: dict[Mode, dict[Risk, Effect]] = {
    "read_only": {"safe": "allow", "web": "ask", "write": "deny", "exec": "deny"},
    "ask": {"safe": "allow", "web": "ask", "write": "ask", "exec": "ask"},
    # Even in trusted mode, running code needs a click unless an allow rule says otherwise.
    "trusted": {"safe": "allow", "web": "allow", "write": "allow", "exec": "ask"},
}


@dataclass(frozen=True)
class Rule:
    effect: Effect
    tool: str  # exact tool name or a glob such as "notes_*" or "*"
    domain: str | None = None  # for URL tools: match this domain and its subdomains

    def matches(self, tool: str, args: dict[str, Any]) -> bool:
        if not fnmatch.fnmatchcase(tool, self.tool):
            return False
        if self.domain is None:
            return True
        host = url_host(args)
        d = self.domain.lower().strip(".")
        return host is not None and (host == d or host.endswith("." + d))


def url_host(args: dict[str, Any]) -> str | None:
    url = args.get("url")
    if not isinstance(url, str):
        return None
    try:
        host = urlsplit(url).hostname
    except ValueError:
        return None
    return host.lower().rstrip(".") if host else None


@dataclass(frozen=True)
class Decision:
    effect: Effect
    source: str  # read_only | deny_rule | hook | ask_rule | allow_rule | mode | taint
    reason: str = ""


def evaluate(
    tool: str,
    risk: Risk,
    args: dict[str, Any],
    *,
    mode: Mode,
    rules: Iterable[Rule],
    hook_effects: Iterable[Effect | None] = (),
) -> Decision:
    rules = list(rules)
    if mode == "read_only" and risk in ("write", "exec"):
        return Decision("deny", "read_only", "Read-only mode does not allow this tool")
    for r in rules:
        if r.effect == "deny" and r.matches(tool, args):
            return Decision("deny", "deny_rule", f"Denied by rule {r.tool}")
    effects = [e for e in hook_effects if e is not None]
    if "deny" in effects:
        return Decision("deny", "hook", "Denied by a hook")
    if "ask" in effects:
        return Decision("ask", "hook", "A hook asked for confirmation")
    if "allow" in effects:
        return Decision("allow", "hook")
    for effect in ("ask", "allow"):
        for r in rules:
            if r.effect == effect and r.matches(tool, args):
                return Decision(r.effect, f"{effect}_rule")
    return Decision(MODE_DEFAULTS[mode][risk], "mode")
