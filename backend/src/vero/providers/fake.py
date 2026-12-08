"""Deterministic offline provider for tests and E2E. Enabled only by
VERO_ENABLE_FAKE_PROVIDER=true; never registered otherwise."""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
from collections.abc import AsyncIterator

from vero.providers.base import (
    ChatRequest,
    Completion,
    ModelInfo,
    ProviderEvent,
    Reasoning,
    StorageScope,
    TextDelta,
    TurnDone,
    TurnError,
)

MARKDOWN_REPLY = (
    "Here is **bold** text and a list:\n\n- one\n- two\n\n"
    "```python\nprint('hello from vero')\n```\n"
)


class FakeProvider:
    name = "fake"
    supports_tools = True

    def __init__(self, delay: float = 0.0) -> None:
        self.delay = delay
        self.requests: list[ChatRequest] = []
        self.supports_documents = False  # tests turn it on to check native PDFs

    def models(self) -> list[ModelInfo]:
        return [
            ModelInfo(id="fake:echo", provider="fake", model="echo", label="Fake echo (test)"),
            ModelInfo(id="fake:markdown", provider="fake", model="markdown", label="Fake markdown"),
            ModelInfo(id="fake:error", provider="fake", model="error", label="Fake error"),
            ModelInfo(id="fake:tools", provider="fake", model="tools", label="Fake tools (test)"),
        ]

    async def stream(self, request: ChatRequest) -> AsyncIterator[ProviderEvent]:
        self.requests.append(request)
        if request.model == "error":
            yield TurnError("Fake provider error.")
            return
        if request.model == "tools":
            async for ev in self._tools(request):
                yield ev
            return
        thinking = request.thinking or {}
        if thinking.get("type") == "adaptive" and thinking.get("display") == "summarized":
            yield Reasoning(f"Considered: {request.user_message[:60]}")
        names = ", ".join(d.name for d in request.documents)
        doc_note = f" [documents: {names}]" if names else ""
        reply = (
            MARKDOWN_REPLY
            if request.model == "markdown"
            else f"Echo: {request.user_message} (history={len(request.history)})"
            + (f" [images: {', '.join(i.name for i in request.images)}]" if request.images else "")
            + doc_note
            + (" [summary]" if "<conversation_summary>" in request.system_extra else "")
        )
        for i in range(0, len(reply), 8):
            if self.delay:
                await asyncio.sleep(self.delay)
            yield TextDelta(reply[i : i + 8])
        usage: dict[str, object] = {
            "input_tokens": 100,
            "output_tokens": len(reply.split()),
            "cache_read_input_tokens": 300 if request.resume_session_id else 0,
            "cache_creation_input_tokens": 0 if request.resume_session_id else 300,
        }
        yield TurnDone(
            text=reply,
            cost_usd=0.001,
            session_id=f"fake-session-{len(self.requests)}",
            usage=usage,
        )

    async def _tools(self, request: ChatRequest) -> AsyncIterator[ProviderEvent]:
        """Lines of the form `tool: <name> <json args>` are executed in order through the
        real ToolRuntime (permissions, approvals, hooks), then the results are echoed."""
        rt = request.runtime
        calls = []
        for line in request.user_message.splitlines():
            if line.startswith("tool:"):
                name, _, raw = line[5:].strip().partition(" ")
                try:
                    calls.append((name, json.loads(raw or "{}")))
                except ValueError:
                    calls.append((name, {"_unparsed": raw}))
        if rt is None or not calls:
            reply = "No tools were called."
            yield TextDelta(reply)
            yield TurnDone(text=reply, cost_usd=0.0)
            return
        queue: asyncio.Queue[ProviderEvent | None] = asyncio.Queue()
        rt.bind(queue.put_nowait)
        results: list[str] = []

        async def run() -> None:
            try:
                for i, (name, args) in enumerate(calls):
                    out, err = await rt.call(name, args, f"fake_tool_{i}")
                    results.append(f"{name}: {'ERROR ' if err else ''}{out}")
            finally:
                queue.put_nowait(None)

        task = asyncio.create_task(run())
        try:
            while (ev := await queue.get()) is not None:
                yield ev
        finally:
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        reply = "Tool results:\n\n" + "\n\n".join(results)
        yield TextDelta(reply)
        yield TurnDone(text=reply, cost_usd=0.0)

    async def _research(self, system_prompt: str, prompt: str) -> Completion:
        """Deep Research steps. Plan: three sub-questions ("MANYQ" asks for eight). Extract:
        the first sentence of each source, plus a finding citing a source that doesn't exist
        and one whose quote isn't in its source (both must be dropped). Report: the findings,
        plus a citation [99] that must be removed. "SLOWRESEARCH" makes extraction slow."""
        if system_prompt.startswith("You plan research"):
            q = prompt.split("<question>\n", 1)[-1].split("\n</question>", 1)[0]
            n = 8 if "MANYQ" in q else 3
            subs = ["background", "latest figures", "criticism", *[f"angle {i}" for i in range(5)]]
            return Completion(json.dumps({"questions": [f"{q} {x}" for x in subs[:n]]}), 0.01)
        if system_prompt.startswith("You extract findings"):
            if "SLOWRESEARCH" in prompt:
                await asyncio.sleep(30)
            findings: list[dict[str, object]] = []
            for n, text in re.findall(r'<source n="(\d+)"[^>]*>\n([\s\S]*?)\n</source>', prompt):
                sentence = " ".join(text.split(". ")[0].split()[:14])
                findings.append({"claim": f"Source {n} says: {sentence}", "sources": [int(n)],
                                 "quote": sentence, "date": ""})  # fmt: skip
                findings.append({"claim": "Misquoted", "sources": [int(n)],
                                 "quote": "words that are not in this page at all"})  # fmt: skip
            findings.append({"claim": "Invented", "sources": [99], "quote": "anything at all"})
            return Completion(json.dumps({"findings": findings}), 0.01)
        lines = prompt.split("<findings>\n", 1)[-1].split("\n</findings>", 1)[0]
        return Completion(
            "## Summary\nThe sources agree on the main points [1]. A made-up claim [99].\n\n"
            f"## Key findings\n{lines}\n\n## Where sources disagree\nThey don't.\n\n"
            "## Open questions\nNewer data would help.",
            0.01,
        )

    async def complete(
        self,
        model: str,
        system_prompt: str,
        prompt: str,
        scope: StorageScope | None = None,
        max_budget_usd: float | None = None,
    ) -> Completion:
        if "asked for it" in system_prompt:
            # Sampling: echo the last request line, so tests can see the round trip.
            last = prompt.rsplit("[user]\n", 1)[-1].split("\n\n(Answer", 1)[0]
            return Completion(text=f"Model says: {last[:200]}", cost_usd=0.001)
        if system_prompt.startswith("You grade"):
            # Eval grader: "BAD" in the answer scores low, anything else full marks.
            answer = prompt.split("<answer>", 1)[-1]
            score = 0.2 if "BAD" in answer else 1.0
            return Completion(text=json.dumps({"score": score, "reason": "fake"}), cost_usd=0.0001)
        if system_prompt.startswith("You sort messages"):
            # Auto mode's classifier: a word from the message decides.
            for level in ("complex", "simple", "normal"):
                if level.upper() in prompt:
                    return Completion(text=level, usage={"input_tokens": 50}, cost_usd=0.0001)
            return Completion(text="I am not sure", cost_usd=0.0001)
        if system_prompt.startswith("You review an answer"):
            # Self-check review: "WRONG" in the answer is a factual error; "GARBLE" breaks
            # the reply format; anything else passes.
            answer = prompt.split("<answer>", 1)[-1]
            if "GARBLE" in answer:
                return Completion(text="I think it is fine.", cost_usd=0.0003)
            if "WRONG" in answer:
                issue = {"kind": "factual", "note": "WRONG is incorrect; it should be right."}
                return Completion(
                    text=json.dumps({"verdict": "revise", "issues": [issue]}), cost_usd=0.0003
                )
            return Completion(text='{"verdict": "ok", "issues": []}', cost_usd=0.0003)
        if system_prompt.startswith("You revise an answer"):
            answer = prompt.split("<answer>\n", 1)[-1].split("\n</answer>", 1)[0]
            return Completion(text=answer.replace("WRONG", "right"), cost_usd=0.0004)
        if system_prompt.startswith(("You plan research", "You extract findings", "You write a")):
            return await self._research(system_prompt, prompt)
        if "<transcript>" in prompt:
            # Summary: the user's lines, so tests can see what was folded in.
            said = [
                ln.strip()
                for block in prompt.split("[user]\n")[1:]
                for ln in block.splitlines()[:1]
            ]
            return Completion(text="Summary: " + " | ".join(said), cost_usd=0.0002)
        first_line = prompt.split("User:", 1)[-1].strip().splitlines()[0]
        words = first_line.split()[:5]
        return Completion(text='"' + " ".join(words).title() + '"', cost_usd=0.0001)
