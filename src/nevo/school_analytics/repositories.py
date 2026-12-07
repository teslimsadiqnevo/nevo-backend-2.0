from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.db.models.account import User
from nevo.db.models.signal_event import LessonSession
from nevo.domain.accounts.vocabulary import UserRole
from nevo.domain.school_analytics.entities import MonthlyOutcome, SchoolHealthSnapshot


class SqlAlchemySchoolAnalyticsRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def health(self, school_id: UUID) -> SchoolHealthSnapshot:
        async with self._sessions() as session:
            student_count = (
                await session.scalar(
                    select(func.count(User.id)).where(
                        User.school_id == school_id, User.role == UserRole.STUDENT
                    )
                )
                or 0
            )
            active_students = (
                await session.scalar(
                    select(func.count(func.distinct(LessonSession.student_id)))
                    .join(User, User.id == LessonSession.student_id)
                    .where(
                        User.school_id == school_id,
                        LessonSession.started_at >= datetime.now(UTC) - timedelta(days=30),
                    )
                )
                or 0
            )
            completed_sessions = (
                await session.scalar(
                    select(func.count(LessonSession.id))
                    .join(User, User.id == LessonSession.student_id)
                    .where(
                        User.school_id == school_id,
                        LessonSession.completion_status == "completed",
                    )
                )
                or 0
            )
        return SchoolHealthSnapshot(
            school_id=school_id,
            student_count=int(student_count),
            active_students_last_30_days=int(active_students),
            completed_lesson_sessions=int(completed_sessions),
        )

    async def monthly_outcomes(self, school_id: UUID) -> list[MonthlyOutcome]:
        async with self._sessions() as session:
            rows = (
                await session.execute(
                    select(
                        func.date_trunc("month", LessonSession.started_at).label("period"),
                        func.count(LessonSession.id).label("sessions"),
                        func.count(LessonSession.id)
                        .filter(LessonSession.completion_status == "completed")
                        .label("completed"),
                        func.avg(LessonSession.proactive_adjustments_count).label("adaptations"),
                    )
                    .join(User, User.id == LessonSession.student_id)
                    .where(User.school_id == school_id)
                    .group_by("period")
                    .order_by("period")
                )
            ).all()
        return [
            MonthlyOutcome(
                period=period.date(),
                sessions=int(sessions),
                completed_sessions=int(completed),
                average_adaptations=float(adaptations or 0),
            )
            for period, sessions, completed, adaptations in rows
        ]
