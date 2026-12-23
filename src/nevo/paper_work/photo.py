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
"""

from __future__ import annotations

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
#: Only once the read is confirmed, never on the attempt (D208).
READ_LINE = "Got it. Nevo has read your working."

Outcome = Literal["person_in_photo", "unreadable", "keep_going", "read"]


@dataclass(frozen=True, slots=True)
class PhotoRead:
    outcome: Outcome
    #: stepId to the line as written. Empty unless the page was read.
    written: dict[str, str] = field(default_factory=dict)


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

    Anything that cannot be read cleanly is unreadable, never a guess: a
    wrong read would mark a child against working they did not write.
    """
    try:
        payload = _json(text)
    except ValueError:
        return PhotoRead("unreadable")
    if payload.get("person") is not False:
        # Absent or anything but an explicit no is treated as someone there.
        return PhotoRead("person_in_photo")
    if payload.get("readable") is not True:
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
    from nevo.domain.ai_gateway.entities import AiGenerationRequest
    from nevo.domain.ai_gateway.vocabulary import AiService

    step_ids = [str(step.get("id")) for step in steps]
    work = [{"stepId": str(step.get("id")), "prompt": step.get("prompt")} for step in steps]
    result = await gateway.generate(
        AiGenerationRequest(
            requester_user_id=student_id,
            student_id=student_id,
            service=AiService.ADAPTATION,
            prompt_name=PROMPT_NAME,
            variables={"steps": json.dumps(work, ensure_ascii=False)},
            max_output_tokens=1024,
            timeout_seconds=40,
            model=AiGatewaySettings().anthropic_sonnet_model,
            cache_prompt=False,
            json_output=True,
            images=(image,),
        )
    )
    if result.fallback_used:
        return PhotoRead("unreadable")
    return parse_read(result.text, step_ids)
