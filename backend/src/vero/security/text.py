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
