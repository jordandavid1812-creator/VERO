"""What a tool is: a name, a strict input model, a risk class and an async handler.

Inputs are Pydantic models with extra="forbid": a field the tool does not declare (for
example an attempt to pass {"sandbox": false}) fails validation and the call is denied.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

import jsonschema
from pydantic import BaseModel, ConfigDict, ValidationError

if TYPE_CHECKING:
    from vero.config import Settings
    from vero.db import Database
    from vero.net.search import SearchBackend
    from vero.net.ssrf import SafeNetworkBackend

# safe: no side effects outside the user's own data reads (calculator, list notes)
# web:  reaches the internet (search, fetch); could leak data through URLs
# write: changes the user's stored data (notes, todos)
# exec: runs code or touches files (workspace files, shell)
Risk = Literal["safe", "web", "write", "exec"]


class ToolArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ToolError(Exception):
    """A tool failed in a way that is safe to show to the model and the user."""


class ToolInputError(Exception):
    """The input does not match the tool's schema. `fields` names what to check."""

    def __init__(self, fields: list[str]) -> None:
        super().__init__(", ".join(fields) or "input")
        self.fields = fields


@dataclass
class ToolContext:
    user_id: str
    conversation_id: str
    db: Database
    settings: Settings
    # Injectable for tests; None means the real implementation.
    search: SearchBackend | None = None
    fetch_backend: SafeNetworkBackend | None = None
    google_transport: Any = None  # httpx transport for Google calls (tests)
    extra: dict[str, Any] = field(default_factory=dict)


Handler = Callable[[ToolContext, Any], Awaitable[str]]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    args: type[ToolArgs]
    risk: Risk
    handler: Handler
    # Output that can carry third-party or previously stored text is wrapped as
    # untrusted content before the model sees it.
    untrusted_output: bool = True
    # Output comes from outside the user's own data (web pages, uploaded documents).
    # Once such content is in a turn, outbound web calls need approval (see runtime).
    external_content: bool = False
    # Ask the user every time, whatever the mode or rules say (and never "always allow").
    always_ask: bool = False
    # Tools that come from outside (MCP connections) describe their input as JSON Schema
    # instead of a Pydantic model. It is checked with additionalProperties forced off.
    json_schema: dict[str, Any] | None = None

    def validate(self, args: dict[str, Any]) -> Any:
        """Check the input; return what the handler receives. Raises ToolInputError."""
        if self.json_schema is not None:
            validator = jsonschema.Draft202012Validator(self.json_schema)
            errors = sorted(validator.iter_errors(args), key=lambda e: list(e.path))
            if errors:
                raise ToolInputError([".".join(map(str, e.path)) or "input" for e in errors[:5]])
            return dict(args)
        try:
            return self.args.model_validate(args)
        except ValidationError as exc:
            raise ToolInputError(
                [".".join(map(str, e["loc"])) or "input" for e in exc.errors()[:5]]
            ) from None

    def input_schema(self) -> dict[str, Any]:
        if self.json_schema is not None:
            return dict(self.json_schema)
        schema = self.args.model_json_schema()
        schema.pop("title", None)
        schema["additionalProperties"] = False
        return schema
