from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.learner_profile_summary.repositories import SqlAlchemyLearnerProfileSummaryRepository
from nevo.learner_profile_summary.service import LearnerProfileSummaryService


def build_learner_profile_summary_service(
    sessions: async_sessionmaker[AsyncSession],
) -> LearnerProfileSummaryService:
    return LearnerProfileSummaryService(
        repository=SqlAlchemyLearnerProfileSummaryRepository(sessions)
    )
