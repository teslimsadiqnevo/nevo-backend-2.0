from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.schools.repositories import SqlAlchemySchoolLookupRepository
from nevo.schools.service import SchoolLookupService


def build_school_lookup_service(sessions: async_sessionmaker[AsyncSession]) -> SchoolLookupService:
    return SchoolLookupService(repository=SqlAlchemySchoolLookupRepository(sessions))
