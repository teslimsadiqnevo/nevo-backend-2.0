from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.assignments.repositories import SqlAlchemyAssignmentRepository
from nevo.assignments.service import AssignmentService


def build_assignment_service(
    sessions: async_sessionmaker[AsyncSession],
) -> AssignmentService:
    return AssignmentService(repository=SqlAlchemyAssignmentRepository(sessions))
