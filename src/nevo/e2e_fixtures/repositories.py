from uuid import UUID, uuid5, NAMESPACE_DNS

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.db.models.account import School, StudentClassEnrollment, User
from nevo.db.models.attention_flag import AttentionFlag, InterventionRecommendation
from nevo.db.models.content import Lesson, LessonSegment
from nevo.db.models.frontend_support import LessonAssignment, Message
from nevo.domain.e2e_fixtures.entities import E2eFixtureSnapshot
from nevo.domain.intelligence.vocabulary import AssignmentStatus, ContentParseStatus
from nevo.e2e_fixtures.errors import (
    E2eFixturesNoClassError,
    E2eFixturesNotAvailableError,
    E2eFixturesSeedMissingError,
)


def _fixture_id(name: str) -> UUID:
    return uuid5(NAMESPACE_DNS, f"nevo-e2e-write:{name}")


class SqlAlchemyE2eFixturesRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def write_fixtures(self, *, school_id: UUID, reset: bool) -> E2eFixtureSnapshot:
        async with self._sessions() as session:
            school = await session.get(School, school_id)
            if school is None or not school.name.casefold().startswith("e2e test academy"):
                raise E2eFixturesNotAvailableError
            student = await session.scalar(
                select(User).where(
                    User.school_id == school.id,
                    User.login_identifier == "NV-E2E000",
                )
            )
            if student is None:
                raise E2eFixturesSeedMissingError
            class_id = await session.scalar(
                select(StudentClassEnrollment.class_id)
                .where(StudentClassEnrollment.student_id == student.id)
                .order_by(StudentClassEnrollment.class_id)
            )
            if class_id is None:
                raise E2eFixturesNoClassError

            ids = {
                "assignment": _fixture_id("assignment:cancel"),
                "assignable_lesson": _fixture_id("lesson:new-assignment"),
                "review_lesson": _fixture_id("lesson:review"),
                "review_segment": _fixture_id("segment:review"),
                "thread": _fixture_id("message-thread"),
                "flag": _fixture_id("attention-flag"),
                "recommendation": _fixture_id("recommendation"),
            }
            required = (
                await session.get(LessonAssignment, ids["assignment"]),
                await session.get(Lesson, ids["assignable_lesson"]),
                await session.get(Lesson, ids["review_lesson"]),
                await session.get(LessonSegment, ids["review_segment"]),
                await session.get(AttentionFlag, ids["flag"]),
                await session.get(InterventionRecommendation, ids["recommendation"]),
            )
            if any(item is None for item in required):
                raise E2eFixturesSeedMissingError
            if reset:
                assignment, _, review_lesson, review_segment, flag, recommendation = required
                assignment.status = AssignmentStatus.ASSIGNED.value
                assignment.cancellation_reason = None
                assignment.recall_withdrawn = False
                review_segment.needs_review = True
                review_segment.review_reasons = ["e2e approval fixture"]
                review_segment.approved_at = None
                review_segment.approved_by = None
                review_lesson.status = ContentParseStatus.COMPLETED_WITH_REVIEW
                review_lesson.review_segment_count = 1
                flag.acknowledged_at = None
                flag.acknowledged_by = None
                recommendation.lesson_id = _fixture_id("lesson:assignable")
                await session.execute(delete(Message).where(Message.thread_id == ids["thread"]))
                await session.execute(
                    delete(LessonAssignment).where(
                        LessonAssignment.lesson_id == ids["assignable_lesson"],
                        LessonAssignment.student_id == student.id,
                    )
                )
                await session.commit()
        return E2eFixtureSnapshot(
            student_id=student.id,
            class_id=class_id,
            assignment_id=ids["assignment"],
            assignable_lesson_id=ids["assignable_lesson"],
            review_lesson_id=ids["review_lesson"],
            review_segment_id=ids["review_segment"],
            thread_id=ids["thread"],
            flag_id=ids["flag"],
            recommendation_id=ids["recommendation"],
            reset=reset,
        )
