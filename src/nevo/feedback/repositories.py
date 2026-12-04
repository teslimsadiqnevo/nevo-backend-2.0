from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.db.models.account import User
from nevo.db.models.product import FeedbackSubmission
from nevo.db.models.signal_event import LessonSession
from nevo.domain.accounts.vocabulary import UserStatus
from nevo.domain.feedback.entities import FeedbackSubmissionRecord, OpsOverview


def _record(row: FeedbackSubmission) -> FeedbackSubmissionRecord:
    return FeedbackSubmissionRecord(
        id=row.id,
        account_ref=row.account_ref,
        role=row.role,
        feedback_type=row.feedback_type,
        note=row.note,
        context=row.context,
        status=row.status,
        created_at=row.created_at,
    )


class SqlAlchemyFeedbackRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def submit(
        self,
        *,
        account_ref: str,
        school_id: UUID | None,
        role: str,
        feedback_type: str,
        note: str,
        context: str,
    ) -> FeedbackSubmissionRecord:
        async with self._sessions.begin() as session:
            row = FeedbackSubmission(
                account_ref=account_ref,
                school_id=school_id,
                role=role,
                feedback_type=feedback_type,
                note=note,
                context=context,
            )
            session.add(row)
            await session.flush()
            return _record(row)

    async def list_for_school(self, school_id: UUID | None) -> list[FeedbackSubmissionRecord]:
        async with self._sessions() as session:
            rows = (
                await session.scalars(
                    select(FeedbackSubmission)
                    .where(FeedbackSubmission.school_id == school_id)
                    .order_by(FeedbackSubmission.created_at.desc())
                )
            ).all()
            return [_record(row) for row in rows]

    async def ops_overview(self, school_id: UUID | None) -> OpsOverview:
        async with self._sessions() as session:
            active_users = (
                await session.scalar(
                    select(func.count(User.id)).where(
                        User.school_id == school_id,
                        User.status == UserStatus.ACTIVE,
                    )
                )
                or 0
            )
            lesson_sessions = (
                await session.scalar(
                    select(func.count(LessonSession.id))
                    .join(User, User.id == LessonSession.student_id)
                    .where(User.school_id == school_id)
                )
                or 0
            )
            return OpsOverview(
                schools=1,
                active_users=active_users,
                lesson_sessions=lesson_sessions,
                raw_touch_signals_exposed=0,
            )
