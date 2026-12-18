"""S117: calculation support written from the lesson, for a teacher to review.

C24b's normal case is "written from the lesson, not yet reviewed", and its
"nothing usable" line is true only when Nevo tried. Since 8c67353 support was
teacher-written only. Now POST .../calculation-support/generate writes it for
each step that has none, one model call per calculation section, through the
gateway's screen and the same mini-step validation a teacher's write gets.

What it writes is a proposal, kept on the step apart from what children
see: a child's lesson never carries it. A teacher approves by saving it
(edited or not) with PUT .../calculation-steps/{step}/support, as today.
Each step says what happened: written, nothing_usable (Nevo tried and got
nothing it could use), already_supported, or section_held (the section is
held by the safety check, so nothing was tried).
"""

from __future__ import annotations

import logging
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter
from pydantic import Field
from sqlalchemy import select

from nevo.api.ai_gateway import AiGatewayDependency
from nevo.api.dependencies import DatabaseSession
from nevo.api.response_models import CamelResponse
from nevo.content_parsing import calculation_support
from nevo.db.models.content import LessonSegment
from nevo.lesson_review.wiring import LessonForReview

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1", tags=["lesson review"])

Outcome = Literal["written", "nothing_usable", "already_supported", "section_held"]


class ProposedSupport(CamelResponse):
    concept_explanation: str | None = None
    mini_steps: list[dict[str, Any]] = Field(default_factory=list)


class CalculationSupportStep(CamelResponse):
    segment_id: UUID
    segment_title: str | None
    step_id: str
    prompt: str
    #: approved: a teacher saved support. proposed: written from the lesson,
    #: not yet reviewed. nothing_usable: Nevo tried and found nothing.
    #: none: not tried yet.
    status: Literal["approved", "proposed", "nothing_usable", "none"]
    #: What Nevo wrote, while status is proposed.
    proposal: ProposedSupport | None = None


class CalculationSupportRead(CamelResponse):
    lesson_id: UUID
    steps: list[CalculationSupportStep]


class GeneratedStep(CamelResponse):
    segment_id: UUID
    step_id: str
    outcome: Outcome


class CalculationSupportGenerated(CalculationSupportRead):
    outcomes: list[GeneratedStep]


def _status(step: dict[str, Any]) -> str:
    if step.get("supportReviewStatus") == "approved" and not calculation_support._lacks_support(
        step
    ):
        return "approved"
    if step.get("proposedSupport"):
        return "proposed"
    if step.get("supportGeneration") == "nothing_usable":
        return "nothing_usable"
    return "none"


async def _segments(session: Any, lesson_id: UUID) -> list[LessonSegment]:
    return [
        segment
        for segment in await session.scalars(
            select(LessonSegment)
            .where(LessonSegment.lesson_id == lesson_id)
            .order_by(LessonSegment.sequence_order)
        )
        if isinstance(segment.calculation_variant, dict)
    ]


def _read(lesson_id: UUID, segments: list[LessonSegment]) -> CalculationSupportRead:
    steps = []
    for segment in segments:
        for step in calculation_support._steps(segment.calculation_variant):
            if not isinstance(step, dict) or not step.get("stepId"):
                continue
            status = _status(step)
            proposal = step.get("proposedSupport") if status == "proposed" else None
            steps.append(
                CalculationSupportStep(
                    segment_id=segment.id,
                    segment_title=segment.title,
                    step_id=str(step["stepId"]),
                    prompt=str(step.get("prompt") or ""),
                    status=status,  # type: ignore[arg-type]
                    proposal=ProposedSupport.model_validate(proposal) if proposal else None,
                )
            )
    return CalculationSupportRead(lesson_id=lesson_id, steps=steps)


@router.get("/lessons/{lesson_id}/calculation-support", response_model=CalculationSupportRead)
async def read_calculation_support(
    lesson_id: UUID, lesson_actor: LessonForReview, session: DatabaseSession
) -> CalculationSupportRead:
    lesson, _ = lesson_actor
    return _read(lesson.id, await _segments(session, lesson.id))


@router.post(
    "/lessons/{lesson_id}/calculation-support/generate",
    response_model=CalculationSupportGenerated,
)
async def generate_calculation_support(
    lesson_id: UUID,
    lesson_actor: LessonForReview,
    session: DatabaseSession,
    gateway: AiGatewayDependency,
) -> CalculationSupportGenerated:
    """Write support for every calculation step that has none, as a proposal."""

    lesson, actor = lesson_actor
    outcomes: list[GeneratedStep] = []
    for segment in await _segments(session, lesson.id):
        steps = [
            step
            for step in calculation_support._steps(segment.calculation_variant)
            if isinstance(step, dict) and step.get("stepId")
        ]
        wanted = [step for step in steps if calculation_support._lacks_support(step)]
        for step in steps:
            if step not in wanted:
                outcomes.append(
                    GeneratedStep(
                        segment_id=segment.id,
                        step_id=str(step["stepId"]),
                        outcome="already_supported",
                    )
                )
        if not wanted:
            continue
        if "safety_hold" in (segment.review_reasons or []):
            outcomes.extend(
                GeneratedStep(
                    segment_id=segment.id, step_id=str(s["stepId"]), outcome="section_held"
                )
                for s in wanted
            )
            continue
        try:
            support = await calculation_support._write(gateway, lesson, segment, actor.id)
        except Exception as error:  # a failed call is nothing usable, said so
            logger.warning("Calculation support not written segment=%s: %s", segment.id, error)
            support = {}
        updated = []
        for raw in calculation_support._steps(segment.calculation_variant):
            step = dict(raw) if isinstance(raw, dict) else raw
            if isinstance(step, dict) and step in wanted:
                found = support.get(str(step.get("stepId")))
                if found:
                    step["proposedSupport"] = found
                    step["supportGeneration"] = "written"
                else:
                    step.pop("proposedSupport", None)
                    step["supportGeneration"] = "nothing_usable"
                outcomes.append(
                    GeneratedStep(
                        segment_id=segment.id,
                        step_id=str(step["stepId"]),
                        outcome="written" if found else "nothing_usable",
                    )
                )
            updated.append(step)
        segment.calculation_variant = {**(segment.calculation_variant or {}), "steps": updated}
    await session.commit()
    read = _read(lesson.id, await _segments(session, lesson.id))
    return CalculationSupportGenerated(lesson_id=lesson.id, steps=read.steps, outcomes=outcomes)
