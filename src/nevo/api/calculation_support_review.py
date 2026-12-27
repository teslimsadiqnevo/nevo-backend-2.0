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
nothing it could use, now or on an earlier call), already_supported,
already_proposed (written before and waiting for a teacher, so left as it
is, S164), unavailable (the call failed; ask again), or section_held (the
section is held by the safety check, so nothing was tried).
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter
from pydantic import Field
from sqlalchemy import select

from nevo.api.ai_gateway import AiGatewayDependency
from nevo.api.dependencies import DatabaseSession
from nevo.api.response_models import CamelResponse
from nevo.content_parsing import calculation_support
from nevo.db.models.account import User
from nevo.db.models.content import LessonSegment
from nevo.lesson_review.wiring import LessonForReview

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1", tags=["lesson review"])

Outcome = Literal[
    "written",
    "nothing_usable",
    "already_supported",
    "already_proposed",
    "unavailable",
    "section_held",
]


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
    #: S172: while status is approved. The name is null if the account is gone.
    approved_by_name: str | None = None
    approved_at: datetime | None = None


class CalculationSupportRead(CamelResponse):
    lesson_id: UUID
    steps: list[CalculationSupportStep]


class GeneratedStep(CamelResponse):
    segment_id: UUID
    step_id: str
    outcome: Outcome


class CalculationSupportGenerated(CalculationSupportRead):
    outcomes: list[GeneratedStep]


#: A step left as it is, by its status.
LEFT_ALONE: dict[str, Outcome] = {
    "proposed": "already_proposed",
    "nothing_usable": "nothing_usable",
}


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


async def _approvers(session: Any, segments: list[LessonSegment]) -> dict[str, str | None]:
    """The names behind supportApprovedBy, which a step keeps as an id."""

    ids = {
        str(step["supportApprovedBy"])
        for segment in segments
        for step in calculation_support._steps(segment.calculation_variant)
        if isinstance(step, dict) and step.get("supportApprovedBy")
    }
    if not ids:
        return {}
    users = await session.scalars(select(User).where(User.id.in_([UUID(item) for item in ids])))
    return {
        str(user.id): " ".join(p for p in (user.first_name, user.last_name) if p) or None
        for user in users
    }


async def _read(
    session: Any, lesson_id: UUID, segments: list[LessonSegment]
) -> CalculationSupportRead:
    names = await _approvers(session, segments)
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
                    approved_by_name=names.get(str(step.get("supportApprovedBy")))
                    if status == "approved"
                    else None,
                    approved_at=step.get("supportApprovedAt") if status == "approved" else None,
                )
            )
    return CalculationSupportRead(lesson_id=lesson_id, steps=steps)


@router.get("/lessons/{lesson_id}/calculation-support", response_model=CalculationSupportRead)
async def read_calculation_support(
    lesson_id: UUID, lesson_actor: LessonForReview, session: DatabaseSession
) -> CalculationSupportRead:
    lesson, _ = lesson_actor
    return await _read(session, lesson.id, await _segments(session, lesson.id))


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
    """Write support, as a proposal, for each calculation step not yet tried.

    A step with a proposal waiting, or one Nevo found nothing usable for, is
    left as it is (S164): writing it again would replace what a teacher may be
    reading.
    """

    lesson, actor = lesson_actor
    outcomes: list[GeneratedStep] = []
    for segment in await _segments(session, lesson.id):
        steps = [
            step
            for step in calculation_support._steps(segment.calculation_variant)
            if isinstance(step, dict) and step.get("stepId")
        ]
        wanted = [
            step
            for step in steps
            if calculation_support._lacks_support(step) and _status(step) == "none"
        ]
        for step in steps:
            if step not in wanted:
                outcomes.append(
                    GeneratedStep(
                        segment_id=segment.id,
                        step_id=str(step["stepId"]),
                        outcome=LEFT_ALONE.get(_status(step), "already_supported"),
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
            support = await calculation_support._write(
                gateway, lesson, segment, actor.id, {str(step["stepId"]) for step in wanted}
            )
        except Exception as error:
            # Not marked on the step: a marked step is never tried again.
            logger.warning("Calculation support not written segment=%s: %s", segment.id, error)
            outcomes.extend(
                GeneratedStep(
                    segment_id=segment.id, step_id=str(s["stepId"]), outcome="unavailable"
                )
                for s in wanted
            )
            continue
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
    read = await _read(session, lesson.id, await _segments(session, lesson.id))
    return CalculationSupportGenerated(lesson_id=lesson.id, steps=read.steps, outcomes=outcomes)
