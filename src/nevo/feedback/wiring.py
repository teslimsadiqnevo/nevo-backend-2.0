from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.feedback.repositories import SqlAlchemyFeedbackRepository
from nevo.feedback.service import FeedbackService


def build_feedback_service(sessions: async_sessionmaker[AsyncSession]) -> FeedbackService:
    return FeedbackService(repository=SqlAlchemyFeedbackRepository(sessions))
