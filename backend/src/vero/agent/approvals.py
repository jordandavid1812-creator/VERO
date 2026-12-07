"""Pending tool approvals. A paused tool call waits on a future that only an
authenticated request from the owning user (POST /api/chats/{cid}/approvals/{id}) can
resolve. Nothing the model produces can resolve it."""

from __future__ import annotations

import asyncio
import secrets
from dataclasses import dataclass, field
from typing import Any, Literal

Decision = Literal["allow", "deny"]


@dataclass
class Pending:
    id: str
    user_id: str
    conversation_id: str
    tool: str
    args: dict[str, Any]
    future: asyncio.Future[Decision] = field(repr=False)
    loop: asyncio.AbstractEventLoop = field(repr=False)
    # Risky kinds (commands, file writes, outside connections) are never "always allowed".
    once_only: bool = True
    risk: str = "exec"


class ApprovalBroker:
    def __init__(self) -> None:
        self._pending: dict[str, Pending] = {}

    def create(
        self,
        user_id: str,
        conversation_id: str,
        tool: str,
        args: dict[str, Any],
        *,
        once_only: bool = True,
        risk: str = "exec",
    ) -> Pending:
        loop = asyncio.get_running_loop()
        p = Pending(
            id=secrets.token_hex(16),
            user_id=user_id,
            conversation_id=conversation_id,
            tool=tool,
            args=args,
            future=loop.create_future(),
            loop=loop,
            once_only=once_only,
            risk=risk,
        )
        self._pending[p.id] = p
        return p

    def get(self, user_id: str, conversation_id: str, approval_id: str) -> Pending | None:
        p = self._pending.get(approval_id)
        if p is None or p.user_id != user_id or p.conversation_id != conversation_id:
            return None
        return p

    def resolve(
        self, user_id: str, conversation_id: str, approval_id: str, decision: Decision
    ) -> bool:
        p = self.get(user_id, conversation_id, approval_id)
        if p is None or p.future.done():
            return False
        # Futures are not thread-safe: hand the result to the loop that owns it (API
        # handlers may run in a worker thread).
        p.loop.call_soon_threadsafe(_set, p.future, decision)
        return True

    def discard(self, approval_id: str) -> None:
        p = self._pending.pop(approval_id, None)
        if p is not None:
            p.loop.call_soon_threadsafe(_set, p.future, "deny")

    def cancel_conversation(self, conversation_id: str) -> None:
        for aid in [a for a, p in self._pending.items() if p.conversation_id == conversation_id]:
            self.discard(aid)


def _set(fut: asyncio.Future[Decision], decision: Decision) -> None:
    if not fut.done():
        fut.set_result(decision)
