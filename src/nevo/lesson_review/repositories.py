"""Persistence for the lesson review screen: every query lesson_review runs.

Pulled out of ``nevo.api.lesson_review`` so the router and its service layer
stop touching SQLAlchemy and ``nevo.db.models`` directly. Nothing here
decides anything; each function is the same query that used to sit inline,
given a name.
"""

from collections import defaultdict
from collections.abc import Collection
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.db.models.account import StudentClassEnrollment, User
from nevo.db.models.ai_gateway import AiGatewayCall
from nevo.db.models.content import Lesson, LessonKeyPoint, LessonSegment
from nevo.db.models.frontend_support import Concept, LessonAssignment
from nevo.db.models.lesson_signoff import LessonReviewSignoff
from nevo.domain.intelligence.vocabulary import KeyPointReviewState


async def get_lesson(
    session: AsyncSession, lesson_id: UUID, *, for_update: bool = False
) -> Lesson | None:
    return await session.get(Lesson, lesson_id, with_for_update=for_update)


async def get_segment(
    session: AsyncSession, segment_id: UUID, *, for_update: bool = False
) -> LessonSegment | None:
    return await session.get(LessonSegment, segment_id, with_for_update=for_update)


async def get_segment_in_lesson(
    session: AsyncSession, lesson_id: UUID, segment_id: UUID, *, for_update: bool = False
) -> LessonSegment | None:
    """The segment, only if it belongs to this lesson (used where the id alone isn't checked)."""

    query = select(LessonSegment).where(
        LessonSegment.id == segment_id,
        LessonSegment.lesson_id == lesson_id,
    )
    if for_update:
        query = query.with_for_update()
    return await session.scalar(query)


async def list_segments(
    session: AsyncSession, lesson_id: UUID, *, for_update: bool = False
) -> list[LessonSegment]:
    query = (
        select(LessonSegment)
        .where(LessonSegment.lesson_id == lesson_id)
        .order_by(LessonSegment.sequence_order, LessonSegment.id)
    )
    if for_update:
        query = query.with_for_update()
    return list(await session.scalars(query))


async def list_segments_by_concept(
    session: AsyncSession, lesson_id: UUID, concept_id: UUID
) -> list[LessonSegment]:
    return list(
        await session.scalars(
            select(LessonSegment)
            .where(LessonSegment.lesson_id == lesson_id, LessonSegment.concept_id == concept_id)
            .order_by(LessonSegment.sequence_order)
        )
    )


async def get_key_point(session: AsyncSession, key_point_id: UUID) -> LessonKeyPoint | None:
    return await session.get(LessonKeyPoint, key_point_id)


async def list_key_point_rows(
    session: AsyncSession, lesson_id: UUID
) -> list[tuple[LessonKeyPoint, str | None]]:
    rows = await session.execute(
        select(LessonKeyPoint, LessonSegment.title)
        .join(LessonSegment, LessonSegment.id == LessonKeyPoint.segment_id)
        .where(LessonKeyPoint.lesson_id == lesson_id)
        .order_by(LessonSegment.sequence_order, LessonKeyPoint.position)
    )
    return [(point, title) for point, title in rows.all()]


async def list_key_points_for_segment(
    session: AsyncSession, segment_id: UUID, *, ordered: bool = False
) -> list[LessonKeyPoint]:
    query = select(LessonKeyPoint).where(LessonKeyPoint.segment_id == segment_id)
    if ordered:
        query = query.order_by(LessonKeyPoint.position)
    return list(await session.scalars(query))


async def create_key_point(session: AsyncSession, **fields: Any) -> LessonKeyPoint:
    point = LessonKeyPoint(**fields)
    session.add(point)
    return point


async def get_concept(session: AsyncSession, concept_id: UUID) -> Concept | None:
    return await session.get(Concept, concept_id)


async def list_concepts_for_lesson(session: AsyncSession, lesson_id: UUID) -> list[Concept]:
    return list(await session.scalars(select(Concept).where(Concept.lesson_id == lesson_id)))


async def get_ai_gateway_call(session: AsyncSession, call_id: UUID) -> AiGatewayCall | None:
    return await session.get(AiGatewayCall, call_id)


async def get_user(session: AsyncSession, user_id: UUID) -> User | None:
    return await session.get(User, user_id)


async def latest_signoff(
    session: AsyncSession, lesson_id: UUID, kind: str, *, only_active: bool = True
) -> LessonReviewSignoff | None:
    """The most recent sign-off of this kind, optionally ignoring invalidated ones."""

    conditions = [LessonReviewSignoff.lesson_id == lesson_id, LessonReviewSignoff.kind == kind]
    if only_active:
        conditions.append(LessonReviewSignoff.invalidated_at.is_(None))
    return await session.scalar(
        select(LessonReviewSignoff)
        .where(*conditions)
        .order_by(LessonReviewSignoff.approved_at.desc(), LessonReviewSignoff.id.desc())
        .limit(1)
    )


async def list_signoffs(session: AsyncSession, lesson_id: UUID) -> list[LessonReviewSignoff]:
    """Every sign-off this lesson has, most recent first, whatever its kind."""

    return list(
        await session.scalars(
            select(LessonReviewSignoff)
            .where(LessonReviewSignoff.lesson_id == lesson_id)
            .order_by(LessonReviewSignoff.approved_at.desc(), LessonReviewSignoff.id.desc())
        )
    )


async def invalidate_signoffs(session: AsyncSession, lesson_id: UUID, kind: str) -> None:
    await session.execute(
        update(LessonReviewSignoff)
        .where(
            LessonReviewSignoff.lesson_id == lesson_id,
            LessonReviewSignoff.kind == kind,
            LessonReviewSignoff.invalidated_at.is_(None),
        )
        .values(invalidated_at=datetime.now(UTC))
    )


async def create_signoff(session: AsyncSession, **fields: Any) -> LessonReviewSignoff:
    record = LessonReviewSignoff(**fields)
    session.add(record)
    return record


async def class_practical_rows(
    session: AsyncSession, class_id: UUID, school_id: UUID
) -> list[tuple[Lesson, LessonSegment]]:
    """Every (lesson, section) of a class's open lessons, in lesson/section order."""

    children = select(StudentClassEnrollment.student_id).where(
        StudentClassEnrollment.class_id == class_id
    )
    lesson_ids = select(LessonAssignment.lesson_id).where(
        or_(LessonAssignment.class_id == class_id, LessonAssignment.student_id.in_(children)),
        LessonAssignment.status != "cancelled",
    )
    rows = await session.execute(
        select(Lesson, LessonSegment)
        .join(LessonSegment, LessonSegment.lesson_id == Lesson.id)
        .where(Lesson.id.in_(lesson_ids), Lesson.school_id == school_id)
        .order_by(Lesson.created_at, Lesson.id, LessonSegment.sequence_order)
    )
    return list(rows.all())


async def lessons_by_id(session: AsyncSession, lesson_ids: Collection[UUID]) -> dict[UUID, Lesson]:
    return {
        lesson.id: lesson
        for lesson in await session.scalars(select(Lesson).where(Lesson.id.in_(lesson_ids)))
    }


async def segments_by_lesson(
    session: AsyncSession, lesson_ids: Collection[UUID]
) -> defaultdict[UUID, list[LessonSegment]]:
    grouped: defaultdict[UUID, list[LessonSegment]] = defaultdict(list)
    for segment in await session.scalars(
        select(LessonSegment)
        .where(LessonSegment.lesson_id.in_(lesson_ids))
        .order_by(LessonSegment.lesson_id, LessonSegment.sequence_order, LessonSegment.id)
    ):
        grouped[segment.lesson_id].append(segment)
    return grouped


async def points_by_lesson(
    session: AsyncSession, lesson_ids: Collection[UUID]
) -> defaultdict[UUID, list[LessonKeyPoint]]:
    grouped: defaultdict[UUID, list[LessonKeyPoint]] = defaultdict(list)
    for point in await session.scalars(
        select(LessonKeyPoint)
        .join(LessonSegment, LessonSegment.id == LessonKeyPoint.segment_id)
        .where(LessonKeyPoint.lesson_id.in_(lesson_ids))
        .order_by(LessonKeyPoint.lesson_id, LessonSegment.sequence_order, LessonKeyPoint.position)
    ):
        grouped[point.lesson_id].append(point)
    return grouped


async def signoffs_by_lesson(
    session: AsyncSession, lesson_ids: Collection[UUID]
) -> defaultdict[UUID, dict[str, LessonReviewSignoff]]:
    """Every sign-off for a batch of lessons, grouped and kept to the latest per kind."""

    grouped: defaultdict[UUID, dict[str, LessonReviewSignoff]] = defaultdict(dict)
    for record in await session.scalars(
        select(LessonReviewSignoff)
        .where(LessonReviewSignoff.lesson_id.in_(lesson_ids))
        .order_by(
            LessonReviewSignoff.lesson_id,
            LessonReviewSignoff.approved_at.desc(),
            LessonReviewSignoff.id.desc(),
        )
    ):
        grouped[record.lesson_id].setdefault(record.kind, record)
    return grouped


async def count_outstanding_key_points(
    session: AsyncSession, lesson_ids: Collection[UUID]
) -> dict[UUID, int]:
    rows = await session.execute(
        select(LessonKeyPoint.lesson_id, func.count(LessonKeyPoint.id))
        .where(
            LessonKeyPoint.lesson_id.in_(lesson_ids),
            LessonKeyPoint.review_state == KeyPointReviewState.UNSURE,
        )
        .group_by(LessonKeyPoint.lesson_id)
    )
    counts: dict[UUID, int] = dict(rows.tuples().all())
    return counts
