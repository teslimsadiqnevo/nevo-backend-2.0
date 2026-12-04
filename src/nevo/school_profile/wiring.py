from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.school_profile.repositories import SqlAlchemySchoolProfileRepository
from nevo.school_profile.service import SchoolProfileService


def build_school_profile_service(
    sessions: async_sessionmaker[AsyncSession],
) -> SchoolProfileService:
    return SchoolProfileService(repository=SqlAlchemySchoolProfileRepository(sessions))
