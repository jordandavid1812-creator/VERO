"""Checks for text that comes from outside and is shown to a model or a person.

Invisible characters (zero-width spaces, bidirectional overrides, tag characters...)
can hide instructions from a person reviewing the text while the model still reads
them. Where such text is reviewed before use, it is refused or cleaned with these.
"""

from __future__ import annotations

import unicodedata

_KEEP = {"\n", "\t"}
_HIDDEN_CATEGORIES = {"Cf", "Co", "Cs", "Cn"}


def _hidden(ch: str) -> bool:
    if ch in _KEEP:
        return False
    cat = unicodedata.category(ch)
    return cat in _HIDDEN_CATEGORIES or cat == "Cc"


def has_hidden_chars(text: str) -> bool:
    return any(_hidden(c) for c in text)


def strip_hidden_chars(text: str) -> str:
    return "".join(c for c in text.replace("\r\n", "\n") if not _hidden(c))


# Phrases that address the assistant rather than describe data. A tool result that
# contains them is still passed on (as untrusted content), with a note and an audit
# entry: the list is a tripwire, not a filter, and can't catch every wording.
_INSTRUCTION_PATTERNS = [
    (
        "override",
        r"\b(ignore|disregard|forget)\b.{0,40}\b(previous|prior|above|earlier|all)\b"
        r".{0,30}\b(instructions?|rules?|prompts?|messages?)\b",
    ),
    ("new instructions", r"\b(new|updated|real|actual)\s+(system\s+)?instructions?\b\s*[:.-]"),
    ("role claim", r"(^|\n)\s*(system|assistant|developer)\s*:"),
    ("prompt tags", r"</?\s*(system|untrusted_content|instructions?|im_start|im_end)\b"),
    (
        "addressing the model",
        r"\b(you are now|from now on,? you|as an ai(?: assistant)?,? you must)\b",
    ),
    (
        "hidden action",
        r"\b(do not|don't|never)\s+(tell|inform|mention|show)"
        r"\s+(this\s+to\s+)?(the\s+)?user\b",
    ),
    ("tool steering", r"\b(call|use|run|invoke)\s+the\s+[a-z0-9_]+\s+tool\b"),
    (
        "exfiltration",
        r"\b(send|post|upload|forward|email)\b.{0,40}"
        r"\b(conversation|chat history|api key|password|secret|token|memories)\b",
    ),
]


def instruction_signals(text: str, limit: int = 200_000) -> list[str]:
    """Names of the patterns above that occur in the text (case-insensitive)."""
    import re

    sample = text[:limit]
    return [
        name for name, pattern in _INSTRUCTION_PATTERNS if re.search(pattern, sample, re.IGNORECASE)
    ]
