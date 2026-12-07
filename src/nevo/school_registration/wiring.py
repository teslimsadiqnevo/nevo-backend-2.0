from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.school_registration.repositories import SqlAlchemySchoolRegistrationRepository
from nevo.school_registration.service import SchoolRegistrationService


def build_school_registration_service(
    sessions: async_sessionmaker[AsyncSession],
) -> SchoolRegistrationService:
    return SchoolRegistrationService(
        repository=SqlAlchemySchoolRegistrationRepository(sessions)
    )
