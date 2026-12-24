"""Practice in the player, and a teacher's review of it (Lydia's breakdown, 23 Dec).

One read gives the learner's next item for every section that has one, chosen
from what they have already shown; one write marks an answer. A section with no
approved item is simply not in the list, so nothing is drawn for it.
"""

from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, Literal, cast
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.api.auth import PrincipalDependency
from nevo.api.casing import CAMEL_CONFIG
from nevo.api.consent import StudentLearningConsent
from nevo.api.dependencies import DatabaseSession
from nevo.api.response_models import CamelResponse
from nevo.content_parsing import practice
from nevo.db.models.content import LessonSegment
from nevo.db.models.practice import PracticeAttempt, PracticeItem
from nevo.db.models.product import LessonQuestionAttempt
from nevo.lesson_review.wiring import LessonForReview

router = APIRouter(prefix="/api/v1", tags=["learning product"])

Kind = Literal["execution", "scenario"]
ItemType = Literal["order", "sort", "choose", "complete", "number"]
#: order: part ids in order. choose: one part id. sort: part id to group id.
#: complete: gap number to part id. number: what they typed.
Answer = list[str] | dict[str, str] | str | int | float
#: Misses on one item before the answer is shown.
MISSES_BEFORE_REVEAL = 2


class PracticePart(CamelResponse):
    id: str
    text: str


class PracticeItemRead(CamelResponse):
    """One item, without its answer."""

    item_id: UUID
    segment_id: UUID
    kind: Kind
    type: ItemType
    prompt: str
    #: Already shuffled, the same way each time for this learner.
    parts: list[PracticePart] = Field(default_factory=list)
    #: sort only.
    groups: list[PracticePart] = Field(default_factory=list)
    #: complete only: [[1]], [[2]], [[3]] mark the gaps.
    sentence: str | None = None
    #: number only: drawn beside the box, not typed.
    unit: str | None = None
    #: They have got this one right before.
    done: bool = False


class LessonPracticeRead(CamelResponse):
    """A section missing from the list has no Practice: draw nothing for it."""

    lesson_id: UUID
    items: list[PracticeItemRead]


class PracticeAnswerWrite(BaseModel):
    model_config = CAMEL_CONFIG
    client_attempt_id: UUID
    answer: Answer


class PracticeAnswerRead(CamelResponse):
    correct: bool
    #: Why the right answer is right. Null after a first miss, so they try again.
    explanation: str | None = None
    #: The right answer, in the shape answers are sent, once they have got it or
    #: missed twice.
    right_answer: Answer | None = None
    #: What this section offers now: often its scenario, once they can do it.
    next: PracticeItemRead | None = None


async def _live_items(
    session: AsyncSession, lesson_id: UUID, *, approved_only: bool
) -> list[PracticeItem]:
    """Items still true to the section they were written from, in lesson order."""
    rows = await session.execute(
        select(PracticeItem, LessonSegment.body, LessonSegment.review_reasons)
        .join(LessonSegment, LessonSegment.id == PracticeItem.segment_id)
        .where(PracticeItem.lesson_id == lesson_id, PracticeItem.status != "withdrawn")
        .order_by(LessonSegment.sequence_order, PracticeItem.kind)
    )
    return [
        item
        for item, body, reasons in rows
        if item.source_hash == practice.body_hash(body)
        and "safety_hold" not in (reasons or [])
        and (item.status == "approved" or not approved_only)
    ]


async def _offered(
    session: AsyncSession, student_id: UUID, items: Sequence[PracticeItem]
) -> list[PracticeItemRead]:
    if not items:
        return []
    done = set(
        await session.scalars(
            select(PracticeAttempt.item_id).where(
                PracticeAttempt.student_id == student_id,
                PracticeAttempt.item_id.in_([item.id for item in items]),
                PracticeAttempt.correct.is_(True),
            )
        )
    )
    segment_ids = {item.segment_id for item in items}
    # A check in the section got right at the first try shows it too.
    shown = set(
        await session.scalars(
            select(LessonQuestionAttempt.segment_id).where(
                LessonQuestionAttempt.student_id == student_id,
                LessonQuestionAttempt.segment_id.in_(segment_ids),
                LessonQuestionAttempt.attempt_number == 1,
                LessonQuestionAttempt.correct.is_(True),
            )
        )
    ) | {item.segment_id for item in items if item.id in done}
    by_segment: dict[UUID, dict[str, PracticeItem]] = {}
    for item in items:
        by_segment.setdefault(item.segment_id, {})[item.kind] = item
    offered = []
    for segment_id, kinds in by_segment.items():
        kind = practice.pick(list(kinds), can_do=segment_id in shown)
        if kind is not None:
            row = kinds[kind]
            offered.append(_read(row, student_id, done=row.id in done))
    return offered


def _read(row: PracticeItem, student_id: UUID, *, done: bool) -> PracticeItemRead:
    shown = practice.for_learner({**row.item, "kind": row.kind}, seed=f"{student_id}:{row.id}")
    return PracticeItemRead.model_validate(
        {"itemId": row.id, "segmentId": row.segment_id, "done": done, **shown}
    )


async def _learner(
    lesson_id: UUID, principal: PrincipalDependency, session: DatabaseSession
) -> UUID:
    from nevo.api.product_learning import _lesson_for_actor

    actor, _ = await _lesson_for_actor(lesson_id, principal, session)
    if actor.role.value != "student":
        raise HTTPException(403, detail={"code": "student_required"})
    return actor.id


@router.get("/students/me/lessons/{lesson_id}/practice", response_model=LessonPracticeRead)
async def my_lesson_practice(
    lesson_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    consent: StudentLearningConsent = None,
) -> LessonPracticeRead:
    """The learner's next Practice item for each section that has one."""
    del consent
    student_id = await _learner(lesson_id, principal, session)
    items = await _live_items(session, lesson_id, approved_only=True)
    return LessonPracticeRead(lesson_id=lesson_id, items=await _offered(session, student_id, items))


@router.post(
    "/students/me/lessons/{lesson_id}/practice/{item_id}/answer",
    response_model=PracticeAnswerRead,
)
async def answer_practice(
    lesson_id: UUID,
    item_id: UUID,
    payload: PracticeAnswerWrite,
    principal: PrincipalDependency,
    session: DatabaseSession,
    consent: StudentLearningConsent = None,
) -> PracticeAnswerRead:
    """Mark one answer. Sending the same clientAttemptId again changes nothing.

    Practice is not a check: it opens and closes nothing and moves no mastery.
    """
    del consent
    student_id = await _learner(lesson_id, principal, session)
    items = await _live_items(session, lesson_id, approved_only=True)
    row = next((item for item in items if item.id == item_id), None)
    if row is None:
        raise HTTPException(404, detail={"code": "practice_item_not_found"})
    if len(str(payload.answer)) > 2000:
        raise HTTPException(422, detail={"code": "practice_answer_too_long"})
    await session.execute(
        insert(PracticeAttempt)
        .values(
            student_id=student_id,
            item_id=row.id,
            client_attempt_id=payload.client_attempt_id,
            answer=payload.answer,
            correct=practice.is_right(row.item, payload.answer),
        )
        .on_conflict_do_nothing(constraint="uq_practice_attempts_client_attempt")
    )
    await session.commit()
    attempts = list(
        await session.scalars(
            select(PracticeAttempt).where(
                PracticeAttempt.student_id == student_id, PracticeAttempt.item_id == row.id
            )
        )
    )
    mine = next((a for a in attempts if a.client_attempt_id == payload.client_attempt_id), None)
    if mine is None:
        # That id was used on another item; it was not recorded as this answer.
        raise HTTPException(409, detail={"code": "practice_attempt_conflict"})
    reveal = mine.correct or sum(not a.correct for a in attempts) >= MISSES_BEFORE_REVEAL
    same_section = [item for item in items if item.segment_id == row.segment_id]
    following = next(iter(await _offered(session, student_id, same_section)), None)
    return PracticeAnswerRead(
        correct=mine.correct,
        explanation=str(row.item["explanation"]) if reveal else None,
        right_answer=cast(Answer, row.item["answer"]) if reveal else None,
        next=following,
    )


class PracticeReviewItem(CamelResponse):
    item_id: UUID
    segment_id: UUID
    kind: Kind
    type: ItemType
    status: Literal["pending_review", "approved"]
    prompt: str
    parts: list[PracticePart] = Field(default_factory=list)
    groups: list[PracticePart] = Field(default_factory=list)
    sentence: str | None = None
    unit: str | None = None
    answer: Answer
    explanation: str


class PracticeReviewRead(CamelResponse):
    lesson_id: UUID
    pending: int
    items: list[PracticeReviewItem]


class PracticeApproval(BaseModel):
    model_config = CAMEL_CONFIG
    #: The items the teacher was looking at. Anything written since stays pending.
    item_ids: list[UUID] = Field(min_length=1, max_length=500)


async def _review(session: AsyncSession, lesson_id: UUID) -> PracticeReviewRead:
    rows = await _live_items(session, lesson_id, approved_only=False)
    counts = Counter(row.status for row in rows)
    return PracticeReviewRead(
        lesson_id=lesson_id,
        pending=counts["pending_review"],
        items=[
            PracticeReviewItem.model_validate(
                {
                    "itemId": row.id,
                    "segmentId": row.segment_id,
                    "kind": row.kind,
                    "status": row.status,
                    **cast(dict[str, Any], row.item),
                }
            )
            for row in rows
        ],
    )


@router.get("/lessons/{lesson_id}/practice/review", response_model=PracticeReviewRead)
async def review_practice(
    lesson_id: UUID, lesson_actor: LessonForReview, session: DatabaseSession
) -> PracticeReviewRead:
    """Every item Nevo wrote for the lesson, with its answer, for its teacher."""
    del lesson_actor
    return await _review(session, lesson_id)


@router.post("/lessons/{lesson_id}/practice/approve", response_model=PracticeReviewRead)
async def approve_practice(
    lesson_id: UUID,
    payload: PracticeApproval,
    lesson_actor: LessonForReview,
    session: DatabaseSession,
) -> PracticeReviewRead:
    """Approve the items named. Learners get them from their next read."""
    _, actor = lesson_actor
    for row in await _live_items(session, lesson_id, approved_only=False):
        if row.id in payload.item_ids and row.status == "pending_review":
            row.status = "approved"
            row.reviewed_by = actor.id
            row.reviewed_at = datetime.now(UTC)
    await session.commit()
    return await _review(session, lesson_id)


@router.post("/lessons/{lesson_id}/practice/{item_id}/withdraw", response_model=PracticeReviewRead)
async def withdraw_practice(
    lesson_id: UUID,
    item_id: UUID,
    lesson_actor: LessonForReview,
    session: DatabaseSession,
) -> PracticeReviewRead:
    """Take one item away. It is not written again for the same text."""
    _, actor = lesson_actor
    row = await session.get(PracticeItem, item_id, with_for_update=True)
    if row is None or row.lesson_id != lesson_id:
        raise HTTPException(404, detail={"code": "practice_item_not_found"})
    if row.status != "withdrawn":
        row.status = "withdrawn"
        row.reviewed_by = actor.id
        row.reviewed_at = datetime.now(UTC)
        await session.commit()
    return await _review(session, lesson_id)
