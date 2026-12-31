"""What the repair worker proposes for a school's lesson, and the teacher's answer.

On /me a repair is applied as it is found. In a school it waits here: the
teacher reads what the section says now and what would replace it, then
approves or dismisses it, and can undo one they approved.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import Field
from sqlalchemy import select

from nevo.api.dependencies import DatabaseSession
from nevo.api.response_models import CamelResponse
from nevo.content_parsing import repair as repairs
from nevo.db.models.content import LessonSegment
from nevo.db.models.lesson_repair import LessonRepair
from nevo.lesson_review.wiring import LessonForReview

router = APIRouter(prefix="/api/v1", tags=["lesson review"])

RESPONSES: dict[int | str, dict[str, object]] = {
    404: {"description": "Lesson not found, or repair_not_found"},
    409: {
        "description": "repair_already_decided, repair_not_applied (undo), section_changed, "
        "section_has_learner_work, lesson_started or lesson_structure_in_use"
    },
}
MESSAGES = {
    "repair_already_decided": "This repair has already been answered.",
    "repair_not_applied": "This repair isn't in the lesson, so there is nothing to undo.",
    "section_changed": "This section has changed since, so it was left as it is.",
    "section_has_learner_work": "This section has children's work on it, so it can't change.",
    "lesson_started": "A child has started this lesson, so it can't change.",
    "lesson_structure_in_use": "This lesson is assigned, so it can't change.",
}


class RepairSection(CamelResponse):
    title: str | None
    body: str
    content_type: str
    #: The worked steps, as in the lesson read's calculationVariant.
    calculation_variant: dict[str, Any] | None = None
    comprehension_checkpoints: list[dict[str, Any]] = Field(default_factory=list)


class LessonRepairRead(CamelResponse):
    repair_id: UUID
    segment_id: UUID
    #: calculation_steps: a calculation gets its worked steps back.
    #: raw_text: text kept straight from the file becomes proper sections.
    kind: Literal["calculation_steps", "raw_text"]
    status: Literal["proposed", "repaired", "undone", "dismissed"]
    before: RepairSection
    #: One section for calculation_steps; one or more for raw_text.
    after: list[RepairSection]
    found_at: datetime
    decided_at: datetime | None


class LessonRepairsRead(CamelResponse):
    lesson_id: UUID
    repairs: list[LessonRepairRead]


def _section(columns: dict[str, Any]) -> RepairSection:
    return RepairSection(
        title=columns.get("title"),
        body=str(columns.get("body") or ""),
        content_type=str(columns.get("content_type") or ""),
        calculation_variant=columns.get("calculation_variant"),
        comprehension_checkpoints=columns.get("comprehension_checkpoints") or [],
    )


async def _read(session: Any, lesson_id: UUID) -> LessonRepairsRead:
    rows = await session.scalars(
        select(LessonRepair)
        # Through the section, which a confirmed upload can move to another lesson.
        .join(LessonSegment, LessonSegment.id == LessonRepair.segment_id)
        .where(
            LessonSegment.lesson_id == lesson_id,
            LessonRepair.status.in_(("proposed", "repaired", "undone", "dismissed")),
            LessonRepair.after.is_not(None),
        )
        .order_by(LessonSegment.sequence_order, LessonRepair.found_at)
    )
    return LessonRepairsRead(
        lesson_id=lesson_id,
        repairs=[
            LessonRepairRead(
                repair_id=row.id,
                segment_id=row.segment_id,
                kind=row.kind,
                status=row.status,
                before=_section(row.before or {}),
                after=[_section(item) for item in row.after or []],
                found_at=row.found_at,
                decided_at=row.decided_at,
            )
            for row in rows
        ],
    )


async def _repair(session: Any, lesson_id: UUID, repair_id: UUID) -> LessonRepair:
    row: LessonRepair | None = await session.scalar(
        select(LessonRepair)
        .join(LessonSegment, LessonSegment.id == LessonRepair.segment_id)
        .where(LessonRepair.id == repair_id, LessonSegment.lesson_id == lesson_id)
        .with_for_update(of=LessonRepair)
    )
    if row is None or row.after is None:
        raise HTTPException(404, detail={"code": "repair_not_found"})
    return row


def conflict(code: str) -> HTTPException:
    return HTTPException(409, detail={"code": code, "message": MESSAGES[code]})


@router.get("/lessons/{lesson_id}/repairs", response_model=LessonRepairsRead, responses=RESPONSES)
async def read_lesson_repairs(
    lesson_id: UUID, reviewer: LessonForReview, session: DatabaseSession
) -> LessonRepairsRead:
    return await _read(session, lesson_id)


@router.post(
    "/lessons/{lesson_id}/repairs/{repair_id}/{action}",
    response_model=LessonRepairsRead,
    responses=RESPONSES,
)
async def decide_lesson_repair(
    lesson_id: UUID,
    repair_id: UUID,
    action: Literal["approve", "dismiss", "undo"],
    reviewer: LessonForReview,
    session: DatabaseSession,
) -> LessonRepairsRead:
    """Approve puts the repair in the lesson, and the review sign-offs it
    touches lapse. Dismiss leaves the section; Nevo does not propose it again.
    Undo puts back what an approved repair replaced."""

    _, actor = reviewer
    row = await _repair(session, lesson_id, repair_id)
    now = datetime.now(UTC)
    if action != "undo" and row.status != "proposed":
        raise conflict("repair_already_decided")
    try:
        if action == "approve":
            await repairs.apply(session, row, now=now)
        elif action == "undo":
            await repairs.undo(session, row, now=now)
        else:
            row.status = "dismissed"
    except repairs.RepairConflict as error:
        await session.rollback()
        raise conflict(str(error)) from error
    row.decided_by, row.decided_at = actor.id, now
    await session.commit()
    return await _read(session, lesson_id)
