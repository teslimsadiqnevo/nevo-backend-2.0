from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.student_support_requests.repositories import SqlAlchemyStudentSupportRequestRepository
from nevo.student_support_requests.service import StudentSupportRequestService


def build_student_support_request_service(
    sessions: async_sessionmaker[AsyncSession],
) -> StudentSupportRequestService:
    return StudentSupportRequestService(
        repository=SqlAlchemyStudentSupportRequestRepository(sessions),
    )
