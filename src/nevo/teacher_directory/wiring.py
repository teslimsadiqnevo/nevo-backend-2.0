from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.teacher_directory.repositories import SqlAlchemyTeacherDirectoryRepository
from nevo.teacher_directory.service import TeacherDirectoryService


def build_teacher_directory_service(
    sessions: async_sessionmaker[AsyncSession],
) -> TeacherDirectoryService:
    return TeacherDirectoryService(repository=SqlAlchemyTeacherDirectoryRepository(sessions))
