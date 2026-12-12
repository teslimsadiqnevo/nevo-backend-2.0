"""Nothing diagnostic or evaluative is named to a child (Lydia's checklist, 12).

Zero-Tag (nevo.ai_gateway.compliance) keeps diagnoses and learning-style
labels out of model output. It does not cover evaluative words about the
learner ("you are struggling", "behind your class"), and it never sees the
wording written in code: break offers, step-up, the Socratic hand-off,
feedback and error messages. This guard does, at the edge, on every JSON
response to a learner (a school pupil or a /me account), whatever wrote it.

Phrases, never single words: "slow" is the Slower control and "weak" is a
weak acid; "you are struggling" is never teaching. Only the fields the
backend composes for the learner are scanned (see FIELDS), so lesson text a
teacher or the learner wrote is never rewritten.

CHILD_WORDING_GUARD=log records hits without changing anything; replace
(the default) swaps a hit for a neutral line. Hits are logged with the
route, field and phrase, never the learner.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

logger = logging.getLogger(__name__)

#: Lydia approves this list; additions go through her.
PHRASES = (
    "you are struggling",
    "you're struggling",
    "you seem to be struggling",
    "struggling learner",
    "struggling reader",
    "struggling student",
    "weak learner",
    "weak student",
    "weak reader",
    "slow learner",
    "slow reader",
    "poor reader",
    "poor student",
    "low ability",
    "low-ability",
    "below average",
    "behind your class",
    "behind the class",
    "behind your classmates",
    "behind other students",
    "you failed",
    "you are failing",
    "you're failing",
    "not smart",
    "attention problem",
    "attention problems",
    "can't focus",
    "cannot focus",
    "you have dyslexia",
    "you are dyslexic",
    "you have adhd",
    "learning disability",
    "special needs",
)

#: Response fields the backend composes for a learner.
FIELDS = frozenset(
    {
        "studentMessage",
        "message",
        "feedback",
        "reason",
        "hint",
        "guidedQuestions",
        "handoffPrompts",
        "breakMessage",
        "encouragement",
    }
)

NEUTRAL = "Let's keep going."

_APOSTROPHES = "['" + chr(0x2019) + "]"


def _phrase_pattern(phrase: str) -> str:
    body = re.escape(phrase).replace("'", _APOSTROPHES).replace(r"\ ", r"\s+")
    return r"(?<!\w)" + body + r"(?!\w)"


_PATTERN = re.compile("|".join(_phrase_pattern(p) for p in PHRASES), re.IGNORECASE)


def find(text: str) -> str | None:
    """The first listed phrase in the text, lower-cased, or None."""

    match = _PATTERN.search(text)
    return match.group(0).casefold() if match else None


def clean(payload: Any, *, path: str, replace: bool) -> tuple[Any, int]:
    """The payload with listed phrases taken out of learner-facing fields."""

    hits = 0

    def walk(value: Any, field: str | None) -> Any:
        nonlocal hits
        if isinstance(value, dict):
            return {key: walk(item, key) for key, item in value.items()}
        if isinstance(value, list):
            if field in FIELDS:
                kept = []
                for item in value:
                    phrase = find(item) if isinstance(item, str) else None
                    if phrase:
                        hits += 1
                        logger.warning(
                            "Child wording hit path=%s field=%s phrase=%r", path, field, phrase
                        )
                        if replace:
                            continue
                    kept.append(walk(item, None))
                return kept
            return [walk(item, field) for item in value]
        if isinstance(value, str) and field in FIELDS:
            phrase = find(value)
            if phrase:
                hits += 1
                logger.warning("Child wording hit path=%s field=%s phrase=%r", path, field, phrase)
                return NEUTRAL if replace else value
        return value

    return walk(payload, None), hits


def clean_body(body: bytes, *, path: str, replace: bool) -> bytes | None:
    """A JSON body with hits handled, or None when nothing needed changing."""

    if not _PATTERN.search(body.decode("utf-8", errors="ignore")):
        return None
    try:
        payload = json.loads(body)
    except ValueError:
        return None
    cleaned, hits = clean(payload, path=path, replace=replace)
    if not hits or not replace:
        return None
    return json.dumps(cleaned, ensure_ascii=False, separators=(",", ":")).encode()


async def guard(request: Any, call_next: Any) -> Any:
    """HTTP middleware: learner JSON responses pass through clean_body.

    A learner is marked by nevo.api.auth._note_learner on request.state as
    the principal is resolved; any other response passes untouched.
    """

    from fastapi import Response

    from nevo.core.config import get_settings

    response = await call_next(request)
    mode = get_settings().child_wording_guard
    if (
        mode == "off"
        or not getattr(request.state, "learner", False)
        or "application/json" not in response.headers.get("content-type", "")
    ):
        return response
    body = b"".join([chunk async for chunk in response.body_iterator])
    cleaned = clean_body(body, path=request.url.path, replace=mode == "replace")
    headers = {k: v for k, v in response.headers.items() if k.lower() != "content-length"}
    return Response(
        content=cleaned if cleaned is not None else body,
        status_code=response.status_code,
        headers=headers,
        media_type=response.media_type,
    )
