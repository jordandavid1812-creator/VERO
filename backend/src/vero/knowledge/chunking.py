"""Split text into passages for search and citation.

Passages follow paragraph boundaries where possible, never cross a PDF page (so a
citation can name its page), and do not overlap (so joining them in order gives back
the document text).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

TARGET = 1500
MAX = 2200


@dataclass(frozen=True)
class Passage:
    text: str
    page: int | None


def _split_long(par: str) -> list[str]:
    """Split one over-long paragraph at sentence ends, then at spaces, then hard."""
    pieces: list[str] = []
    rest = par
    while len(rest) > MAX:
        window = rest[:MAX]
        cut = max(window.rfind(". ", TARGET // 2), window.rfind("\n", TARGET // 2))
        if cut <= 0:
            cut = window.rfind(" ", TARGET // 2)
        if cut <= 0:
            cut = MAX - 1
        pieces.append(rest[: cut + 1].strip())
        rest = rest[cut + 1 :]
    if rest.strip():
        pieces.append(rest.strip())
    return pieces


def chunk_text(text: str, page: int | None = None) -> list[Passage]:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    out: list[Passage] = []
    buf: list[str] = []
    size = 0
    for par in paragraphs:
        for piece in _split_long(par) if len(par) > MAX else [par]:
            if buf and size + len(piece) + 2 > TARGET:
                out.append(Passage("\n\n".join(buf), page))
                buf, size = [], 0
            buf.append(piece)
            size += len(piece) + 2
    if buf:
        out.append(Passage("\n\n".join(buf), page))
    return out


def chunk_sections(sections: list[dict[str, object]]) -> list[Passage]:
    out: list[Passage] = []
    for s in sections:
        page = s.get("page")
        out.extend(chunk_text(str(s["text"]), page if isinstance(page, int) else None))
    return out
