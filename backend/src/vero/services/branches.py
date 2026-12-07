"""Chat branches: messages form a tree through parent_id.

Editing a message or retrying a reply adds a sibling instead of overwriting anything,
so every version stays available. A chat shows one branch at a time: the path from
the first message to Conversation.leaf_id.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Protocol


class Node(Protocol):
    @property
    def id(self) -> int: ...
    @property
    def parent_id(self) -> int | None: ...
    @property
    def seq(self) -> int: ...


def path_to[N: Node](msgs: Sequence[N], leaf_id: int | None) -> list[N]:
    """Messages from the first one down to leaf_id, in order. With no leaf (or one that
    is gone), the newest message is used. A broken or looping chain stops cleanly."""
    if not msgs:
        return []
    by_id = {m.id: m for m in msgs}
    node = by_id.get(leaf_id) if leaf_id is not None else None
    if node is None:
        node = max(msgs, key=lambda m: m.seq)
    out: list[N] = []
    seen: set[int] = set()
    while node is not None and node.id not in seen:
        seen.add(node.id)
        out.append(node)
        node = by_id.get(node.parent_id) if node.parent_id is not None else None
    out.reverse()
    return out


def children[N: Node](msgs: Iterable[N]) -> dict[int | None, list[N]]:
    """Children of each message (None: first messages), oldest first."""
    out: dict[int | None, list[N]] = {}
    for m in sorted(msgs, key=lambda m: m.seq):
        out.setdefault(m.parent_id, []).append(m)
    return out


def newest_leaf[N: Node](msgs: Sequence[N], start_id: int) -> N | None:
    """The most recent message in start_id's subtree. Children are always newer than
    their parent, so it is a leaf: choosing a version returns to where that branch ended."""
    kids = children(msgs)
    by_id = {m.id: m for m in msgs}
    start = by_id.get(start_id)
    if start is None:
        return None
    best = start
    stack = [start]
    seen: set[int] = set()
    while stack:
        node = stack.pop()
        if node.id in seen:
            continue
        seen.add(node.id)
        if node.seq > best.seq:
            best = node
        stack.extend(kids.get(node.id, []))
    return best


def sibling_ids[N: Node](msgs: Sequence[N], path: Sequence[N]) -> dict[int, list[int]]:
    """For each message on the path, the ids of all its versions (itself included)."""
    kids = children(msgs)
    return {m.id: [s.id for s in kids.get(m.parent_id, [m])] for m in path}
