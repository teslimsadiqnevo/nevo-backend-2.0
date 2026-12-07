from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.class_roster.repositories import SqlAlchemyClassRosterRepository
from nevo.class_roster.service import ClassRosterService


def build_class_roster_service(
    sessions: async_sessionmaker[AsyncSession],
) -> ClassRosterService:
    return ClassRosterService(repository=SqlAlchemyClassRosterRepository(sessions))
