from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import delete, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.assignments.errors import AssignmentNotFoundError
from nevo.db.models.account import User
from nevo.db.models.content import Lesson
from nevo.db.models.frontend_support import Concept, LessonAssignment
from nevo.db.models.mastery import StudentConceptScheduling
from nevo.domain.assignments.entities import (
    AssignmentCreateRequest,
    AssignmentCreateResult,
    AssignmentRecord,
    AssignmentUpdate,
)
from nevo.domain.intelligence.vocabulary import AssignmentStatus


class SqlAlchemyAssignmentRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def list_for_student(self, student_id: UUID) -> list[AssignmentRecord]:
        async with self._sessions() as session:
            query = (
                select(LessonAssignment, Lesson)
                .join(Lesson, Lesson.id == LessonAssignment.lesson_id)
                .where(
                    LessonAssignment.student_id == student_id,
                    or_(
                        LessonAssignment.available_from.is_(None),
                        LessonAssignment.available_from <= datetime.now(UTC),
                    ),
                )
                .order_by(LessonAssignment.assigned_at.desc())
            )
            rows = (await session.execute(query)).all()
            return await self._records(session, rows)

    async def list_for_school(
        self,
        school_id: UUID,
        *,
        student_id: UUID | None,
        class_id: UUID | None,
    ) -> list[AssignmentRecord]:
        async with self._sessions() as session:
            query = (
                select(LessonAssignment, Lesson)
                .join(Lesson, Lesson.id == LessonAssignment.lesson_id)
                .where(Lesson.school_id == school_id)
            )
            if student_id:
                query = query.where(LessonAssignment.student_id == student_id)
            if class_id:
                query = query.where(LessonAssignment.class_id == class_id)
            rows = (
                await session.execute(query.order_by(LessonAssignment.assigned_at.desc()))
            ).all()
            return await self._records(session, rows)

    async def _records(self, session: AsyncSession, rows) -> list[AssignmentRecord]:
        # One query for every assigning teacher on the page, not one per row.
        teacher_ids = {item.teacher_id for item, _ in rows}
        assigners = await _names_for(session, teacher_ids)
        return [
            AssignmentRecord(
                id=item.id,
                lesson=_lesson_summary(lesson),
                student_id=item.student_id,
                class_id=item.class_id,
                status=item.status,
                due_at=item.due_at,
                available_from=item.available_from,
                note=item.note,
                cancellation_reason=item.cancellation_reason,
                recall_withdrawn=item.recall_withdrawn,
                assigned_by_id=item.teacher_id,
                assigned_by_name=assigners.get(item.teacher_id),
                assigned_at=item.assigned_at,
            )
            for item, lesson in rows
        ]

    async def create(
        self,
        request: AssignmentCreateRequest,
        *,
        teacher_id: UUID,
    ) -> AssignmentCreateResult:
        rows = [
            {
                "lesson_id": lesson_id,
                "student_id": student_id,
                "teacher_id": teacher_id,
                "class_id": request.class_id,
                "assignment_type": "class" if request.class_id else "student",
                "due_at": request.due_at,
                "available_from": request.available_from,
                "note": request.note,
            }
            for lesson_id in request.lesson_ids
            for student_id in request.student_ids
        ]
        async with self._sessions.begin() as session:
            # Idempotent on (lesson, student, availableFrom): a client
            # retrying a partially failed fan-out re-sends rows that already
            # landed, and those must not become duplicates. Newly inserted
            # ids come back from the insert; the rest are read back, so the
            # caller always receives the full set of assignments its request
            # is responsible for.
            inserted = (
                await session.scalars(
                    insert(LessonAssignment)
                    .values(rows)
                    .on_conflict_do_nothing(
                        index_elements=["lesson_id", "student_id", "available_from"],
                    )
                    .returning(LessonAssignment.id)
                )
            ).all()
            existing = (
                await session.scalars(
                    select(LessonAssignment.id).where(
                        LessonAssignment.lesson_id.in_(request.lesson_ids),
                        LessonAssignment.student_id.in_(request.student_ids),
                        LessonAssignment.available_from.is_not_distinct_from(
                            request.available_from
                        ),
                    )
                )
            ).all()
        return AssignmentCreateResult(
            assignment_ids=tuple(existing),
            created_count=len(inserted),
            duplicate_count=len(existing) - len(inserted),
        )

    async def create_legacy(
        self,
        *,
        lesson_id: UUID,
        student_ids: list[UUID],
        teacher_id: UUID,
        class_id: UUID | None,
        due_at: datetime | None,
        available_from: datetime | None,
        note: str | None,
    ) -> list[UUID]:
        """The deprecated single-lesson POST /api/v1/lesson-assignments.

        Unlike `create`, this reports only the rows this call actually
        inserted - a retry does not get the ids of rows that already
        existed from an earlier call. Kept distinct from `create` rather
        than merged, since callers of the deprecated endpoint depend on
        that narrower count.
        """

        if not student_ids:
            return []
        async with self._sessions.begin() as session:
            inserted = (
                await session.scalars(
                    insert(LessonAssignment)
                    .values(
                        [
                            {
                                "lesson_id": lesson_id,
                                "student_id": student_id,
                                "teacher_id": teacher_id,
                                "class_id": class_id,
                                "assignment_type": "class" if class_id else "student",
                                "due_at": due_at,
                                "available_from": available_from,
                                "note": note,
                            }
                            for student_id in student_ids
                        ]
                    )
                    .on_conflict_do_nothing(
                        index_elements=["lesson_id", "student_id", "available_from"],
                    )
                    .returning(LessonAssignment.id)
                )
            ).all()
        return list(inserted)

    async def update(
        self,
        assignment_id: UUID,
        *,
        school_id: UUID,
        due_at: datetime | None,
        available_from: datetime | None,
        status: AssignmentStatus | None,
    ) -> AssignmentUpdate:
        async with self._sessions.begin() as session:
            record = await session.get(LessonAssignment, assignment_id)
            lesson = await session.get(Lesson, record.lesson_id) if record else None
            if record is None or lesson is None or lesson.school_id != school_id:
                raise AssignmentNotFoundError
            if due_at is not None:
                record.due_at = due_at
            if available_from is not None:
                record.available_from = available_from
            if status is not None:
                record.status = status
            await session.flush()
            return AssignmentUpdate(
                id=record.id,
                status=record.status,
                due_at=record.due_at,
                available_from=record.available_from,
            )

    async def cancel(
        self,
        assignment_id: UUID,
        *,
        school_id: UUID,
        reason: str,
    ) -> None:
        retraction = reason in {"wrong_content", "wrong_class", "assigned_in_error"}
        async with self._sessions.begin() as session:
            record = await session.get(LessonAssignment, assignment_id)
            lesson = await session.get(Lesson, record.lesson_id) if record else None
            if record is None or lesson is None or lesson.school_id != school_id:
                raise AssignmentNotFoundError
            record.status = AssignmentStatus.CANCELLED
            record.cancellation_reason = reason
            record.recall_withdrawn = retraction
            if retraction:
                concept_ids = select(Concept.id).where(Concept.lesson_id == record.lesson_id)
                await session.execute(
                    delete(StudentConceptScheduling).where(
                        StudentConceptScheduling.student_id == record.student_id,
                        StudentConceptScheduling.concept_id.in_(concept_ids),
                    )
                )


async def _names_for(session: AsyncSession, user_ids: set[UUID | None]) -> dict[UUID, str]:
    """Names for a page's worth of people, in one query.

    Returns nothing for an id it cannot resolve rather than a placeholder: a
    name that reaches a child attributed to a teacher has to be that
    teacher's, and "Nevo user" over a note from Mrs Adeyemi is worse than no
    name at all.
    """

    wanted = {user_id for user_id in user_ids if user_id is not None}
    if not wanted:
        return {}
    rows = await session.execute(
        select(User.id, User.first_name, User.last_name).where(User.id.in_(wanted))
    )
    named: dict[UUID, str] = {}
    for user_id, first_name, last_name in rows:
        name = " ".join(part for part in (first_name, last_name) if part).strip()
        if name:
            named[user_id] = name
    return named


def _lesson_summary(lesson: Lesson) -> dict[str, object]:
    """Mirrors `product_learning._lesson_summary`'s defaults-only output.

    Assignments always called that helper with no overrides, so this
    reproduces exactly that shape without this module depending on the
    router.
    """

    return {
        "id": str(lesson.id),
        "title": lesson.title,
        "description": lesson.description,
        "status": lesson.status.value,
        "sourceType": lesson.source_type.value,
        "segmentCount": lesson.segment_count,
        "reviewSegmentCount": lesson.review_segment_count,
        "subject": lesson.subject,
        "assignmentCount": 0,
        "classNames": [],
        "reviewComplete": False,
        "canAssign": False,
        "estimatedMinutes": lesson.estimated_minutes,
        "createdById": str(lesson.created_by_user_id) if lesson.created_by_user_id else None,
        "createdByName": None,
        "unapprovedSegmentCount": 0,
        "failureReason": lesson.failure_reason,
        "incidentId": lesson.incident_id,
        "createdAt": lesson.created_at,
    }
