"""Reading a photo of a child's paper working (T5). The photo is never stored.

ADR 0009: the image is held for one read and then gone. It is never written to
disk or anywhere else of ours, not kept when the read fails, and has no thumbnail or
cache. It reaches only a Claude model that keeps no requests (the providers
refuse the others). What is kept is what Nevo read: each step's line, marked
exactly as the typed route marks it.

One call does both jobs: a photo with someone in it is not read at all, and
otherwise each step is read as written. The wording a child sees is Lydia's
(21 Dec), and the rule against a failure state is hers too: an unfinished page
is "Keep going." with nothing about what is wrong.

When it is Nevo that failed, and not the photo, nothing here says otherwise:
PhotoReaderUnavailable, so the app keeps the photo and offers to send it again
(Yinka, 24 Dec).
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any, Literal
from uuid import UUID

PROMPT_NAME = "paper_work_photo.default"

#: Lydia, 21 Dec (the line beneath is hers from 12 Nov, unchanged).
PERSON_HEADING = "Let's try that again."
PERSON_LINE = (
    "There is someone in this photo, so Nevo has not read it. "
    "Take another one of just your working."
)
KEEP_GOING_HEADING = "Keep going."
KEEP_GOING_LINE = (
    "Nevo has read what you have so far. Finish the rest and take another photo when you are done."
)
#: Lydia, 23 Dec. Covers all three causes without guessing which one it was.
UNREADABLE_HEADING = "Nevo couldn't read this one."
UNREADABLE_LINE = (
    "The photo might be too dark or blurry, or part of the page might be missing.\n"
    "Try another in good light with the whole page showing, or type your working instead."
)
#: Lydia, 26 Dec. Nevo read this photo and something in it was blocked, so it
#: is never said to be unreadable. It would be stopped every time, so neither
#: line may invite a retake.
TYPE_INSTEAD_HEADING = "Let's do this another way."
TYPE_INSTEAD_LINE = "Nevo can't use this photo. Type your working instead."
#: Only once the read is confirmed, never on the attempt (D208).
READ_LINE = "Got it. Nevo has read your working."

#: Heroku ends a request at 30 seconds, counted from when the photo has arrived. The
#: whole read stops here, its safety checks and any second try included, which
#: leaves time to mark the work and answer.
READ_SECONDS = 25
#: The model's own share, so a slow one is recorded as a failed call first.
MODEL_SECONDS = 20

Outcome = Literal["person_in_photo", "unreadable", "type_instead", "keep_going", "read"]


@dataclass(frozen=True, slots=True)
class PhotoRead:
    outcome: Outcome
    #: stepId to the line as written. Empty unless the page was read.
    written: dict[str, str] = field(default_factory=dict)


class PhotoReaderUnavailable(Exception):
    """The reader failed, timed out or answered nonsense. Not the photo's fault."""


def _json(text: str) -> dict[str, Any]:
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no JSON object")
    value = json.loads(text[start : end + 1])
    if not isinstance(value, dict):
        raise ValueError("not an object")
    return value


def parse_read(text: str, step_ids: list[str]) -> PhotoRead:
    """What the model said, held to what the route may do with it.

    Never a guess: a wrong read would mark a child against working they did
    not write. A page the model could not read is unreadable. An answer that is
    not in the shape asked for says nothing about the photo, so it is the
    reader that failed.
    """
    try:
        payload = _json(text)
    except ValueError as error:
        raise PhotoReaderUnavailable from error
    person, readable = payload.get("person"), payload.get("readable")
    if person is True:
        return PhotoRead("person_in_photo")
    if person is not False or not isinstance(readable, bool):
        # No clear answer on whether someone is there: nothing is read.
        raise PhotoReaderUnavailable
    if not readable:
        return PhotoRead("unreadable")
    lines: dict[str, str] = {}
    for row in payload.get("steps") or []:
        if not isinstance(row, dict):
            continue
        step_id = str(row.get("stepId") or "")
        written = row.get("written")
        if step_id in step_ids and isinstance(written, str) and written.strip():
            lines[step_id] = written.strip()[:500]
    if not lines:
        return PhotoRead("unreadable")
    if any(step_id not in lines for step_id in step_ids):
        return PhotoRead("keep_going")
    return PhotoRead("read", lines)


async def read_photo(
    gateway: Any,
    *,
    student_id: UUID,
    image: Any,
    steps: list[dict[str, Any]],
) -> PhotoRead:
    """Ask the model what the page says. The image goes no further than this call."""
    from nevo.ai_gateway.config import AiGatewaySettings
    from nevo.ai_gateway.errors import AiGatewayError
    from nevo.ai_gateway.safety import SafetyBlocked
    from nevo.domain.ai_gateway.entities import AiGenerationRequest
    from nevo.domain.ai_gateway.vocabulary import AiService

    step_ids = [str(step.get("id")) for step in steps]
    work = [{"stepId": str(step.get("id")), "prompt": step.get("prompt")} for step in steps]
    request = AiGenerationRequest(
        requester_user_id=student_id,
        student_id=student_id,
        service=AiService.ADAPTATION,
        prompt_name=PROMPT_NAME,
        variables={"steps": json.dumps(work, ensure_ascii=False)},
        max_output_tokens=1024,
        timeout_seconds=MODEL_SECONDS,
        model=AiGatewaySettings().anthropic_sonnet_model,
        cache_prompt=False,
        json_output=True,
        images=(image,),
    )
    try:
        async with asyncio.timeout(READ_SECONDS):
            result = await gateway.generate(request)
    except SafetyBlocked:
        # The same page would be stopped again, so another photo is no way out.
        return PhotoRead("type_instead")
    except (TimeoutError, AiGatewayError) as error:
        raise PhotoReaderUnavailable from error
    if result.fallback_used:
        raise PhotoReaderUnavailable
    return parse_read(result.text, step_ids)
