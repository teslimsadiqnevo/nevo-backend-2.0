"""S152: remove, merge or split a section of a lesson already in the library.

The rules, the same for all three:

- Refused while the lesson is assigned (409 lesson_structure_in_use), as any
  structure change already is, and when a section changed has a child's
  paper work on it (409 section_has_learner_work).
- A calculation section can be removed but not merged or split (409
  calculation_section_cannot_change): its steps are worked against its text.
- What a changed section carried is kept, never rewritten: a merge keeps
  both sections' checks and key points on the merged section; a split keeps
  them on the first part. The pictures, narration and interactive version no
  longer match the text, so they are cleared and made again.
- The changed section is marked for review, its key points go back to
  "unsure", and every review sign-off on the lesson lapses, so Assign waits
  for a fresh look - as a change to a check's answer does today.
"""

from __future__ import annotations

import re
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.api.auth import PrincipalDependency
from nevo.api.dependencies import DatabaseSession
from nevo.api.product_common import require_school_actor
from nevo.api.response_models import CamelResponse
from nevo.content_parsing.chunks import reading_chunks
from nevo.db.models.content import Lesson, LessonKeyPoint, LessonSegment
from nevo.db.models.frontend_support import LessonAssignment
from nevo.db.models.paper_work import PaperWorkEvidence
from nevo.db.models.product import LessonModule
from nevo.domain.accounts.vocabulary import UserRole
from nevo.domain.intelligence.vocabulary import KeyPointReviewState, LessonContentType

router = APIRouter(prefix="/api/v1", tags=["learning product"])

SIGNOFF_KINDS = ("key_points", "rewrites", "guided_steps", "checks", "calculation_parts")
PARAGRAPHS = re.compile(r"\n\s*\n")

SEGMENT_EDIT_RESPONSES: dict[int | str, dict[str, object]] = {
    404: {"description": "lesson_not_found or section_not_found"},
    409: {
        "description": "lesson_structure_in_use, section_has_learner_work, "
        "calculation_section_cannot_change, or last_section (a lesson keeps one)"
    },
    422: {"description": "no_next_section (merge) or split_point_out_of_range (split)"},
}


class SegmentSplit(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    #: How many paragraphs stay in the first part (1 or more). Paragraphs are
    #: the body's blank-line breaks.
    after_paragraph: int = Field(alias="afterParagraph", ge=1)
    #: The new second part's title; omitted keeps the section's own title.
    title: str | None = Field(default=None, max_length=255)


class SegmentEditResponse(CamelResponse):
    lesson_id: UUID
    #: The lesson's sections after the change, in order.
    segment_ids: list[UUID]
    #: The section that changed (merged or first part); null on a removal.
    changed_segment_id: UUID | None = None
    #: The new second part of a split; null otherwise.
    new_segment_id: UUID | None = None
    #: Always true: the change lapsed the lesson's review sign-offs.
    review_required: bool = True


async def _lesson_for_edit(
    session: AsyncSession, principal: PrincipalDependency, lesson_id: UUID
) -> tuple[Lesson, list[LessonSegment]]:
    actor = await require_school_actor(
        session, principal, roles={UserRole.TEACHER, UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN}
    )
    lesson = await session.get(Lesson, lesson_id, with_for_update=True)
    if lesson is None or lesson.school_id != actor.school_id:
        raise HTTPException(404, detail={"code": "lesson_not_found"})
    if await session.scalar(
        select(LessonAssignment.id)
        .where(LessonAssignment.lesson_id == lesson_id, LessonAssignment.status != "cancelled")
        .limit(1)
    ):
        raise HTTPException(409, detail={"code": "lesson_structure_in_use"})
    segments = list(
        await session.scalars(
            select(LessonSegment)
            .where(LessonSegment.lesson_id == lesson_id)
            .order_by(LessonSegment.sequence_order)
            .with_for_update()
        )
    )
    return lesson, segments


def _find(segments: list[LessonSegment], segment_id: UUID) -> int:
    for index, segment in enumerate(segments):
        if segment.id == segment_id:
            return index
    raise HTTPException(404, detail={"code": "section_not_found"})


async def _refuse_learner_work(session: AsyncSession, *segments: LessonSegment) -> None:
    if await session.scalar(
        select(PaperWorkEvidence.id)
        .where(PaperWorkEvidence.segment_id.in_([item.id for item in segments]))
        .limit(1)
    ):
        raise HTTPException(
            409,
            detail={
                "code": "section_has_learner_work",
                "message": "This section has children's work on it, so it can't change.",
            },
        )


def _refuse_calculation(*segments: LessonSegment) -> None:
    if any(
        item.calculation_variant or item.content_type is LessonContentType.CALCULATION
        for item in segments
    ):
        raise HTTPException(
            409,
            detail={
                "code": "calculation_section_cannot_change",
                "message": "A worked calculation can be removed, but not merged or split.",
            },
        )


def _rewritten(segment: LessonSegment, body: str) -> None:
    """The section's text changed: what was made from the old text goes."""

    segment.body = body
    segment.text_variant = {**(segment.text_variant or {}), "body": body}
    segment.reading_chunks = reading_chunks(segment.segment_key, body)
    segment.visual_variant = None
    segment.audio_variant = None
    segment.interactive_variant = None
    segment.depth_variants = None
    segment.available_modalities = ["text"]
    segment.needs_review = True
    segment.review_reasons = list(
        dict.fromkeys([*(segment.review_reasons or []), "structure_changed"])
    )


async def _lapse_review(session: AsyncSession, lesson_id: UUID, *changed: UUID) -> None:
    from nevo.api.lesson_review import _invalidate_signoffs

    await session.execute(
        update(LessonKeyPoint)
        .where(
            LessonKeyPoint.segment_id.in_(changed),
            LessonKeyPoint.review_state != KeyPointReviewState.REMOVED,
        )
        .values(review_state=KeyPointReviewState.UNSURE, resolved_at=None, resolved_by=None)
    )
    for kind in SIGNOFF_KINDS:
        await _invalidate_signoffs(session, lesson_id, kind)


async def _renumber(session: AsyncSession, lesson_id: UUID, ordered: list[LessonSegment]) -> None:
    """Sequence 1..n, through a gap so the unique index never sees a clash."""

    offset = max((item.sequence_order for item in ordered), default=0) + len(ordered) + 1
    for index, segment in enumerate(ordered, 1):
        segment.sequence_order = offset + index
    await session.flush()
    for index, segment in enumerate(ordered, 1):
        segment.sequence_order = index
    await session.flush()
    modules = list(
        await session.scalars(select(LessonModule).where(LessonModule.lesson_id == lesson_id))
    )
    for module in modules:
        keys = [item.segment_key for item in ordered if item.module_id == module.id]
        if keys:
            module.segment_ids = keys
        else:
            await session.delete(module)
    await session.flush()


def _response(
    lesson_id: UUID,
    ordered: list[LessonSegment],
    changed: UUID | None = None,
    new: UUID | None = None,
) -> SegmentEditResponse:
    return SegmentEditResponse(
        lesson_id=lesson_id,
        segment_ids=[item.id for item in ordered],
        changed_segment_id=changed,
        new_segment_id=new,
    )


@router.delete(
    "/lessons/{lesson_id}/segments/{segment_id}",
    response_model=SegmentEditResponse,
    responses=SEGMENT_EDIT_RESPONSES,
)
async def remove_segment(
    lesson_id: UUID,
    segment_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> SegmentEditResponse:
    lesson, segments = await _lesson_for_edit(session, principal, lesson_id)
    index = _find(segments, segment_id)
    if len(segments) == 1:
        raise HTTPException(409, detail={"code": "last_section"})
    removed = segments[index]
    await _refuse_learner_work(session, removed)
    await session.execute(delete(LessonSegment).where(LessonSegment.id == removed.id))
    await session.flush()
    ordered = segments[:index] + segments[index + 1 :]
    await _renumber(session, lesson.id, ordered)
    await _lapse_review(session, lesson.id)
    await session.commit()
    return _response(lesson.id, ordered)


@router.post(
    "/lessons/{lesson_id}/segments/{segment_id}/merge-next",
    response_model=SegmentEditResponse,
    responses=SEGMENT_EDIT_RESPONSES,
)
async def merge_with_next(
    lesson_id: UUID,
    segment_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> SegmentEditResponse:
    """The section and the one after it become one, under the first's title."""

    lesson, segments = await _lesson_for_edit(session, principal, lesson_id)
    index = _find(segments, segment_id)
    if index + 1 >= len(segments):
        raise HTTPException(422, detail={"code": "no_next_section"})
    first, second = segments[index], segments[index + 1]
    _refuse_calculation(first, second)
    await _refuse_learner_work(session, first, second)
    first.comprehension_checkpoints = [
        *(first.comprehension_checkpoints or []),
        *(second.comprehension_checkpoints or []),
    ]
    first.estimated_minutes = (first.estimated_minutes or 0) + (second.estimated_minutes or 0)
    _rewritten(first, f"{first.body.rstrip()}\n\n{second.body.lstrip()}")
    await session.execute(
        update(LessonKeyPoint)
        .where(LessonKeyPoint.segment_id == second.id)
        .values(segment_id=first.id)
    )
    await session.execute(delete(LessonSegment).where(LessonSegment.id == second.id))
    await session.flush()
    ordered = segments[: index + 1] + segments[index + 2 :]
    await _renumber(session, lesson.id, ordered)
    await _lapse_review(session, lesson.id, first.id)
    await session.commit()
    return _response(lesson.id, ordered, changed=first.id)


@router.post(
    "/lessons/{lesson_id}/segments/{segment_id}/split",
    response_model=SegmentEditResponse,
    responses=SEGMENT_EDIT_RESPONSES,
)
async def split_segment(
    lesson_id: UUID,
    segment_id: UUID,
    payload: SegmentSplit,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> SegmentEditResponse:
    """One section becomes two at a paragraph break. The first part keeps the
    checks and key points; the second starts with none."""

    lesson, segments = await _lesson_for_edit(session, principal, lesson_id)
    index = _find(segments, segment_id)
    segment = segments[index]
    _refuse_calculation(segment)
    await _refuse_learner_work(session, segment)
    paragraphs = [item.strip() for item in PARAGRAPHS.split(segment.body) if item.strip()]
    if not 1 <= payload.after_paragraph < len(paragraphs):
        raise HTTPException(
            422,
            detail={
                "code": "split_point_out_of_range",
                "paragraphs": len(paragraphs),
            },
        )
    first_body = "\n\n".join(paragraphs[: payload.after_paragraph])
    second_body = "\n\n".join(paragraphs[payload.after_paragraph :])
    minutes = segment.estimated_minutes or 0
    _rewritten(segment, first_body)
    new = LessonSegment(
        id=uuid4(),
        lesson_id=segment.lesson_id,
        parse_run_id=segment.parse_run_id,
        segment_key=f"{segment.segment_key}-split-{uuid4().hex[:6]}",
        module_id=segment.module_id,
        content_type=segment.content_type,
        sequence_order=max(item.sequence_order for item in segments) + 1,
        concept_id=segment.concept_id,
        title=(payload.title.strip() if payload.title and payload.title.strip() else segment.title),
        body=second_body,
        reading_chunks=[],
        available_modalities=["text"],
        comprehension_checkpoints=[],
        estimated_minutes=max(1, minutes // 2) if minutes else 0,
        needs_review=True,
        review_reasons=["structure_changed"],
    )
    session.add(new)
    _rewritten(new, second_body)
    await session.flush()
    ordered = [*segments[: index + 1], new, *segments[index + 1 :]]
    await _renumber(session, lesson.id, ordered)
    await _lapse_review(session, lesson.id, segment.id, new.id)
    await session.commit()
    return _response(lesson.id, ordered, changed=segment.id, new=new.id)
