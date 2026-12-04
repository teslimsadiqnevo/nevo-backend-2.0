from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.student_roster.repositories import SqlAlchemyStudentRosterRepository
from nevo.student_roster.service import StudentRosterService


def build_student_roster_service(
    sessions: async_sessionmaker[AsyncSession],
) -> StudentRosterService:
    return StudentRosterService(repository=SqlAlchemyStudentRosterRepository(sessions))
