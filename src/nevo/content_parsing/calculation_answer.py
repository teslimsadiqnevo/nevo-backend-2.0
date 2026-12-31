"""Ask once more for a calculation's overall answer, rather than lose its steps (S220).

The model is told to give every calculation its overall answer and often does
not. Validation then refused the whole variant, so a learner read the sum as
plain text although every step had passed. The last step's typed number is
used where there is one (final_answer in service.py). This is for the rest:
one short call per part of the source, for all of that part's calculations
together, and only when one needs it. It never fails an upload: with no usable
reply the calculation is shown as text, as before.
"""

from __future__ import annotations

import json
import logging
from typing import Any
from uuid import UUID

logger = logging.getLogger(__name__)

PROMPT_NAME = "calculation_answer.default"
MISSING = "calculation_variant_missing_answer"
MAX_ANSWER_CHARACTERS = 80
TIMEOUT_SECONDS = 30


def without_answer(candidate: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The sections whose steps are sound and whose overall answer is missing."""

    from nevo.content_parsing.service import _validated_calculation_variant

    sections = candidate.get("segments")
    found: dict[str, dict[str, Any]] = {}
    for index, section in enumerate(sections if isinstance(sections, list) else []):
        variant = section.get("calculation_variant") if isinstance(section, dict) else None
        if isinstance(variant, dict) and _validated_calculation_variant(variant)[1] == MISSING:
            found[f"calculation-{index + 1}"] = section
    return found


async def add_missing_answers(
    candidate: dict[str, Any],
    *,
    gateway: Any,
    requester_user_id: UUID,
    lesson_safety_context: Any = None,
) -> int:
    """Fill the missing answers in place; how many model calls it took."""

    missing = without_answer(candidate)
    if not missing:
        return 0
    from nevo.content_parsing.service import _json_payload
    from nevo.domain.ai_gateway.entities import AiGenerationRequest
    from nevo.domain.ai_gateway.vocabulary import AiService

    try:
        result = await gateway.generate(
            AiGenerationRequest(
                requester_user_id=requester_user_id,
                lesson_safety_context=lesson_safety_context,
                service=AiService.LESSON_GENERATION,
                prompt_name=PROMPT_NAME,
                variables={
                    "calculations_json": json.dumps(
                        [
                            {
                                "id": key,
                                "problem": section.get("body") or section.get("title"),
                                "fullEquation": section["calculation_variant"].get("fullEquation"),
                                "steps": [
                                    {name: step.get(name) for name in ("prompt", "answer", "unit")}
                                    for step in section["calculation_variant"]["steps"]
                                ],
                            }
                            for key, section in missing.items()
                        ],
                        ensure_ascii=False,
                    )
                },
                json_output=True,
                max_output_tokens=1024,
                timeout_seconds=TIMEOUT_SECONDS,
            )
        )
        if result.fallback_used:
            raise ValueError("no real model response")
        rows = _json_payload(result.text).get("answers")
        for row in rows if isinstance(rows, list) else []:
            section = missing.get(str(row.get("id"))) if isinstance(row, dict) else None
            if section is None:
                continue
            answer = row.get("answer")
            if isinstance(answer, bool) or not isinstance(answer, str | int | float):
                continue
            if 0 < len(str(answer).strip()) <= MAX_ANSWER_CHARACTERS:
                section["calculation_variant"]["answer"] = answer
    except Exception as error:  # optional: the calculation falls back to its text
        logger.warning("Calculation answers not completed: %s", type(error).__name__)
    return 1
