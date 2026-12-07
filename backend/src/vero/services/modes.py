"""Thinking modes: Quick, Think and Deep.

A chat has a mode (a preset can give new chats one, and each person has a default).
The mode decides, for one turn:

* the model: Quick moves a Claude chat to the fastest Claude model configured, Deep to
  the strongest; Think keeps the model the person picked. Other providers keep theirs
  (they have no thinking setting), so only the self-check differs there;
* extended thinking: off for Quick, adaptive for Think and Deep, with an effort level;
* whether the reasoning summary is asked for (only if the person wants to see it);
* the cost cap: Deep may spend more (VERO_DEEP_MAX_BUDGET_USD);
* whether the reply is reviewed before it is final (Deep; see services/selfcheck.py).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from vero.providers.base import ModelInfo

Mode = Literal["quick", "think", "deep"]
MODES: tuple[Mode, ...] = ("quick", "think", "deep")
DEFAULT_MODE: Mode = "think"


@dataclass(frozen=True)
class TurnMode:
    mode: Mode
    model_id: str
    thinking: dict[str, Any] | None
    effort: str | None
    max_budget_usd: float
    self_check: bool


def _rank(info: ModelInfo) -> int:
    """How strong a Claude model is, from its family name (unknown: in the middle)."""
    name = info.model.lower()
    if "haiku" in name:
        return 0
    if "opus" in name:
        return 2
    return 1


def pick_model(mode: Mode, model_id: str, models: list[ModelInfo]) -> str:
    """The model a turn uses in this mode. Only Claude chats move between models."""
    chosen = next((m for m in models if m.id == model_id), None)
    if chosen is None or chosen.provider != "claude" or mode == "think":
        return model_id
    family = [m for m in models if m.provider == "claude"]
    if mode == "quick":
        return min(family, key=_rank).id
    return max(family, key=_rank).id


def as_mode(value: object) -> Mode:
    return value if value in MODES else DEFAULT_MODE


def turn_mode(
    mode: object,
    model_id: str,
    models: list[ModelInfo],
    *,
    max_budget_usd: float,
    deep_max_budget_usd: float,
    show_reasoning: bool,
    self_check_pref: str = "deep",
) -> TurnMode:
    m = as_mode(mode)
    display = "summarized" if show_reasoning else "omitted"
    if m == "quick":
        thinking: dict[str, Any] | None = {"type": "disabled"}
        effort: str | None = "low"
    elif m == "think":
        thinking, effort = {"type": "adaptive", "display": display}, "medium"
    else:
        thinking, effort = {"type": "adaptive", "display": display}, "high"
    return TurnMode(
        mode=m,
        model_id=pick_model(m, model_id, models),
        thinking=thinking,
        effort=effort,
        max_budget_usd=max(max_budget_usd, deep_max_budget_usd) if m == "deep" else max_budget_usd,
        self_check=self_check_pref != "off" and m == "deep",
    )
