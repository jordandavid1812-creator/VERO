"""Skills: saved instruction sets ("how I like my weekly report written").

A user writes their own in the app. The server operator can share more with everyone
as <skills dir>/<name>/SKILL.md:

    ---
    name: weekly-report
    description: Turn rough notes into my weekly status report
    ---
    Use three headings: Done, Next, Blocked. ...

A chat sees only the list of names and descriptions. The full instructions are read
when the model calls skill_use, or put straight into the turn when the message starts
with /name. Only a signed-in user (their own) or the operator (files on the server) can
write a skill; a model or a web page cannot create or change one.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from vero.config import Settings
from vero.models import Skill, User
from vero.security.text import has_hidden_chars
from vero.services.audit import audit

log = logging.getLogger("vero.skills")

NAME_PATTERN = r"^[a-z0-9][a-z0-9-]{0,39}$"
DESCRIPTION_MAX = 300
INSTRUCTIONS_MAX = 20_000
MAX_PER_USER = 50
MAX_SERVER_SKILLS = 50
SKILL_FILE_MAX_BYTES = 64_000
LIST_CHARS = 4_000
SLASH = re.compile(r"^/([a-z0-9][a-z0-9-]{0,39})(?=\s|$)")

Source = Literal["mine", "server"]


class SkillError(Exception):
    """A skill can't be saved as given (message shown to the user)."""


@dataclass(frozen=True)
class SkillView:
    name: str
    description: str
    instructions: str
    enabled: bool
    source: Source
    id: str | None = None
    updated_at: datetime | None = None


def check(name: str, description: str, instructions: str) -> tuple[str, str, str]:
    name = name.strip()
    description = " ".join(description.split())
    instructions = instructions.replace("\r\n", "\n").strip()
    if not re.fullmatch(NAME_PATTERN, name):
        raise SkillError(
            "Use a short name of lower-case letters, digits and dashes (up to 40), "
            "for example weekly-report."
        )
    if not description:
        raise SkillError("Add a short description, so Vero knows when the skill fits.")
    if len(description) > DESCRIPTION_MAX:
        raise SkillError(f"Keep the description under {DESCRIPTION_MAX} characters.")
    if not instructions:
        raise SkillError("Add the instructions.")
    if len(instructions) > INSTRUCTIONS_MAX:
        raise SkillError(f"Keep the instructions under {INSTRUCTIONS_MAX:,} characters.")
    if has_hidden_chars(description) or has_hidden_chars(instructions):
        raise SkillError("A skill can't contain invisible or control characters.")
    return name, description, instructions


# -- operator skills (files) -----------------------------------------------------------
_cache: dict[Path, tuple[tuple[tuple[str, int, int], ...], list[SkillView]]] = {}


def parse_skill_file(text: str, folder: str) -> SkillView:
    """Read a SKILL.md: optional front matter (name, description) and the instructions."""
    text = text.replace("\r\n", "\n").lstrip("﻿")
    meta: dict[str, str] = {}
    body = text
    if text.startswith("---\n"):
        end = text.find("\n---", 4)
        if end == -1:
            raise SkillError("front matter is not closed with ---")
        for line in text[4:end].splitlines():
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            key, sep, value = line.partition(":")
            if not sep:
                raise SkillError(f"front matter line without a colon: {line[:40]!r}")
            meta[key.strip().lower()] = value.strip().strip('"').strip("'")
        body = text[end + 4 :].lstrip("-").lstrip("\n")
    name, desc, instructions = check(meta.get("name") or folder, meta.get("description", ""), body)
    return SkillView(
        name=name, description=desc, instructions=instructions, enabled=True, source="server"
    )


def server_skills(root: Path) -> list[SkillView]:
    """Skills shared by the operator. Re-read when a file changes; broken ones skipped."""
    if not root.is_dir():
        return []
    files = sorted(root.glob("*/SKILL.md"))[:MAX_SERVER_SKILLS]
    try:
        sig = tuple((str(f), f.stat().st_mtime_ns, f.stat().st_size) for f in files)
    except OSError:
        return []
    cached = _cache.get(root)
    if cached is not None and cached[0] == sig:
        return cached[1]
    out: list[SkillView] = []
    seen: set[str] = set()
    for f in files:
        try:
            if f.stat().st_size > SKILL_FILE_MAX_BYTES:
                raise SkillError("file is too large")
            skill = parse_skill_file(f.read_text(encoding="utf-8"), f.parent.name)
        except (OSError, UnicodeDecodeError, SkillError) as exc:
            log.warning("skipping skill %s: %s", f.parent.name, exc)
            continue
        if skill.name in seen:
            continue
        seen.add(skill.name)
        out.append(skill)
    _cache[root] = (sig, out)
    return out


# -- a user's skills ---------------------------------------------------------------------
def view(s: Skill) -> SkillView:
    return SkillView(
        id=s.id,
        name=s.name,
        description=s.description,
        instructions=s.instructions,
        enabled=s.enabled,
        source="mine",
        updated_at=s.updated_at,
    )


def list_skills(db: Session, user_id: str, settings: Settings) -> list[SkillView]:
    """The user's own skills, then the operator's (an own skill hides one of the same
    name)."""
    own = [
        view(s)
        for s in db.scalars(select(Skill).where(Skill.user_id == user_id).order_by(Skill.name))
    ]
    names = {s.name for s in own}
    user = db.get(User, user_id)
    off = set(user.disabled_skills or []) if user is not None else set()
    shared = [
        replace(s, enabled=s.name not in off)
        for s in server_skills(settings.skills_path)
        if s.name not in names
    ]
    return own + shared


def set_shared_enabled(db: Session, user: User, name: str, enabled: bool) -> None:
    """Switch an operator skill off (or back on) for this user only."""
    off = [n for n in (user.disabled_skills or []) if n != name]
    if not enabled:
        off.append(name)
    user.disabled_skills = sorted(set(off))[: MAX_SERVER_SKILLS * 4]
    audit(db, user.id, "skill.shared_toggled", name=name, enabled=enabled)


def usable_skills(db: Session, user_id: str, settings: Settings) -> list[SkillView]:
    if not settings.enable_skills:
        return []
    return [s for s in list_skills(db, user_id, settings) if s.enabled]


def find_skill(db: Session, user_id: str, settings: Settings, name: str) -> SkillView | None:
    return next((s for s in usable_skills(db, user_id, settings) if s.name == name), None)


def get_own(db: Session, user_id: str, skill_id: str) -> Skill | None:
    return db.scalar(select(Skill).where(Skill.id == skill_id, Skill.user_id == user_id))


def create(db: Session, user_id: str, name: str, description: str, instructions: str) -> Skill:
    name, description, instructions = check(name, description, instructions)
    count = db.scalar(select(func.count()).select_from(Skill).where(Skill.user_id == user_id))
    if (count or 0) >= MAX_PER_USER:
        raise SkillError(f"You can keep up to {MAX_PER_USER} skills.")
    if db.scalar(select(Skill.id).where(Skill.user_id == user_id, Skill.name == name)):
        raise SkillError(f"You already have a skill called {name}.")
    skill = Skill(user_id=user_id, name=name, description=description, instructions=instructions)
    db.add(skill)
    db.flush()
    audit(db, user_id, "skill.created", skill=skill.id, name=name)
    return skill


def update(
    db: Session,
    skill: Skill,
    *,
    name: str | None = None,
    description: str | None = None,
    instructions: str | None = None,
    enabled: bool | None = None,
) -> Skill:
    new_name, new_desc, new_instr = check(
        skill.name if name is None else name,
        skill.description if description is None else description,
        skill.instructions if instructions is None else instructions,
    )
    if new_name != skill.name and db.scalar(
        select(Skill.id).where(Skill.user_id == skill.user_id, Skill.name == new_name)
    ):
        raise SkillError(f"You already have a skill called {new_name}.")
    skill.name, skill.description, skill.instructions = new_name, new_desc, new_instr
    if enabled is not None:
        skill.enabled = enabled
    audit(db, skill.user_id, "skill.updated", skill=skill.id, name=new_name)
    return skill


def delete(db: Session, skill: Skill) -> None:
    audit(db, skill.user_id, "skill.deleted", skill=skill.id, name=skill.name)
    db.delete(skill)


# -- what the model sees ------------------------------------------------------------------
def skills_block(skills: list[SkillView]) -> str:
    """The list of skills for the system prompt (names and descriptions only)."""
    if not skills:
        return ""
    lines: list[str] = []
    used = 0
    for s in skills:
        line = f"- {s.name}: {s.description}"
        if used + len(line) > LIST_CHARS:
            lines.append("- (more skills exist; ask the user for the name)")
            break
        lines.append(line)
        used += len(line)
    return (
        "\n\n## Skills\n"
        "The user keeps these saved instruction sets. When a request matches one, call "
        "skill_use with its name to read the instructions before you answer, then follow "
        "them unless the user says otherwise in this chat.\n" + "\n".join(lines)
    )


def slash_skill(content: str) -> str | None:
    """The skill name if the message starts with /name."""
    m = SLASH.match(content.strip())
    return m.group(1) if m else None


def invoked_block(skill: SkillView, request: str) -> str:
    """The message the model gets when the user starts one with /name: the skill's
    instructions, then what the user wrote after the name."""
    rest = request or "(Nothing else was written: apply the skill as it describes.)"
    return (
        f"[I'm using my saved skill '{skill.name}'. Apply these instructions to this "
        "message.]\n"
        f"<skill_instructions>\n{_fence(skill.instructions)}\n</skill_instructions>\n\n"
        f"{rest}"
    )


def _fence(text: str) -> str:
    return text.replace("</skill_instructions", "<\\/skill_instructions")
