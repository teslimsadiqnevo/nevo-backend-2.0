"""Where each key word stands in the text it is served with (S221).

The player searched the text for the word itself, so "ion" lit up inside
"reaction". The places are worked out as the text is read, never trusted from
what was stored, because a section's words can be edited after it is made.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any


def _units(text: str) -> int:
    """Length as JavaScript counts it: some characters take two."""

    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def _pattern(term: str) -> re.Pattern[str] | None:
    words = [re.escape(word) for word in term.split()]
    if not words:
        return None
    # A whole word, in any case, with the plural of a word that ends in a letter.
    plural = "(?:es|s)?" if term.rstrip()[-1].isalpha() else ""
    return re.compile(rf"(?<![^\W_]){r'\s+'.join(words)}{plural}(?![^\W_])", re.IGNORECASE)


def placed(body: str, terms: Iterable[Any]) -> list[dict[str, Any]]:
    """The terms, each with its places in ``body``. No two places overlap."""

    found = [dict(term) for term in terms if isinstance(term, dict)]
    taken: list[tuple[int, int]] = []
    # The longer term first: "molar mass" keeps its words from "mass".
    for term in sorted(found, key=lambda item: -len(str(item.get("term") or ""))):
        spans: list[tuple[int, int]] = []
        pattern = _pattern(str(term.get("term") or ""))
        for match in pattern.finditer(body) if pattern else ():
            start, end = match.span()
            if all(end <= first or start >= last for first, last in taken):
                taken.append((start, end))
                spans.append((start, end))
        term["places"] = [
            {"start": _units(body[:start]), "end": _units(body[:end])} for start, end in spans
        ]
    return found
