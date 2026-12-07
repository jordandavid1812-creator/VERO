"""Provider interface: every model backend streams the same small event types."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Literal, Protocol


@dataclass(frozen=True)
class ModelInfo:
    id: str  # "<provider>:<model>", e.g. "claude:claude-opus-5-5"
    provider: str
    model: str
    label: str


@dataclass(frozen=True)
class ChatTurn:
    role: Literal["user", "assistant"]
    content: str


@dataclass(frozen=True)
class StorageScope:
    """Whose data a provider call belongs to. Providers that keep local state (the
    Claude Agent SDK writes transcripts to disk) file it per user and conversation,
    so deleting a chat or an account can remove it."""

    user_id: str
    conversation_id: str


@dataclass
class ChatRequest:
    model: str  # provider-local model name
    system_prompt: str | None
    history: list[ChatTurn]  # prior turns, oldest first, excluding user_message
    user_message: str
    resume_session_id: str | None = None  # Claude Agent SDK session to continue
    max_turns: int = 8
    max_budget_usd: float = 0.5
    scope: StorageScope | None = None


@dataclass(frozen=True)
class TextDelta:
    text: str


@dataclass(frozen=True)
class TurnDone:
    text: str
    cost_usd: float | None = None
    session_id: str | None = None  # provider session to resume next time
    usage: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class TurnError:
    message: str  # safe to show the user (already redacted)


ProviderEvent = TextDelta | TurnDone | TurnError


@dataclass(frozen=True)
class Completion:
    text: str
    cost_usd: float | None = None


class ChatProvider(Protocol):
    name: str

    def models(self) -> list[ModelInfo]: ...

    def stream(self, request: ChatRequest) -> AsyncIterator[ProviderEvent]: ...

    async def complete(
        self, model: str, system_prompt: str, prompt: str, scope: StorageScope | None = None
    ) -> Completion:
        """One-shot, tool-less completion (used for titles)."""
        ...


def render_history_block(history: list[ChatTurn]) -> str:
    """Prior turns as labelled context, used when a provider session cannot be resumed."""
    lines = [
        "<earlier_conversation>",
        "The following is the earlier part of this conversation, for context.",
    ]
    for turn in history:
        lines.append(f"[{turn.role}]\n{turn.content}")
    lines.append("</earlier_conversation>")
    return "\n\n".join(lines)
