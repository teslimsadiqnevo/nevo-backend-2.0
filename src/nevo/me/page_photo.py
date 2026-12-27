"""Reading a page a /me learner photographed, to make a lesson from (S179).

The photo is held for one read and then gone, as a photo of paper working is
(ADR 0009): what is kept is the text Nevo read, which goes on to become a
lesson exactly as a file's text does. A photo with a real person in it is not
read at all.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Literal
from uuid import UUID

PROMPT_NAME = "lesson_page_photo.default"

#: Heroku ends a request at 30 seconds; the model's share is the shorter one,
#: so a slow one is recorded as a failed call first.
READ_SECONDS = 26
MODEL_SECONDS = 24
MAX_TOKENS = 3000

Refusal = Literal["person_in_photo", "photo_unreadable", "photo_not_used"]


class PageNotRead(Exception):
    """Something about this photo: another one, or pasting the text, is the way on."""

    def __init__(self, code: Refusal) -> None:
        super().__init__(code)
        self.code = code


class PageReaderUnavailable(Exception):
    """Nevo failed, not the photo. The same photo can be sent again."""


def parse_page(text: str) -> str:
    start, end = text.find("{"), text.rfind("}")
    try:
        # strict=False: a page has line breaks, and a model may leave one raw.
        payload = json.loads(text[start : end + 1], strict=False)
    except ValueError as error:
        raise PageReaderUnavailable from error
    if not isinstance(payload, dict):
        raise PageReaderUnavailable
    if payload.get("person") is True:
        raise PageNotRead("person_in_photo")
    if payload.get("person") is not False or not isinstance(payload.get("readable"), bool):
        raise PageReaderUnavailable
    page = payload.get("text")
    if not payload["readable"] or not isinstance(page, str) or not page.strip():
        raise PageNotRead("photo_unreadable")
    return page.strip()


async def read_page(gateway: Any, *, learner_id: UUID, image: Any, subject: str | None) -> str:
    from nevo.ai_gateway.config import AiGatewaySettings
    from nevo.ai_gateway.errors import AiGatewayError
    from nevo.ai_gateway.safety import SafetyBlocked
    from nevo.domain.ai_gateway.entities import AiGenerationRequest
    from nevo.domain.ai_gateway.vocabulary import AiService

    request = AiGenerationRequest(
        requester_user_id=learner_id,
        student_id=learner_id,
        service=AiService.ADAPTATION,
        prompt_name=PROMPT_NAME,
        variables={"subject": subject or "not said"},
        max_output_tokens=MAX_TOKENS,
        timeout_seconds=MODEL_SECONDS,
        model=AiGatewaySettings().anthropic_sonnet_model,
        cache_prompt=False,
        json_output=True,
        images=(image,),
    )
    try:
        async with asyncio.timeout(READ_SECONDS):
            result = await gateway.generate(request)
    except SafetyBlocked as error:
        raise PageNotRead("photo_not_used") from error
    except (TimeoutError, AiGatewayError) as error:
        raise PageReaderUnavailable from error
    if result.fallback_used:
        raise PageReaderUnavailable
    return parse_page(result.text)
