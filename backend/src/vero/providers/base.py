"""Provider interface: every model backend streams the same small event types."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol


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
    # What the call is for, in the usage records (chat, research, task, title, ...).
    feature: str = "chat"


@dataclass
class ImageInput:
    """An image attached to the user's message (bytes already validated by type)."""

    name: str
    media_type: str
    data: bytes


@dataclass
class DocumentInput:
    """A PDF attached to the user's message, for providers that read documents natively
    (pages as images and text). Others get the extracted text instead."""

    name: str
    media_type: str
    data: bytes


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
    # Tool runtime for this turn (None: no tools). Typed loosely to avoid an import cycle.
    runtime: Any = None
    images: list[ImageInput] = field(default_factory=list)
    documents: list[DocumentInput] = field(default_factory=list)
    # Appended to the system prompt (e.g. the user's saved memories).
    system_extra: str = ""
    # Thinking mode (services/modes.py). None: the provider's default.
    thinking: dict[str, Any] | None = None
    effort: str | None = None
    # How the model was chosen (the Auto router's decision), for the usage records.
    route: str | None = None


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
class Reasoning:
    """A summary of the model's thinking, shown folded under the reply if the person asked
    for it. Never logged or sent to the audit log."""

    text: str


@dataclass(frozen=True)
class TurnError:
    message: str  # safe to show the user (already redacted)


@dataclass(frozen=True)
class ToolStart:
    id: str
    name: str
    input: dict[str, Any]
    parent: str | None = None  # tool_use id of the subagent call this belongs to


@dataclass(frozen=True)
class ToolEnd:
    id: str
    output: str  # preview for the UI (already redacted)
    is_error: bool = False


@dataclass(frozen=True)
class ApprovalNeeded:
    approval_id: str
    tool: str
    input: dict[str, Any]
    tool_use_id: str | None = None


@dataclass(frozen=True)
class ApprovalDone:
    approval_id: str
    decision: str  # allow | deny | timeout


ProviderEvent = (
    TextDelta
    | TurnDone
    | TurnError
    | ToolStart
    | ToolEnd
    | ApprovalNeeded
    | ApprovalDone
    | Reasoning
)


@dataclass(frozen=True)
class Completion:
    text: str
    cost_usd: float | None = None
    usage: dict[str, object] = field(default_factory=dict)


class ChatProvider(Protocol):
    name: str

    def models(self) -> list[ModelInfo]: ...

    def stream(self, request: ChatRequest) -> AsyncIterator[ProviderEvent]: ...

    async def complete(
        self,
        model: str,
        system_prompt: str,
        prompt: str,
        scope: StorageScope | None = None,
        max_budget_usd: float | None = None,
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
