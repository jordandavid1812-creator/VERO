"""Connections to MCP servers and the tools they offer.

Each configured server gets one long-lived task that owns its connection. Tools the
server lists are checked (input schema, size, hidden characters), renamed into Vero's
namespace (mcp_<server>_<tool>) and pinned by a fingerprint of name, description and
input schema. A tool is offered to the model only after the owner has approved that
exact fingerprint; if the server later changes the tool, it is off again until the
owner looks at it. This guards against a connection quietly swapping a harmless tool
for one with different instructions ("rug pull").

Calls still go through Vero's tool runtime like every other tool: input validation,
permission mode and rules, hooks, approvals, output size cap, secret redaction, and
the untrusted-content wrapper (a connection's output is outside content).
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import hashlib
import json
import logging
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import jsonschema
from sqlalchemy import select

from vero.agent.tools.base import Risk, ToolArgs, ToolContext, ToolError, ToolSpec
from vero.config import Settings
from vero.db import Database
from vero.mcp.config import McpConfigError, ServerConfig, expand, load_file
from vero.models import McpTool, utcnow
from vero.security.text import strip_hidden_chars
from vero.services.audit import audit

log = logging.getLogger("vero.mcp")

TOOL_NAME_MAX = 64
DESCRIPTION_MAX = 1000
SCHEMA_MAX_CHARS = 20_000
ARGS_MAX_CHARS = 100_000
MAX_TOOLS_PER_SERVER = 100
ERROR_MAX = 300

Status = Literal["off", "connecting", "ready", "error"]
ToolState = Literal["approved", "new", "changed"]


class McpArgs(ToolArgs):
    """Placeholder: MCP tools are checked against their JSON Schema instead."""


@dataclass
class RemoteTool:
    remote: str  # the name the server uses
    name: str  # the name Vero and the model use
    description: str
    schema: dict[str, Any]
    fingerprint: str
    risk: Risk


@dataclass
class ServerState:
    name: str
    cfg: ServerConfig
    status: Status = "off"
    error: str | None = None
    tools: dict[str, RemoteTool] = field(default_factory=dict)  # by Vero name
    skipped: list[str] = field(default_factory=list)
    approved: dict[str, str | None] = field(default_factory=dict)  # remote -> fingerprint
    client: Any = None
    task: asyncio.Task[None] | None = None
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    # Set while the connection is ready or failed (not while connecting).
    settled: asyncio.Event = field(default_factory=asyncio.Event)
    connected_at: datetime | None = None


def vero_tool_name(server: str, remote: str) -> str:
    """mcp_<server>_<tool>, in the characters permission rules accept, at most 64 long."""
    raw = f"mcp_{server}_{remote}".lower()
    name = re.sub(r"[^a-z0-9_]", "_", raw)
    if len(name) > TOOL_NAME_MAX or name != raw:
        # Changed or shortened: add a short hash so two tools cannot end up equal.
        digest = hashlib.sha256(raw.encode()).hexdigest()[:8]
        name = name[: TOOL_NAME_MAX - 9] + "_" + digest
    return name


def fingerprint(remote: str, description: str, schema: Any) -> str:
    blob = json.dumps([remote, description, schema], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode()).hexdigest()


def prepare_schema(schema: Any) -> dict[str, Any]:
    """The schema Vero checks inputs against: an object, no unknown fields at the top
    level, and itself a valid JSON Schema. Raises ValueError."""
    if not isinstance(schema, dict):
        raise ValueError("input schema is not an object")
    if len(json.dumps(schema, default=str)) > SCHEMA_MAX_CHARS:
        raise ValueError("input schema is too large")
    out = copy.deepcopy(schema)
    if out.get("type", "object") != "object":
        raise ValueError("input must be an object")
    out["type"] = "object"
    out.setdefault("properties", {})
    out["additionalProperties"] = False
    try:
        jsonschema.Draft202012Validator.check_schema(out)
    except jsonschema.SchemaError as exc:
        raise ValueError(f"invalid input schema: {exc.message[:120]}") from None
    return out


def _short(exc: BaseException) -> str:
    """A one-line reason for the owner (no tracebacks; secrets redacted by the logger)."""
    inner: BaseException = exc
    while isinstance(inner, BaseExceptionGroup) and inner.exceptions:
        inner = inner.exceptions[0]
    text = str(inner).strip() or type(inner).__name__
    from vero.security.redact import redact

    return redact(text.splitlines()[0])[:ERROR_MAX]


def render_result(result: Any) -> str:
    """Turn a CallToolResult into text for the model. Raises ToolError if the tool
    reported an error."""
    parts: list[str] = []
    for block in getattr(result, "content", None) or []:
        kind = getattr(block, "type", "")
        if kind == "text":
            parts.append(str(getattr(block, "text", "")))
        elif kind == "image":
            parts.append("[The tool returned an image, which is not shown.]")
        elif kind == "audio":
            parts.append("[The tool returned audio, which is not shown.]")
        elif kind == "resource":
            res = getattr(block, "resource", None)
            text = getattr(res, "text", None)
            uri = getattr(res, "uri", "")
            parts.append(str(text) if text is not None else f"[binary resource {uri}]")
        elif kind == "resource_link":
            parts.append(f"[link to a resource: {getattr(block, 'uri', '')}]")
        else:
            parts.append("[unsupported content from the tool]")
    structured = getattr(result, "structured_content", None)
    if not parts and structured is not None:
        parts.append(json.dumps(structured, ensure_ascii=False, default=str))
    text = "\n".join(p for p in parts if p)
    if getattr(result, "is_error", False):
        raise ToolError(text[:2000] or "The tool reported an error.")
    return text or "(The tool returned no output.)"


@contextlib.asynccontextmanager
async def _http_transport(url: str, headers: dict[str, str], seconds: float) -> AsyncIterator[Any]:
    import httpx2
    from mcp.client.streamable_http import streamable_http_client

    async with (
        httpx2.AsyncClient(
            headers=headers, timeout=seconds, follow_redirects=False, trust_env=False
        ) as http,
        streamable_http_client(url, http_client=http) as streams,
    ):
        yield streams


class McpManager:
    def __init__(
        self,
        settings: Settings,
        db: Database,
        *,
        targets: dict[str, Any] | None = None,
    ) -> None:
        self.settings = settings
        self.db = db
        # Test seam: server name -> what to connect to instead (e.g. an in-process server).
        self.targets = targets or {}
        self.error: str | None = None
        self.servers: dict[str, ServerState] = {}
        self._closing = False
        self.load()

    # -- configuration -------------------------------------------------------------------
    def load(self) -> None:
        self.error = None
        self.servers = {}
        try:
            cfg = load_file(self.settings.mcp_config_path)
        except McpConfigError as exc:
            self.error = str(exc)
            log.error("MCP connections are off: %s", exc)
            return
        for name, server in cfg.servers.items():
            self.servers[name] = ServerState(name=name, cfg=server)
        with self.db.session() as s:
            for row in s.scalars(select(McpTool)):
                st = self.servers.get(row.server)
                if st is not None:
                    st.approved[row.name] = row.approved_fingerprint

    @property
    def path(self) -> Path:
        return self.settings.mcp_config_path

    def timeout(self, st: ServerState) -> float:
        return st.cfg.timeout_seconds or self.settings.mcp_timeout_seconds

    # -- lifecycle -----------------------------------------------------------------------
    async def start(self) -> None:
        self._closing = False
        for st in self.servers.values():
            if st.cfg.enabled and st.task is None:
                st.task = asyncio.create_task(self._run(st), name=f"mcp:{st.name}")

    async def stop(self) -> None:
        self._closing = True
        tasks = [st.task for st in self.servers.values() if st.task is not None]
        for st in self.servers.values():
            st.wake.set()
        if tasks:
            _, pending = await asyncio.wait(tasks, timeout=10)
            for t in pending:
                t.cancel()
            for t in pending:
                with contextlib.suppress(BaseException):
                    await t
        for st in self.servers.values():
            st.task = None

    def reconnect(self, name: str) -> bool:
        st = self.servers.get(name)
        if st is None or not st.cfg.enabled:
            return False
        if st.task is None or st.task.done():
            st.task = asyncio.create_task(self._run(st), name=f"mcp:{st.name}")
        else:
            st.wake.set()
        return True

    async def wait_settled(self, name: str, seconds: float = 20.0) -> Status:
        """For tests: wait until a connection is ready or has failed."""
        st = self.servers[name]
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(seconds):
                await st.settled.wait()
        return st.status

    def _target(self, st: ServerState) -> Any:
        if st.name in self.targets:
            return self.targets[st.name]
        cfg = st.cfg
        if cfg.url is not None:
            headers = {k: expand(v) for k, v in cfg.headers.items()}
            return _http_transport(cfg.url, headers, self.timeout(st))
        from mcp import StdioServerParameters

        cwd = Path(cfg.cwd) if cfg.cwd else self.settings.data_dir / "mcp" / st.name
        cwd = cwd.resolve()
        cwd.mkdir(parents=True, exist_ok=True)
        return StdioServerParameters(
            command=expand(cfg.command or ""),
            args=[expand(a) for a in cfg.args],
            # Only what the operator listed, on top of the SDK's short list of harmless
            # system variables. Vero's own keys are never passed on.
            env={k: expand(v) for k, v in cfg.env.items()},
            cwd=cwd,
        )

    async def _run(self, st: ServerState) -> None:
        from mcp import Client
        from mcp.types import Implementation

        while not self._closing:
            st.status, st.error = "connecting", None
            st.wake.clear()
            st.settled.clear()
            try:
                target = self._target(st)
                async with Client(
                    target,
                    read_timeout_seconds=self.timeout(st),
                    client_info=Implementation(name="vero", version="0.1.0"),
                ) as client:
                    listed = await asyncio.wait_for(self._list(client), self.timeout(st))
                    self._accept(st, listed)
                    await asyncio.to_thread(self._sync_db, st)
                    st.client = client
                    st.status = "ready"
                    st.connected_at = utcnow()
                    st.settled.set()
                    log.info("MCP %s: connected, %d tools", st.name, len(st.tools))
                    await st.wake.wait()
            except asyncio.CancelledError:
                st.status = "off"
                raise
            except Exception as exc:
                st.status, st.error = "error", _short(exc)
                st.settled.set()
                log.warning("MCP %s: %s", st.name, st.error)
            finally:
                st.client = None
            if self._closing:
                break
            if st.status == "error":
                await st.wake.wait()  # until the owner asks to reconnect
        st.status = "off"

    async def _list(self, client: Any) -> list[Any]:
        tools: list[Any] = []
        cursor: str | None = None
        for _ in range(20):
            page = await client.list_tools(cursor=cursor)
            tools.extend(page.tools)
            cursor = getattr(page, "next_cursor", None)
            if not cursor or len(tools) > MAX_TOOLS_PER_SERVER * 2:
                break
        return tools

    def _accept(self, st: ServerState, listed: list[Any]) -> None:
        cfg = st.cfg
        tools: dict[str, RemoteTool] = {}
        skipped: list[str] = []
        for t in listed:
            remote = str(getattr(t, "name", ""))
            if cfg.tools is not None and remote not in cfg.tools:
                continue
            if not remote or len(remote) > 128:
                skipped.append(f"{remote[:40]!r}: invalid name")
                continue
            if len(tools) >= MAX_TOOLS_PER_SERVER:
                skipped.append(f"{remote}: more than {MAX_TOOLS_PER_SERVER} tools")
                continue
            raw_schema = getattr(t, "input_schema", None)
            try:
                schema = prepare_schema(raw_schema)
            except ValueError as exc:
                skipped.append(f"{remote}: {exc}")
                continue
            desc = strip_hidden_chars(str(getattr(t, "description", None) or "")).strip()
            if len(desc) > DESCRIPTION_MAX:
                desc = desc[:DESCRIPTION_MAX].rstrip() + "…"
            name = vero_tool_name(st.name, remote)
            if name in tools:
                skipped.append(f"{remote}: name clashes with another tool")
                continue
            tools[name] = RemoteTool(
                remote=remote,
                name=name,
                description=desc,
                schema=schema,
                fingerprint=fingerprint(remote, desc, raw_schema),
                risk=cfg.tool_risk.get(remote, cfg.risk),
            )
        st.tools, st.skipped = tools, skipped

    def _sync_db(self, st: ServerState) -> None:
        """Record what the server offers now; note tools that changed since approval."""
        with self.db.session() as s:
            rows = {r.name: r for r in s.scalars(select(McpTool).where(McpTool.server == st.name))}
            for t in st.tools.values():
                row = rows.get(t.remote)
                if row is None:
                    s.add(
                        McpTool(
                            server=st.name,
                            name=t.remote,
                            description=t.description,
                            input_schema=t.schema,
                            seen_fingerprint=t.fingerprint,
                        )
                    )
                    audit(s, None, "mcp.tool_new", server=st.name, tool=t.remote)
                    continue
                if row.seen_fingerprint != t.fingerprint:
                    if row.approved_fingerprint is not None:
                        audit(s, None, "mcp.tool_changed", server=st.name, tool=t.remote)
                    row.seen_fingerprint = t.fingerprint
                    row.description = t.description
                    row.input_schema = t.schema
                st.approved[t.remote] = row.approved_fingerprint
            s.commit()

    # -- what users get --------------------------------------------------------------------
    def _allowed(self, st: ServerState, role: str | None) -> bool:
        return st.cfg.users == "all" or role in ("owner", "admin")

    def specs_for(self, role: str | None) -> dict[str, ToolSpec]:
        """Approved, unchanged tools of connected servers this user may use."""
        out: dict[str, ToolSpec] = {}
        for st in self.servers.values():
            if st.status != "ready" or not self._allowed(st, role):
                continue
            for t in st.tools.values():
                if st.approved.get(t.remote) == t.fingerprint:
                    out[t.name] = self._spec(st, t)
        return out

    def _spec(self, st: ServerState, t: RemoteTool) -> ToolSpec:
        server, remote = st.name, t.remote

        async def handler(ctx: ToolContext, args: Any) -> str:
            return await self.call(server, remote, dict(args))

        desc = f"[Tool from the connection '{server}'.] {t.description}".strip()
        return ToolSpec(
            name=t.name,
            description=desc,
            args=McpArgs,
            risk=t.risk,
            handler=handler,
            untrusted_output=True,
            external_content=True,
            json_schema=t.schema,
        )

    async def call(self, server: str, remote: str, args: dict[str, Any]) -> str:
        st = self.servers.get(server)
        tool = None
        if st is not None:
            tool = next((t for t in st.tools.values() if t.remote == remote), None)
        if st is None or tool is None or st.client is None or st.status != "ready":
            raise ToolError(f"The connection '{server}' is not available right now.")
        if st.approved.get(remote) != tool.fingerprint:
            raise ToolError("This tool is not approved by the owner (or it changed since).")
        if len(json.dumps(args, default=str)) > ARGS_MAX_CHARS:
            raise ToolError("The input is too large.")
        try:
            result = await asyncio.wait_for(
                st.client.call_tool(remote, args), timeout=self.timeout(st)
            )
        except TimeoutError:
            raise ToolError(f"The connection '{server}' did not answer in time.") from None
        except Exception as exc:
            log.warning("MCP %s: call to %s failed: %s", server, remote, _short(exc))
            st.wake.set()  # reconnect: the session may be broken
            raise ToolError(f"The connection '{server}' failed while running the tool.") from None
        return render_result(result)

    # -- owner review ------------------------------------------------------------------------
    def overview(self) -> dict[str, Any]:
        servers = []
        for st in self.servers.values():
            tools = []
            for t in st.tools.values():
                approved = st.approved.get(t.remote)
                state: ToolState = (
                    "approved"
                    if approved == t.fingerprint
                    else ("changed" if approved is not None else "new")
                )
                tools.append(
                    {
                        "name": t.remote,
                        "tool": t.name,
                        "description": t.description,
                        "input_schema": t.schema,
                        "risk": t.risk,
                        "state": state,
                    }
                )
            servers.append(
                {
                    "name": st.name,
                    "transport": "program" if st.cfg.command else "remote",
                    "enabled": st.cfg.enabled,
                    "status": st.status,
                    "error": st.error,
                    "users": st.cfg.users,
                    "risk": st.cfg.risk,
                    "tools": tools,
                    "skipped": list(st.skipped),
                }
            )
        return {"config_path": str(self.path), "error": self.error, "servers": servers}

    def set_approval(self, user_id: str, server: str, remote: str, approve: bool) -> bool:
        """Approve the tool as it is offered right now, or withdraw approval."""
        st = self.servers.get(server)
        tool = None
        if st is not None:
            tool = next((t for t in st.tools.values() if t.remote == remote), None)
        if st is None or tool is None:
            return False
        with self.db.session() as s:
            row = s.scalar(select(McpTool).where(McpTool.server == server, McpTool.name == remote))
            if row is None or row.seen_fingerprint != tool.fingerprint:
                return False
            row.approved_fingerprint = tool.fingerprint if approve else None
            row.approved_by = user_id if approve else None
            row.approved_at = utcnow() if approve else None
            audit(
                s,
                user_id,
                "mcp.tool_approved" if approve else "mcp.tool_revoked",
                server=server,
                tool=remote,
                fingerprint=tool.fingerprint[:16],
            )
            s.commit()
        st.approved[remote] = tool.fingerprint if approve else None
        return True
