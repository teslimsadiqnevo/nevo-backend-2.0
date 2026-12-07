from typing import Protocol
from uuid import UUID

from nevo.domain.student_support_requests.entities import AdminSupportRequestResult


class StudentSupportRequestRepository(Protocol):
    async def request_admin_support(
        self,
        *,
        student_id: UUID,
        teacher_id: UUID,
        school_id: UUID,
        note: str | None,
    ) -> tuple[str, int]: ...


class StudentSupportRequestService:
    def __init__(self, repository: StudentSupportRequestRepository) -> None:
        self._repository = repository

    async def request_admin_support(
        self,
        *,
        student_id: UUID,
        teacher_id: UUID,
        school_id: UUID,
        note: str | None,
    ) -> AdminSupportRequestResult:
        status, notified_admin_count = await self._repository.request_admin_support(
            student_id=student_id,
            teacher_id=teacher_id,
            school_id=school_id,
            note=note,
        )
        return AdminSupportRequestResult(
            status=status,
            notified_admin_count=notified_admin_count,
        )
