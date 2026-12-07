from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.db.models.learner_profile import LearnerProfile
from nevo.domain.learner_profile_summary.entities import LearnerProfileSummary


class SqlAlchemyLearnerProfileSummaryRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def summary_for(self, student_id: UUID) -> LearnerProfileSummary:
        async with self._sessions() as session:
            profile = await session.scalar(
                select(LearnerProfile).where(LearnerProfile.learner_id == student_id)
            )
        if profile is None:
            return LearnerProfileSummary(
                student_id=student_id, observed=False, observed_event_count=None
            )
        return LearnerProfileSummary(
            student_id=student_id,
            observed=True,
            observed_event_count=profile.observed_event_count,
        )
