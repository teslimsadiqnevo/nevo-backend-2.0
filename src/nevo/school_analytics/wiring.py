from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.school_analytics.repositories import SqlAlchemySchoolAnalyticsRepository
from nevo.school_analytics.service import SchoolAnalyticsService


def build_school_analytics_service(
    sessions: async_sessionmaker[AsyncSession],
) -> SchoolAnalyticsService:
    return SchoolAnalyticsService(repository=SqlAlchemySchoolAnalyticsRepository(sessions))
