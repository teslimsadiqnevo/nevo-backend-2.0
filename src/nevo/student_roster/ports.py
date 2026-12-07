from typing import Protocol
from uuid import UUID

from nevo.domain.student_roster.entities import (
    EnrollmentResult,
    EnrollStudentRequest,
    PinClearResult,
    StudentDetail,
    StudentSignInDetail,
    StudentSummary,
)


class StudentRosterRepository(Protocol):
    async def list_students(
        self,
        school_id: UUID,
        *,
        class_id: UUID | None,
        include_inactive: bool,
    ) -> list[StudentSummary]: ...

    async def student_detail(self, student_id: UUID) -> StudentDetail | None: ...

    async def sign_in_details(
        self, school_id: UUID, *, class_id: UUID | None
    ) -> list[StudentSignInDetail] | None: ...

    async def enroll_student(
        self,
        school_id: UUID,
        payload: EnrollStudentRequest,
        *,
        created_by_user_id: UUID,
        may_start: bool,
    ) -> EnrollmentResult: ...

    async def move_student(
        self, school_id: UUID, student_id: UUID, class_id: UUID, *, actor_user_id: UUID
    ) -> bool: ...

    async def set_student_status(
        self, school_id: UUID, student_id: UUID, *, active: bool
    ) -> None: ...

    async def anonymize_student(self, school_id: UUID, student_id: UUID) -> bool: ...

    async def clear_pin(self, student_id: UUID, *, teacher_id: UUID) -> PinClearResult | None:
        """None means the student is not found, not this teacher's, or not a student."""
        ...
