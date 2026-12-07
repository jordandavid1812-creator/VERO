"""Runs one chat turn: persist the user message, stream the provider, persist the reply."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import AsyncIterator
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from vero.agent.approvals import ApprovalBroker
from vero.agent.hooks import HookRegistry, default_hooks
from vero.agent.permissions import MODES, Mode, Rule
from vero.agent.runtime import ToolRuntime, wrap_untrusted
from vero.agent.subagents import subagents_for
from vero.agent.tools.base import ToolContext
from vero.agent.tools.registry import ALL_TOOLS, MEMORY_TOOL_NAMES, tools_for_chat
from vero.config import Settings
from vero.db import Database
from vero.models import (
    Conversation,
    Document,
    Message,
    PermissionRule,
    Preset,
    User,
    utcnow,
)
from vero.providers.base import (
    ApprovalDone,
    ApprovalNeeded,
    ChatRequest,
    ChatTurn,
    ImageInput,
    StorageScope,
    TextDelta,
    ToolEnd,
    ToolStart,
    TurnDone,
    TurnError,
)
from vero.providers.registry import ProviderRegistry, UnknownModelError
from vero.security.redact import redact
from vero.services.memory import get_memory, list_memories, memory_block

TOOL_RISK = {t.name: t.risk for t in ALL_TOOLS}
# Tools that can only ever be allowed one call at a time (no "Always allow").
ONCE_ONLY = frozenset(t.name for t in ALL_TOOLS if t.risk == "exec" or t.always_ask)

log = logging.getLogger("vero.chat")

TITLE_SYSTEM_PROMPT = (
    "You write short titles for chat conversations. Reply with only the title: "
    "3 to 6 words, no quotes, no punctuation at the end."
)
DEFAULT_TITLE = "New chat"
TITLE_MAX = 60


def _sources(request: ChatRequest) -> list[dict[str, Any]]:
    rt = request.runtime
    return list(rt.ctx.extra.get("citations") or []) if rt is not None else []


def _with_attachment_note(m: Message) -> str:
    """When history is replayed, earlier attachments are named so the model knows they
    exist; their text is reachable through knowledge_search (this chat's files)."""
    names = [a.get("name", "file") for a in (m.attachments or []) if isinstance(a, dict)]
    if m.role != "user" or not names:
        return m.content
    return m.content + f"\n\n[Files attached to this message: {', '.join(names)}]"


def _proposals(request: ChatRequest) -> list[str]:
    rt = request.runtime
    return list(rt.ctx.extra.get("memory_proposals") or []) if rt is not None else []


class AttachmentError(ValueError):
    """An attached file is missing, still processing or unreadable (shown to the user)."""


class ConversationBusyError(RuntimeError):
    pass


class ConversationNotFoundError(LookupError):
    pass


def clean_title(raw: str) -> str:
    line = next((ln for ln in raw.strip().splitlines() if ln.strip()), "")
    line = re.sub(r"^(title\s*:\s*)", "", line.strip(), flags=re.I)
    line = line.strip().strip("\"'`*#").strip()
    line = re.sub(r"\s+", " ", line).rstrip(".!?:;,")
    return line[:TITLE_MAX].strip()


def fallback_title(first_message: str) -> str:
    words = re.sub(r"\s+", " ", first_message).strip().split(" ")[:6]
    return clean_title(" ".join(words)) or DEFAULT_TITLE


def get_owned_conversation(db: Session, user_id: str, conversation_id: str) -> Conversation:
    conv = db.scalar(
        select(Conversation).where(
            Conversation.id == conversation_id, Conversation.user_id == user_id
        )
    )
    if conv is None:
        raise ConversationNotFoundError(conversation_id)
    return conv


def redact_obj(value: Any) -> Any:
    """Redact secrets in every string inside a JSON-like value."""
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {k: redact_obj(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_obj(v) for v in value]
    return value


class ChatService:
    def __init__(
        self,
        db: Database,
        registry: ProviderRegistry,
        settings: Settings,
        hooks: HookRegistry | None = None,
        knowledge: Any = None,
    ) -> None:
        self.db = db
        # KnowledgeService (typed loosely: it imports from this package).
        self.knowledge = knowledge
        self.registry = registry
        self.settings = settings
        self.hooks = hooks or default_hooks()
        self.broker = ApprovalBroker()
        # Test seam: extra fields for every ToolContext (e.g. a fake search backend).
        self.tool_context_overrides: dict[str, Any] = {}
        self._busy: set[str] = set()
        self._titles_pending: set[str] = set()
        self._tasks: set[asyncio.Task[None]] = set()

    # -- turn ------------------------------------------------------------------------
    async def run_turn(
        self,
        user_id: str,
        conversation_id: str,
        content: str,
        model_id: str | None,
        attachment_ids: list[str] | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Yield SSE-ready events: start, delta*, then done or error.

        Raises ConversationNotFoundError / UnknownModelError / ConversationBusyError
        before the first event, so the API can answer with a normal HTTP error.
        """
        if conversation_id in self._busy:
            raise ConversationBusyError(conversation_id)
        prep = self._prepare(user_id, conversation_id, content, model_id, attachment_ids or [])
        self._busy.add(conversation_id)
        return self._stream(user_id, prep)

    def _prepare(
        self,
        user_id: str,
        conversation_id: str,
        content: str,
        model_id: str | None,
        attachment_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        with self.db.session() as db:
            conv = get_owned_conversation(db, user_id, conversation_id)
            model_id = model_id or conv.model
            provider, local_model = self.registry.resolve(model_id)  # UnknownModelError
            system_prompt: str | None = None
            preset_tools: list[str] | None = None
            preset_kbs: list[str] = []
            if conv.preset_id:
                preset = db.scalar(
                    select(Preset).where(Preset.id == conv.preset_id, Preset.user_id == user_id)
                )
                if preset and preset.system_prompt.strip():
                    system_prompt = preset.system_prompt
                if preset:
                    preset_tools = list(preset.tools or [])
                    preset_kbs = list(preset.knowledge or [])
            docs = self._attachments(db, user_id, conv.id, attachment_ids or [])
            user = db.get(User, user_id)
            # Temporary chats neither use nor suggest memories.
            memory_on = (
                self.settings.enable_memory
                and bool(user and user.memory_enabled)
                and not conv.temporary
            )
            runtime = None
            if getattr(provider, "supports_tools", False):
                runtime = self._runtime(
                    db, user_id, conv.id, preset_tools, preset_kbs, memory_on=memory_on
                )
            system_extra = ""
            if memory_on:
                tools = runtime.tools if runtime is not None else {}
                system_extra = memory_block(
                    list_memories(db, user_id, "active"),
                    self.settings.memory_prompt_chars,
                    tools="memory_propose" in tools,
                    searchable="memory_search" in tools,
                )
            images, model_text = self._attachment_inputs(
                db,
                docs,
                content,
                can_search=runtime is not None and "knowledge_search" in runtime.tools,
            )
            if runtime is not None and docs:
                runtime.tainted = True  # attached files are outside content

            prior = list(
                db.scalars(
                    select(Message)
                    .where(Message.conversation_id == conv.id, Message.user_id == user_id)
                    .order_by(Message.seq)
                )
            )
            last_seq = prior[-1].seq if prior else 0
            history = [
                ChatTurn(role=m.role, content=_with_attachment_note(m))  # type: ignore[arg-type]
                for m in prior
                if m.status == "complete" and m.role in ("user", "assistant")
            ]
            resume = None
            if (
                provider.name == "claude"
                and conv.sdk_session_id
                and conv.sdk_last_seq is not None
                and conv.sdk_last_seq == last_seq
            ):
                resume = conv.sdk_session_id

            user_msg = Message(
                conversation_id=conv.id,
                user_id=user_id,
                seq=last_seq + 1,
                role="user",
                content=content,
                model=model_id,
                attachments=[{"id": d.id, "name": d.name, "kind": d.kind} for d in docs],
            )
            db.add(user_msg)
            conv.model = model_id
            conv.updated_at = utcnow()
            db.commit()
            return {
                "conversation_id": conv.id,
                "user_message_id": user_msg.id,
                "assistant_seq": last_seq + 2,
                "model_id": model_id,
                "provider": provider,
                "is_first_turn": not prior,
                "user_content": content,
                "needs_title": not conv.temporary
                and not conv.title_generated
                and conv.id not in self._titles_pending,
                "request": ChatRequest(
                    model=local_model,
                    system_prompt=system_prompt,
                    history=history,
                    user_message=model_text,
                    resume_session_id=resume,
                    max_turns=self.settings.max_turns,
                    max_budget_usd=self.settings.max_budget_usd,
                    scope=StorageScope(user_id, conv.id),
                    runtime=runtime,
                    images=images,
                    system_extra=system_extra,
                ),
            }

    def _attachments(self, db: Session, user_id: str, cid: str, ids: list[str]) -> list[Document]:
        if not ids:
            return []
        docs = list(
            db.scalars(
                select(Document).where(
                    Document.id.in_(ids),
                    Document.user_id == user_id,
                    Document.conversation_id == cid,
                )
            )
        )
        if len(docs) != len(set(ids)):
            raise AttachmentError("An attached file was not found in this chat.")
        for d in docs:
            if d.status == "processing":
                raise AttachmentError(f"{d.name} is still being processed.")
            if d.status != "ready":
                raise AttachmentError(f"{d.name} could not be read: {d.error or 'failed'}.")
        order = {i: n for n, i in enumerate(ids)}
        return sorted(docs, key=lambda d: order[d.id])

    def _attachment_inputs(
        self, db: Session, docs: list[Document], content: str, *, can_search: bool
    ) -> tuple[list[ImageInput], str]:
        """Images go to the model as images. Text files go inline, wrapped as untrusted
        content, while they fit the budget; larger ones are left to knowledge_search."""
        images: list[ImageInput] = []
        blocks: list[str] = []
        budget = self.settings.inline_attachment_chars
        for d in docs:
            if d.kind == "image":
                images.append(
                    ImageInput(d.name, d.media_type, self.knowledge.path_for(d).read_bytes())
                )
                continue
            text = self.knowledge.document_text(db, d)
            if len(text) <= budget:
                budget -= len(text)
                blocks.append(wrap_untrusted(f"attached file: {d.name}", text))
            elif can_search:
                blocks.append(
                    f"[Attached file {d.name} is too long to include here "
                    f"({d.chars} characters). Use knowledge_search to find passages in it.]"
                )
            else:
                cut = max(budget, 0)
                budget = 0
                blocks.append(
                    wrap_untrusted(f"attached file: {d.name} (first part only)", text[:cut])
                )
        if not blocks:
            return images, content
        return images, content + "\n\n" + "\n\n".join(blocks)

    def _runtime(
        self,
        db: Session,
        user_id: str,
        cid: str,
        preset_tools: list[str] | None,
        knowledge_base_ids: list[str] | None = None,
        *,
        memory_on: bool = True,
    ) -> ToolRuntime | None:
        s = self.settings
        tools = tools_for_chat(s, preset_tools)
        if not memory_on:
            tools = {n: t for n, t in tools.items() if n not in MEMORY_TOOL_NAMES}
        agent_defs: dict[str, tuple[str, str, list[str]]] = {}
        if s.enable_subagents:
            for spec, sub_tools in subagents_for(set(tools)):
                agent_defs[spec.name] = (spec.description, spec.prompt, sub_tools)
        if not tools and not agent_defs:
            return None
        user = db.get(User, user_id)
        mode: Mode = "ask"
        if user is not None and user.permission_mode in MODES:
            mode = user.permission_mode
        rules = [
            Rule(effect=r.effect, tool=r.tool, domain=r.domain)  # type: ignore[arg-type]
            for r in db.scalars(select(PermissionRule).where(PermissionRule.user_id == user_id))
        ]
        ctx = ToolContext(
            user_id=user_id,
            conversation_id=cid,
            db=self.db,
            settings=s,
            **self.tool_context_overrides,
        )
        ctx.extra.setdefault("knowledge", self.knowledge)
        ctx.extra["knowledge_base_ids"] = list(knowledge_base_ids or [])
        rt = ToolRuntime(
            ctx,
            tools,
            mode=mode,
            rules=rules,
            hooks=self.hooks,
            broker=self.broker,
            approval_timeout=s.approval_timeout_seconds,
            max_output_chars=s.tool_output_max_chars,
            subagents={k: v[2] for k, v in agent_defs.items()},
        )
        rt.agent_defs = agent_defs  # type: ignore[attr-defined]
        return rt

    async def _stream(self, user_id: str, prep: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        cid: str = prep["conversation_id"]
        request: ChatRequest = prep["request"]
        provider = prep["provider"]
        parts: list[str] = []
        steps: list[dict[str, Any]] = []
        prep["steps"] = steps
        by_id: dict[str, dict[str, Any]] = {}
        finished = False
        try:
            yield {
                "event": "start",
                "data": {
                    "conversation_id": cid,
                    "user_message_id": prep["user_message_id"],
                    "model": prep["model_id"],
                },
            }
            attempt_resume = request.resume_session_id is not None
            while True:
                retry = False
                async for ev in provider.stream(request):
                    if isinstance(ev, TextDelta):
                        parts.append(ev.text)
                        yield {"event": "delta", "data": {"text": ev.text}}
                    elif isinstance(ev, ToolStart):
                        step = {
                            "id": ev.id,
                            "name": ev.name,
                            "input": redact_obj(ev.input),
                            "parent": ev.parent,
                            "status": "running",
                            "output": None,
                        }
                        steps.append(step)
                        by_id[ev.id] = step
                        yield {"event": "tool_start", "data": step}
                    elif isinstance(ev, ToolEnd):
                        step = by_id.get(ev.id) or {"id": ev.id, "name": "?", "input": {}}
                        step.update(status="error" if ev.is_error else "done", output=ev.output)
                        yield {
                            "event": "tool_end",
                            "data": {"id": ev.id, "status": step["status"], "output": ev.output},
                        }
                    elif isinstance(ev, ApprovalNeeded):
                        yield {
                            "event": "approval",
                            "data": {
                                "approval_id": ev.approval_id,
                                "tool": ev.tool,
                                "risk": TOOL_RISK.get(ev.tool, "exec"),
                                "once_only": ev.tool not in TOOL_RISK or ev.tool in ONCE_ONLY,
                                "summary": self._approval_summary(user_id, ev.tool, ev.input),
                                "input": redact_obj(ev.input),
                                "tool_use_id": ev.tool_use_id,
                            },
                        }
                    elif isinstance(ev, ApprovalDone):
                        yield {
                            "event": "approval_done",
                            "data": {"approval_id": ev.approval_id, "decision": ev.decision},
                        }
                    elif isinstance(ev, TurnDone):
                        msg_id, total = self._save_reply(
                            user_id,
                            prep,
                            ev.text or "".join(parts),
                            "complete",
                            ev.cost_usd,
                            ev.session_id,
                        )
                        finished = True
                        yield {
                            "event": "done",
                            "data": {
                                "message_id": msg_id,
                                "cost_usd": ev.cost_usd,
                                "total_cost_usd": total,
                                "sources": _sources(request),
                                "memory_proposals": _proposals(request),
                            },
                        }
                        if prep["needs_title"]:
                            self._spawn_title(
                                user_id, cid, prep["model_id"], prep["user_content"], ev.text
                            )
                        return
                    elif isinstance(ev, TurnError):
                        if attempt_resume and not parts and not steps:
                            # Stored SDK session unusable (e.g. data dir reset):
                            # start a fresh session with the history inlined.
                            log.info("resume failed for %s; retrying without resume", cid)
                            request.resume_session_id = None
                            attempt_resume = False
                            retry = True
                            break
                        self._save_reply(user_id, prep, "".join(parts), "error", None, None)
                        finished = True
                        yield {"event": "error", "data": {"message": ev.message}}
                        return
                if not retry:
                    break
            if not finished:
                self._save_reply(user_id, prep, "".join(parts), "error", None, None)
                finished = True
                yield {"event": "error", "data": {"message": "The model ended unexpectedly."}}
        finally:
            if not finished:
                # Client disconnected or task cancelled mid-stream: keep what we have.
                try:
                    self._save_reply(user_id, prep, "".join(parts), "stopped", None, None)
                except Exception:
                    log.exception("failed to save stopped reply for %s", cid)
            # Any approval still waiting belongs to a turn that is over: deny it.
            self.broker.cancel_conversation(cid)
            self._busy.discard(cid)

    def _approval_summary(self, user_id: str, tool: str, args: dict[str, Any]) -> str | None:
        """A readable line for the approval card where the input alone is just an id."""
        if tool == "memory_forget" and isinstance(args.get("id"), str):
            with self.db.session() as db:
                m = get_memory(db, user_id, args["id"])
                return m.content if m is not None else None
        return None

    def _save_reply(
        self,
        user_id: str,
        prep: dict[str, Any],
        text: str,
        status: str,
        cost: float | None,
        session_id: str | None,
    ) -> tuple[int, float]:
        with self.db.session() as db:
            conv = get_owned_conversation(db, user_id, prep["conversation_id"])
            msg = Message(
                conversation_id=conv.id,
                user_id=user_id,
                seq=prep["assistant_seq"],
                role="assistant",
                content=text,
                model=prep["model_id"],
                status=status,
                cost_usd=cost,
                tool_steps=list(prep.get("steps") or []),
                sources=_sources(prep["request"]),
            )
            db.add(msg)
            if cost:
                conv.total_cost_usd = (conv.total_cost_usd or 0.0) + cost
            if status == "complete" and prep["provider"].name == "claude" and session_id:
                conv.sdk_session_id = session_id
                conv.sdk_last_seq = prep["assistant_seq"]
            conv.updated_at = utcnow()
            db.commit()
            return msg.id, conv.total_cost_usd

    # -- titles ------------------------------------------------------------------
    def _spawn_title(
        self, user_id: str, cid: str, model_id: str, first_user: str, reply: str
    ) -> None:
        if cid in self._titles_pending:
            return
        self._titles_pending.add(cid)
        task = asyncio.create_task(self.generate_title(user_id, cid, model_id, first_user, reply))
        self._tasks.add(task)

        def _done(t: asyncio.Task[None]) -> None:
            self._tasks.discard(t)
            self._titles_pending.discard(cid)

        task.add_done_callback(_done)

    async def generate_title(
        self, user_id: str, cid: str, model_id: str, first_user: str, reply: str
    ) -> None:
        title = ""
        cost: float | None = None
        try:
            provider, local_model = self.registry.resolve(model_id)
            prompt = f"User: {first_user[:2000]}\n\nAssistant: {reply[:1000]}"
            result = await asyncio.wait_for(
                provider.complete(
                    local_model, TITLE_SYSTEM_PROMPT, prompt, StorageScope(user_id, cid)
                ),
                timeout=60,
            )
            title, cost = clean_title(result.text), result.cost_usd
        except (UnknownModelError, Exception) as exc:
            log.info("title generation failed for %s: %s", cid, type(exc).__name__)
        title = title or fallback_title(first_user)
        with self.db.session() as db:
            try:
                conv = get_owned_conversation(db, user_id, cid)
            except ConversationNotFoundError:
                return
            if conv.title_generated or conv.title != DEFAULT_TITLE:
                conv.title_generated = True  # user renamed it meanwhile; keep theirs
            else:
                conv.title = title
                conv.title_generated = True
            if cost:
                conv.total_cost_usd = (conv.total_cost_usd or 0.0) + cost
            db.commit()

    def busy_conversations(self) -> set[str]:
        """Chats with a reply in progress (not to be deleted mid-stream)."""
        return set(self._busy)

    async def wait_for_background(self) -> None:
        if self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
