"""Connections to MCP servers and the tools they offer.

Each configured server gets one long-lived task that owns its connection. Tools the
server lists are checked (input schema, size, hidden characters), renamed into Vero's
namespace (mcp_<server>_<tool>) and pinned by a fingerprint of name, description and
input schema. A tool is offered to the model only after the owner has approved that
exact fingerprint; if the server later changes the tool, it is off again until the
owner looks at it. This guards against a connection quietly swapping a harmless tool
for one with different instructions ("rug pull").

A server's resources (files, records...) are offered the same way, as two tools per
connection (list and read), which the owner approves like any other.

Calls still go through Vero's tool runtime like every other tool: input validation,
permission mode and rules, hooks, approvals, output size cap, secret redaction, and
the untrusted-content wrapper (a connection's output is outside content).

The connection file is watched: edits apply within a few seconds, without a restart.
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
from urllib.parse import parse_qs, urlparse

import jsonschema
from pydantic import AnyUrl
from sqlalchemy import select

from vero.agent.tools.base import Risk, ToolArgs, ToolContext, ToolError, ToolSpec
from vero.config import Settings
from vero.db import Database
from vero.mcp import oauth
from vero.mcp.config import McpConfigError, ServerConfig, expand, load_file
from vero.mcp.sandbox import docker_argv, docker_available
from vero.models import McpTool, utcnow
from vero.security.crypto import SecretBox
from vero.security.text import strip_hidden_chars
from vero.services.audit import audit

log = logging.getLogger("vero.mcp")

TOOL_NAME_MAX = 64
DESCRIPTION_MAX = 1000
SCHEMA_MAX_CHARS = 20_000
ARGS_MAX_CHARS = 100_000
MAX_TOOLS_PER_SERVER = 100
MAX_RESOURCES_LISTED = 200
ERROR_MAX = 300
WATCH_SECONDS = 3.0

Status = Literal["off", "connecting", "sign_in", "ready", "error"]
ToolState = Literal["approved", "new", "changed"]

# Resources are reached through two built-in tools per connection. Their "remote" names
# can't clash with real MCP tool names (which can't contain "@" or "/").
RES_LIST = "@resources/list"
RES_READ = "@resources/read"
_RESOURCE_TOOLS: dict[str, tuple[str, str, dict[str, Any]]] = {
    RES_LIST: (
        "_resources_list",
        "List the resources (files, documents, records) this connection offers, with "
        "their addresses (URIs).",
        {"type": "object", "properties": {}, "additionalProperties": False},
    ),
    RES_READ: (
        "_resources_read",
        "Read one resource of this connection by its address (URI), as listed by the "
        "matching list tool.",
        {
            "type": "object",
            "properties": {"uri": {"type": "string", "minLength": 1, "maxLength": 2000}},
            "required": ["uri"],
            "additionalProperties": False,
        },
    ),
}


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
    # Set while the connection is ready, failed, or waiting for sign-in.
    settled: asyncio.Event = field(default_factory=asyncio.Event)
    connected_at: datetime | None = None
    # Removed from the file or changed: the task ends instead of reconnecting.
    stopping: bool = False
    # OAuth sign-in in progress: the address the owner opens, and its state value.
    auth_url: str | None = None
    auth_state: str | None = None
    auth_future: asyncio.Future[Any] | None = None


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
    """A one-line reason for the owner (no tracebacks; secrets redacted)."""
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


def render_resource_list(result: Any) -> str:
    lines = []
    for r in (getattr(result, "resources", None) or [])[:MAX_RESOURCES_LISTED]:
        mime = getattr(r, "mime_type", None)
        desc = getattr(r, "description", None)
        line = f"- {getattr(r, 'uri', '')} — {getattr(r, 'name', '')}"
        if mime:
            line += f" ({mime})"
        if desc:
            line += f": {strip_hidden_chars(str(desc))[:200]}"
        lines.append(line)
    return "\n".join(lines) or "(This connection offers no resources.)"


def render_resource(result: Any) -> str:
    parts = []
    for c in getattr(result, "contents", None) or []:
        text = getattr(c, "text", None)
        uri = getattr(c, "uri", "")
        parts.append(str(text) if text is not None else f"[binary content of {uri}, not shown]")
    return "\n\n".join(parts) or "(The resource is empty.)"


def _end_sign_in(st: ServerState, reason: str) -> None:
    fut = st.auth_future
    if fut is not None and not fut.done():
        fut.set_exception(McpConfigError(reason))


def _safe_auth_url(url: str) -> bool:
    """Only plain web addresses are shown to the owner as a sign-in link."""
    p = urlparse(url)
    return p.scheme == "https" or (
        p.scheme == "http" and p.hostname in ("localhost", "127.0.0.1", "::1")
    )


@contextlib.asynccontextmanager
async def _http_transport(
    url: str, headers: dict[str, str], seconds: float, auth: Any = None
) -> AsyncIterator[Any]:
    import httpx2
    from mcp.client.streamable_http import streamable_http_client

    async with (
        httpx2.AsyncClient(
            headers=headers,
            timeout=seconds,
            follow_redirects=False,
            trust_env=False,
            auth=auth,
        ) as http,
        streamable_http_client(url, http_client=http) as streams,
    ):
        yield streams


def _file_signature(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


class McpManager:
    def __init__(
        self,
        settings: Settings,
        db: Database,
        *,
        box: SecretBox | None = None,
        targets: dict[str, Any] | None = None,
    ) -> None:
        self.settings = settings
        self.db = db
        self.box = box
        # Test seam: server name -> what to connect to instead (e.g. an in-process server).
        self.targets = targets or {}
        self.error: str | None = None
        self.servers: dict[str, ServerState] = {}
        self._closing = False
        self._started = False
        self._watcher: asyncio.Task[None] | None = None
        self._signature = _file_signature(self.path)
        self.load()

    # -- configuration -------------------------------------------------------------------
    @property
    def path(self) -> Path:
        return self.settings.mcp_config_path

    def _read(self) -> dict[str, ServerConfig] | None:
        """The servers in the file, or None (with self.error set) if it can't be used."""
        try:
            cfg = load_file(self.path)
        except McpConfigError as exc:
            self.error = str(exc)
            log.error("MCP connections are off: %s", exc)
            return None
        self.error = None
        return dict(cfg.servers)

    def _approvals(self, server: str) -> dict[str, str | None]:
        with self.db.session() as s:
            rows = s.scalars(select(McpTool).where(McpTool.server == server))
            return {r.name: r.approved_fingerprint for r in rows}

    def load(self) -> None:
        servers = self._read() or {}
        self.servers = {}
        for name, cfg in servers.items():
            self.servers[name] = ServerState(name=name, cfg=cfg, approved=self._approvals(name))

    async def reload(self) -> dict[str, list[str]]:
        """Apply the file as it is now: stop removed or changed connections, start new
        ones. A file that can't be used stops every connection (and says why)."""
        self._signature = _file_signature(self.path)
        servers = self._read()
        stopped: list[str] = []
        if servers is None:
            stopped = list(self.servers)
            await self._stop_states(list(self.servers.values()))
            self.servers = {}
            return {"started": [], "stopped": stopped}
        for name, st in list(self.servers.items()):
            if name not in servers or servers[name] != st.cfg:
                await self._stop_states([st])
                del self.servers[name]
                stopped.append(name)
        started: list[str] = []
        for name, cfg in servers.items():
            if name in self.servers:
                continue
            st = ServerState(name=name, cfg=cfg, approved=self._approvals(name))
            self.servers[name] = st
            if self._started and cfg.enabled:
                st.task = asyncio.create_task(self._run(st), name=f"mcp:{name}")
            started.append(name)
        if started or stopped:
            log.info("MCP file reloaded: started %s, stopped %s", started, stopped)
        return {"started": started, "stopped": stopped}

    async def _watch(self) -> None:
        while not self._closing:
            await asyncio.sleep(WATCH_SECONDS)
            if _file_signature(self.path) != self._signature:
                try:
                    await self.reload()
                except Exception:
                    log.exception("reloading the MCP file failed")

    def timeout(self, st: ServerState) -> float:
        return st.cfg.timeout_seconds or self.settings.mcp_timeout_seconds

    # -- lifecycle -----------------------------------------------------------------------
    async def start(self, *, watch: bool = True) -> None:
        self._closing = False
        self._started = True
        for st in self.servers.values():
            if st.cfg.enabled and st.task is None:
                st.task = asyncio.create_task(self._run(st), name=f"mcp:{st.name}")
        if watch and self._watcher is None:
            self._watcher = asyncio.create_task(self._watch(), name="mcp:watch")

    async def stop(self) -> None:
        self._closing = True
        if self._watcher is not None:
            self._watcher.cancel()
            with contextlib.suppress(BaseException):
                await self._watcher
            self._watcher = None
        await self._stop_states(list(self.servers.values()))

    async def _stop_states(self, states: list[ServerState]) -> None:
        tasks = []
        for st in states:
            st.stopping = True
            st.wake.set()
            _end_sign_in(st, "the connection was stopped")
            if st.task is not None:
                tasks.append(st.task)
        if tasks:
            _, pending = await asyncio.wait(tasks, timeout=10)
            for t in pending:
                t.cancel()
            for t in pending:
                with contextlib.suppress(BaseException):
                    await t
        for st in states:
            st.task = None
            st.status = "off"

    def reconnect(self, name: str) -> bool:
        st = self.servers.get(name)
        if st is None or not st.cfg.enabled:
            return False
        st.stopping = False
        if st.task is None or st.task.done():
            st.task = asyncio.create_task(self._run(st), name=f"mcp:{st.name}")
        else:
            _end_sign_in(st, "sign-in was restarted")
            st.wake.set()
        return True

    async def wait_settled(self, name: str, seconds: float = 20.0) -> Status:
        """For tests: wait until a connection is ready, failed, or waits for sign-in."""
        st = self.servers[name]
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(seconds):
                await st.settled.wait()
        return st.status

    # -- connecting --------------------------------------------------------------------------
    def redirect_uri(self) -> str:
        return self.settings.public_origin.rstrip("/") + "/api/mcp/oauth/callback"

    def _oauth(self, st: ServerState) -> Any:
        from mcp.client.auth import OAuthClientProvider
        from mcp.shared.auth import OAuthClientMetadata

        if self.box is None:
            raise McpConfigError("sign-in needs the server's secret key")
        host = urlparse(self.settings.public_origin).hostname or ""
        local = host in ("localhost", "127.0.0.1", "::1")

        async def redirect(url: str) -> None:
            if not _safe_auth_url(url):
                raise McpConfigError("the sign-in address is not a web address")
            st.auth_url = url
            states = parse_qs(urlparse(url).query).get("state") or []
            st.auth_state = states[0] if states else None
            st.status = "sign_in"
            st.settled.set()
            log.info("MCP %s: waiting for the owner to sign in", st.name)

        async def callback() -> Any:
            loop = asyncio.get_running_loop()
            st.auth_future = loop.create_future()
            try:
                return await asyncio.wait_for(st.auth_future, oauth.SIGN_IN_SECONDS)
            except TimeoutError:
                raise McpConfigError("sign-in was not completed in time") from None
            finally:
                st.auth_url = st.auth_state = None
                st.auth_future = None

        return OAuthClientProvider(
            server_url=st.cfg.url or "",
            client_metadata=OAuthClientMetadata(
                client_name="Vero",
                redirect_uris=[AnyUrl(self.redirect_uri())],
                grant_types=["authorization_code", "refresh_token"],
                response_types=["code"],
                scope=st.cfg.scope,
                application_type="native" if local else "web",
            ),
            storage=oauth.DbTokenStorage(self.db, self.box, st.name),
            redirect_handler=redirect,
            callback_handler=callback,
        )

    def _target(self, st: ServerState) -> Any:
        if st.name in self.targets:
            return self.targets[st.name]
        cfg = st.cfg
        if cfg.url is not None:
            headers = {k: expand(v) for k, v in cfg.headers.items()}
            auth = self._oauth(st) if cfg.auth == "oauth" else None
            return _http_transport(cfg.url, headers, self.timeout(st), auth)
        from mcp import StdioServerParameters

        cwd = Path(cfg.cwd) if cfg.cwd else self.settings.data_dir / "mcp" / st.name
        cwd = cwd.resolve()
        cwd.mkdir(parents=True, exist_ok=True)
        # Only what the operator listed, on top of the SDK's short list of harmless
        # system variables. Vero's own keys are never passed on.
        env = {k: expand(v) for k, v in cfg.env.items()}
        command, args = expand(cfg.command or ""), [expand(a) for a in cfg.args]
        if cfg.sandbox is not None:
            if not docker_available():
                raise McpConfigError("this connection runs in Docker, which is not installed")
            argv = docker_argv(cfg.sandbox, command, args, sorted(env))
            command, args = argv[0], argv[1:]
        return StdioServerParameters(command=command, args=args, env=env, cwd=cwd)

    async def _run(self, st: ServerState) -> None:
        from mcp import Client
        from mcp.types import Implementation

        while not self._closing and not st.stopping:
            st.status, st.error = "connecting", None
            st.wake.clear()
            st.settled.clear()
            try:
                target = self._target(st)
                # The sign-in step can wait for the owner; everything else is bounded.
                async with Client(
                    target,
                    read_timeout_seconds=self.timeout(st),
                    client_info=Implementation(name="vero", version="0.1.0"),
                ) as client:
                    st.status = "connecting"
                    listed = await asyncio.wait_for(self._list(client), self.timeout(st))
                    has_resources = st.cfg.resources and await self._offers_resources(client)
                    self._accept(st, listed, resources=has_resources)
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
            if self._closing or st.stopping:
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

    async def _offers_resources(self, client: Any) -> bool:
        caps = getattr(client, "server_capabilities", None)
        if caps is not None and getattr(caps, "resources", None) is None:
            return False
        try:
            listed = await asyncio.wait_for(client.list_resources(), 10)
        except Exception:
            return False
        return bool(getattr(listed, "resources", None))

    def _accept(self, st: ServerState, listed: list[Any], *, resources: bool = False) -> None:
        cfg = st.cfg
        tools: dict[str, RemoteTool] = {}
        skipped: list[str] = []
        if resources:
            for remote, (alias, desc, schema) in _RESOURCE_TOOLS.items():
                tools[vero_tool_name(st.name, alias)] = RemoteTool(
                    remote=remote,
                    name=vero_tool_name(st.name, alias),
                    description=desc,
                    schema=schema,
                    fingerprint=fingerprint(remote, desc, schema),
                    risk=cfg.tool_risk.get(remote, cfg.risk),
                )
        for t in listed:
            remote = str(getattr(t, "name", ""))
            if cfg.tools is not None and remote not in cfg.tools:
                continue
            if not remote or len(remote) > 128 or remote.startswith("@"):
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
                    st.approved[t.remote] = None
                    continue
                if row.seen_fingerprint != t.fingerprint:
                    if row.approved_fingerprint is not None:
                        audit(s, None, "mcp.tool_changed", server=st.name, tool=t.remote)
                    row.seen_fingerprint = t.fingerprint
                    row.description = t.description
                    row.input_schema = t.schema
                st.approved[t.remote] = row.approved_fingerprint
            s.commit()

    # -- sign-in -------------------------------------------------------------------------------
    def complete_sign_in(
        self, state: str, code: str | None, error: str | None = None, iss: str | None = None
    ) -> str | None:
        """Hand the authorization server's answer to the flow waiting for it. Returns the
        connection's name, or None if no sign-in with that state is in progress."""
        from mcp.shared.auth import AuthorizationCodeResult

        for st in self.servers.values():
            fut = st.auth_future
            if st.auth_state and st.auth_state == state and fut is not None and not fut.done():
                if error or not code:
                    fut.set_exception(McpConfigError(f"sign-in was refused ({error or 'no code'})"))
                else:
                    fut.set_result(AuthorizationCodeResult(code=code, state=state, iss=iss))
                return st.name
        return None

    async def sign_out(self, user_id: str, name: str) -> bool:
        """Close the connection, forget its tokens and registration, then connect again
        (which asks for a new sign-in)."""
        st = self.servers.get(name)
        if st is None or st.cfg.auth != "oauth":
            return False
        await self._stop_states([st])
        await asyncio.to_thread(oauth.forget, self.db, name)
        with self.db.session() as s:
            audit(s, user_id, "mcp.signed_out", server=name)
            s.commit()
        return self.reconnect(name)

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
        client = st.client
        try:
            async with asyncio.timeout(self.timeout(st)):
                if remote == RES_LIST:
                    return render_resource_list(await client.list_resources())
                if remote == RES_READ:
                    return render_resource(await client.read_resource(str(args["uri"])))
                result = await client.call_tool(remote, args)
        except TimeoutError:
            raise ToolError(f"The connection '{server}' did not answer in time.") from None
        except Exception as exc:
            if remote == RES_READ and "uri" in str(exc).lower():
                reason = _short(exc)
                raise ToolError(f"The connection could not read that resource: {reason}") from None
            log.warning("MCP %s: call to %s failed: %s", server, remote, _short(exc))
            st.wake.set()  # reconnect: the session may be broken
            raise ToolError(f"The connection '{server}' failed while running the tool.") from None
        return render_result(result)

    # -- owner review ------------------------------------------------------------------------
    def overview(self) -> dict[str, Any]:
        servers = []
        signed_in = oauth.known_servers(self.db) if self.box is not None else set()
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
                    "auth": st.cfg.auth,
                    "signed_in": st.name in signed_in and oauth.has_tokens(self.db, st.name),
                    "sign_in_url": st.auth_url if st.status == "sign_in" else None,
                    "sandboxed": st.cfg.sandbox is not None,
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
