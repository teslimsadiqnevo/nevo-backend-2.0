"""More support and Fewer steps on a /me learner's own calculation (ME-K35).

The player draws More support from a step's conceptExplanation and Fewer
steps from its miniSteps. Only a teacher wrote those (PUT .../support, in
lesson review), so a learner's own lesson never had them. As a /me lesson
is prepared, they are now written from the section's own text, one model
call per calculation section.

Approved the way ME-K24 approves a /me lesson's other versions: by the
safety check, with the learner recorded as approver. The text is written
through the gateway, whose screen checks what the model returns, and a
section the screen held gets nothing. Every mini-step is validated against
the same model a teacher's write is (CalculationMiniStep), so one the
player could not mark is dropped rather than shown. A step that already has
support keeps it.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.content_parsing.standard_form import read

logger = logging.getLogger(__name__)

PROMPT_NAME = "calculation_support.default"

#: At most this many mini-steps for one step, as a teacher's write allows.
MAX_MINI_STEPS = 8


def _steps(variant: Any) -> list[Any]:
    steps = variant.get("steps") if isinstance(variant, dict) else None
    return list(steps) if isinstance(steps, list) else []


def _lacks_support(step: dict[str, Any]) -> bool:
    return not step.get("conceptExplanation") and not step.get("miniSteps")


async def add_calculation_support(
    sessions: async_sessionmaker[AsyncSession], gateway: Any, lesson_id: UUID, actor_id: UUID
) -> int:
    """Write and approve support for a /me lesson's calculation steps; how many."""

    from nevo.db.models.content import Lesson, LessonSegment

    async with sessions() as session:
        lesson = await session.get(Lesson, lesson_id)
        if lesson is None or lesson.school_id is not None:
            return 0  # in a school, a teacher writes and approves support
        segments = [
            segment
            for segment in await session.scalars(
                select(LessonSegment)
                .where(LessonSegment.lesson_id == lesson_id)
                .order_by(LessonSegment.sequence_order)
            )
            if "safety_hold" not in (segment.review_reasons or [])
            and isinstance(segment.calculation_variant, dict)
            and any(
                isinstance(step, dict) and step.get("stepId") and _lacks_support(step)
                for step in _steps(segment.calculation_variant)
            )
        ]
    written = 0
    for segment in segments:
        try:
            support = await _write(gateway, lesson, segment, actor_id)
        except Exception as error:  # optional: never the lesson's failure
            logger.warning("Calculation support skipped segment=%s: %s", segment.id, error)
            continue
        if support:
            written += await _store(sessions, segment.id, support, lesson.created_by_user_id)
    return written


async def _write(
    gateway: Any,
    lesson: Any,
    segment: Any,
    actor_id: UUID,
    wanted: set[str] | None = None,
) -> dict[str, Any]:
    """Support for the steps in ``wanted``, or for every step that has none."""

    from nevo.content_parsing.depth import _json_payload
    from nevo.domain.ai_gateway.entities import AiGenerationRequest
    from nevo.domain.ai_gateway.vocabulary import AiService
    from nevo.lesson_review.service import _lesson_safety_context

    steps = [
        {
            "stepId": str(step.get("stepId")),
            "prompt": step.get("prompt"),
            "answer": step.get("answer"),
            "hint": step.get("hint"),
        }
        for step in _steps(segment.calculation_variant)
        if isinstance(step, dict)
        and step.get("stepId")
        and _lacks_support(step)
        and (wanted is None or str(step["stepId"]) in wanted)
    ]
    result = await gateway.generate(
        AiGenerationRequest(
            requester_user_id=actor_id,
            lesson_safety_context=_lesson_safety_context(
                lesson, segment, review_status="generation_pending_review"
            ),
            service=AiService.LESSON_GENERATION,
            prompt_name=PROMPT_NAME,
            variables={
                "source_text": segment.body[:8000],
                "steps_json": json.dumps(steps, ensure_ascii=False),
            },
            max_output_tokens=4096,
            timeout_seconds=90,
            json_output=True,
        )
    )
    if result.fallback_used or result.stop_reason == "max_tokens":
        raise ValueError("Calculation support unavailable")
    return clean_support(_json_payload(result.text), {str(item["stepId"]) for item in steps})


def clean_support(payload: dict[str, Any], step_ids: set[str]) -> dict[str, dict[str, Any]]:
    """Only offered steps, and only mini-steps the player can mark."""

    from pydantic import ValidationError

    from nevo.api.lesson_contracts import CalculationMiniStep

    cleaned: dict[str, dict[str, Any]] = {}
    for row in payload.get("steps") or []:
        if not isinstance(row, dict) or str(row.get("stepId")) not in step_ids:
            continue
        explanation = str(row.get("conceptExplanation") or "").strip()
        explanation = explanation if 12 <= len(explanation) <= 1000 else ""
        minis: list[dict[str, Any]] = []
        for index, raw in enumerate(row.get("miniSteps") or []):
            if not isinstance(raw, dict) or len(minis) >= MAX_MINI_STEPS:
                continue
            try:
                mini = CalculationMiniStep.model_validate(
                    {**raw, "id": str(raw.get("id") or f"mini-{index + 1}")}
                )
            except ValidationError:
                continue
            if mini.input != "choice" and read(mini.answer) is not None:
                continue  # standard form cannot be typed on the number pad
            minis.append(mini.model_dump(by_alias=True, exclude_none=True))
        if len({mini["id"] for mini in minis}) != len(minis):
            minis = []
        if explanation or minis:
            cleaned[str(row["stepId"])] = {
                **({"conceptExplanation": explanation} if explanation else {}),
                **({"miniSteps": minis} if minis else {}),
            }
    return cleaned


async def _store(
    sessions: async_sessionmaker[AsyncSession],
    segment_id: UUID,
    support: dict[str, dict[str, Any]],
    learner_id: UUID,
) -> int:
    from nevo.db.models.content import LessonSegment

    now = datetime.now(UTC).isoformat()
    async with sessions.begin() as session:
        segment = await session.get(LessonSegment, segment_id, with_for_update=True)
        if segment is None or not isinstance(segment.calculation_variant, dict):
            return 0
        written = 0
        steps = []
        for raw in _steps(segment.calculation_variant):
            step = dict(raw) if isinstance(raw, dict) else raw
            found = support.get(str(step.get("stepId"))) if isinstance(step, dict) else None
            if found and _lacks_support(step):
                step.update(found)
                step["supportReviewStatus"] = "approved"
                step["supportApprovedBy"] = str(learner_id)
                step["supportApprovedAt"] = now
                step["supportAuthoredBy"] = "nevo"
                written += 1
            steps.append(step)
        if written:
            segment.calculation_variant = {**segment.calculation_variant, "steps": steps}
    return written
