from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.db.models.account import User
from nevo.db.models.signal_event import LessonSession
from nevo.domain.accounts.vocabulary import UserRole
from nevo.domain.school_analytics.entities import PeriodOutcome, SchoolHealthSnapshot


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

    async def outcomes(
        self,
        school_id: UUID,
        *,
        interval: Literal["month", "week"],
        learners: list[UUID] | None,
        since: datetime | None,
        until: datetime | None,
    ) -> list[PeriodOutcome]:
        """Lessons by month or week (from its Monday), in school time.

        ``learners`` narrows it to a year group; None is the whole school.
        """

        period = func.date_trunc(
            interval, func.timezone("Africa/Lagos", LessonSession.started_at)
        ).label("period")
        query: Select[Any] = (
            select(
                period,
                func.count(LessonSession.id),
                func.count(LessonSession.id).filter(LessonSession.completion_status == "completed"),
                func.avg(LessonSession.proactive_adjustments_count),
                func.count(func.distinct(LessonSession.student_id)),
            )
            .join(User, User.id == LessonSession.student_id)
            .where(User.school_id == school_id)
            .group_by(period)
            .order_by(period)
        )
        if learners is not None:
            query = query.where(LessonSession.student_id.in_(learners))
        if since is not None:
            query = query.where(LessonSession.started_at >= since)
        if until is not None:
            query = query.where(LessonSession.started_at < until)
        async with self._sessions() as session:
            rows = (await session.execute(query)).all()
        return [
            PeriodOutcome(
                period=start.date(),
                sessions=int(sessions),
                completed_sessions=int(completed),
                average_adaptations=float(adaptations or 0),
                learners=int(seen),
            )
            for start, sessions, completed, adaptations, seen in rows
        ]
