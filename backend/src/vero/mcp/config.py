"""The operator's MCP connection file (default <data dir>/mcp.json).

Only the person running the server can add a connection: there is no API for it, and
nothing a model or a web page says can change this file. Example:

    {
      "servers": {
        "files": {
          "command": "npx",
          "args": ["-y", "some-mcp-server", "/srv/shared"],
          "env": {"API_TOKEN": "${FILES_TOKEN}"},
          "risk": "write",
          "tools": ["read_file", "list_directory"]
        },
        "tickets": {
          "url": "https://mcp.example.com/mcp",
          "headers": {"Authorization": "Bearer ${TICKETS_TOKEN}"},
          "users": "all"
        }
      }
    }

Secrets are not written into the file: "${NAME}" is replaced by that environment
variable when the file is read. A local program gets only those variables plus a few
harmless system ones (PATH and the like), never Vero's own keys.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from vero.agent.tools.base import Risk

SERVER_NAME = r"^[a-z0-9][a-z0-9_-]{0,31}$"
MAX_SERVERS = 20
MAX_FILE_BYTES = 200_000
_VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


class McpConfigError(Exception):
    """The connection file cannot be used. The message is safe to show the owner."""


class Sandbox(BaseModel):
    """Run a local program inside a throwaway Docker container instead of directly."""

    model_config = ConfigDict(extra="forbid")

    image: str = Field(pattern=r"^[a-z0-9][a-z0-9._/:@-]*$", max_length=300)
    # Off by default: the program can't reach the network (servers that download their
    # code on start, like "npx -y ...", need it, or an image with the code built in).
    network: bool = False
    memory: str = Field(default="512m", pattern=r"^[0-9]+[kmg]$")
    cpus: str = Field(default="1", pattern=r"^[0-9]+(\.[0-9]+)?$")
    # Host folders to share, "<absolute host path>:<container path>", read-only unless
    # ":rw" is added.
    volumes: list[str] = Field(default_factory=list, max_length=10)

    @field_validator("volumes")
    @classmethod
    def _volumes(cls, v: list[str]) -> list[str]:
        for item in v:
            parse_volume(item)
        return v


def parse_volume(item: str) -> tuple[str, str, bool]:
    """ "<host>:<container>[:ro|:rw]" -> (host, container, read_only). Raises ValueError."""
    spec, read_only = item, True
    if spec.endswith(":rw"):
        spec, read_only = spec[:-3], False
    elif spec.endswith(":ro"):
        spec = spec[:-3]
    host, sep, target = spec.rpartition(":")
    absolute_host = host.startswith("/") or re.match(r"^[A-Za-z]:[\\/]", host) is not None
    if not sep or not target.startswith("/") or not absolute_host:
        raise ValueError(f"volume {item!r}: use <absolute host path>:<container path>")
    if any(c in item for c in ",=\n"):
        raise ValueError(f"volume {item!r} contains characters unsafe for --mount")
    return host, target, read_only


class Sampling(BaseModel):
    """Let the connection ask Vero's model to write text for it (MCP "sampling").

    Off unless this block is present. Even then a request is taken only while one of the
    connection's tools is running in a chat: the server can't spend the model budget on
    its own. In "ask" mode the person in that chat approves each request there.
    """

    model_config = ConfigDict(extra="forbid")

    mode: Literal["ask", "auto"] = "ask"
    # A Vero model id ("claude:claude-sonnet-5-5"); default: the server's default model.
    model: str | None = Field(default=None, max_length=200)
    max_tokens: int = Field(default=1000, ge=1, le=8000)
    per_hour: int = Field(default=10, ge=1, le=200)
    max_usd_per_day: float = Field(default=0.5, gt=0, le=100)


class ServerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # A local program (stdio) ...
    command: str | None = Field(default=None, min_length=1, max_length=500)
    args: list[str] = Field(default_factory=list, max_length=100)
    env: dict[str, str] = Field(default_factory=dict)
    cwd: str | None = None
    # ... or a remote server (Streamable HTTP).
    url: str | None = Field(default=None, pattern=r"^https?://", max_length=2000)
    headers: dict[str, str] = Field(default_factory=dict)
    # "oauth": the owner signs in to the remote service from Settings (tokens are kept
    # encrypted in the database and refreshed automatically).
    auth: Literal["none", "oauth"] = "none"
    scope: str | None = Field(default=None, max_length=500)
    # Local programs only: run inside Docker (see Sandbox).
    sandbox: Sandbox | None = None
    # Offer the server's resources (as two tools: list and read), if it has any.
    resources: bool = True
    # Offer the server's prompts as /commands (each approved by the owner first).
    prompts: bool = True
    # Off unless given: see Sampling.
    sampling: Sampling | None = None

    enabled: bool = True
    # Risk class for every tool of this connection unless tool_risk says otherwise. The
    # default treats them like running a program: asked about every time, no "always".
    risk: Risk = "exec"
    tool_risk: dict[str, Risk] = Field(default_factory=dict)
    # Only these tools are offered, if given (others are not even shown for approval).
    tools: list[str] | None = None
    # Who may use the tools: "owners" (the owner and admins) or "all" signed-in users.
    users: Literal["owners", "all"] = "owners"
    timeout_seconds: float | None = Field(default=None, gt=0, le=600)

    @model_validator(mode="after")
    def _one_transport(self) -> ServerConfig:
        if (self.command is None) == (self.url is None):
            raise ValueError("give either command (local program) or url (remote server)")
        if self.url is not None and (self.args or self.env or self.cwd):
            raise ValueError("args, env and cwd are for local programs (command)")
        if self.command is not None and (self.headers or self.auth != "none" or self.scope):
            raise ValueError("headers, auth and scope are for remote servers (url)")
        if self.url is not None and self.sandbox is not None:
            raise ValueError("sandbox is for local programs (command)")
        if self.auth == "oauth" and any(k.lower() == "authorization" for k in self.headers):
            raise ValueError("with auth oauth, don't set an Authorization header")
        return self

    @field_validator("env", "headers")
    @classmethod
    def _names(cls, v: dict[str, str]) -> dict[str, str]:
        for k in v:
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]{0,127}", k):
                raise ValueError(f"invalid name {k!r}")
        return v


class McpFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    servers: dict[str, ServerConfig] = Field(default_factory=dict)

    @field_validator("servers")
    @classmethod
    def _server_names(cls, v: dict[str, ServerConfig]) -> dict[str, ServerConfig]:
        if len(v) > MAX_SERVERS:
            raise ValueError(f"at most {MAX_SERVERS} servers")
        for name in v:
            if not re.fullmatch(SERVER_NAME, name):
                raise ValueError(
                    f"server name {name!r}: use 1-32 lower-case letters, digits, - or _"
                )
        return v


def expand(value: str, environ: dict[str, str] | None = None) -> str:
    """Replace ${NAME} with the environment variable. A missing one is an error, so a
    typo never sends an empty token."""
    env = os.environ if environ is None else environ

    def sub(m: re.Match[str]) -> str:
        name = m.group(1)
        if name not in env:
            raise McpConfigError(f"environment variable {name} is not set")
        return env[name]

    return _VAR.sub(sub, value)


def load_file(path: Path) -> McpFile:
    """Read and check the file. Missing file: no connections. Anything wrong: an
    McpConfigError (no connection from a broken file is started)."""
    if not path.exists():
        return McpFile()
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise McpConfigError(f"cannot read {path.name}: {exc.strerror}") from None
    if len(raw) > MAX_FILE_BYTES:
        raise McpConfigError(f"{path.name} is too large")
    try:
        data: Any = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise McpConfigError(f"{path.name} is not valid JSON: {exc}") from None
    try:
        return McpFile.model_validate(data)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(map(str, first["loc"])) or "file"
        raise McpConfigError(f"{path.name}: {where}: {first['msg']}") from None
