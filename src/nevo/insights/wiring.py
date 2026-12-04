from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.insights.repositories import SqlAlchemyInsightsRepository
from nevo.insights.service import InsightsService


def build_insights_service(sessions: async_sessionmaker[AsyncSession]) -> InsightsService:
    return InsightsService(SqlAlchemyInsightsRepository(sessions))
