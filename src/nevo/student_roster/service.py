from uuid import UUID

from nevo.domain.student_roster.entities import (
    EnrollmentResult,
    EnrollStudentRequest,
    PinClearResult,
    StudentDetail,
    StudentSignInDetail,
    StudentSummary,
)
from nevo.student_roster.errors import StudentNotFoundError
from nevo.student_roster.ports import StudentRosterRepository


class StudentRosterService:
    def __init__(self, *, repository: StudentRosterRepository) -> None:
        self._repository = repository

    async def list_students(
        self, school_id: UUID, *, class_id: UUID | None, include_inactive: bool
    ) -> list[StudentSummary]:
        return await self._repository.list_students(
            school_id, class_id=class_id, include_inactive=include_inactive
        )

    async def student_detail(self, student_id: UUID) -> StudentDetail:
        detail = await self._repository.student_detail(student_id)
        if detail is None:
            raise StudentNotFoundError
        return detail

    async def sign_in_details(
        self, school_id: UUID, *, class_id: UUID | None
    ) -> list[StudentSignInDetail]:
        details = await self._repository.sign_in_details(school_id, class_id=class_id)
        if details is None:
            raise StudentNotFoundError
        return details

    async def enroll_student(
        self,
        school_id: UUID,
        payload: EnrollStudentRequest,
        *,
        created_by_user_id: UUID,
        may_start: bool,
    ) -> EnrollmentResult:
        return await self._repository.enroll_student(
            school_id, payload, created_by_user_id=created_by_user_id, may_start=may_start
        )

    async def move_student(
        self, school_id: UUID, student_id: UUID, class_id: UUID, *, actor_user_id: UUID
    ) -> None:
        moved = await self._repository.move_student(
            school_id, student_id, class_id, actor_user_id=actor_user_id
        )
        if not moved:
            raise StudentNotFoundError

    async def deactivate_student(self, school_id: UUID, student_id: UUID) -> None:
        await self._repository.set_student_status(school_id, student_id, active=False)

    async def restore_student(self, school_id: UUID, student_id: UUID) -> None:
        await self._repository.set_student_status(school_id, student_id, active=True)

    async def anonymize_student(self, school_id: UUID, student_id: UUID) -> None:
        anonymized = await self._repository.anonymize_student(school_id, student_id)
        if not anonymized:
            raise StudentNotFoundError

    async def clear_pin(self, student_id: UUID, *, teacher_id: UUID) -> PinClearResult:
        result = await self._repository.clear_pin(student_id, teacher_id=teacher_id)
        if result is None:
            raise StudentNotFoundError
        return result
