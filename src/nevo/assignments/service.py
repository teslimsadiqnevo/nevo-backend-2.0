from datetime import datetime
from typing import Protocol
from uuid import UUID

from nevo.domain.assignments.entities import (
    AssignmentCreateRequest,
    AssignmentCreateResult,
    AssignmentRecord,
    AssignmentUpdate,
)
from nevo.domain.intelligence.vocabulary import AssignmentStatus


class AssignmentRepository(Protocol):
    async def list_for_student(self, student_id: UUID) -> list[AssignmentRecord]: ...

    async def list_for_school(
        self,
        school_id: UUID,
        *,
        student_id: UUID | None,
        class_id: UUID | None,
    ) -> list[AssignmentRecord]: ...

    async def create(
        self,
        request: AssignmentCreateRequest,
        *,
        teacher_id: UUID,
    ) -> AssignmentCreateResult: ...

    async def create_legacy(
        self,
        *,
        lesson_id: UUID,
        student_ids: list[UUID],
        teacher_id: UUID,
        class_id: UUID | None,
        due_at: datetime | None,
        available_from: datetime | None,
        note: str | None,
    ) -> list[UUID]: ...

    async def update(
        self,
        assignment_id: UUID,
        *,
        school_id: UUID,
        due_at: datetime | None,
        available_from: datetime | None,
        status: AssignmentStatus | None,
    ) -> AssignmentUpdate: ...

    async def cancel(
        self,
        assignment_id: UUID,
        *,
        school_id: UUID,
        reason: str,
    ) -> None: ...


class AssignmentService:
    def __init__(self, *, repository: AssignmentRepository) -> None:
        self._repository = repository

    async def list_for_student(self, student_id: UUID) -> list[AssignmentRecord]:
        return await self._repository.list_for_student(student_id)

    async def list_for_school(
        self,
        school_id: UUID,
        *,
        student_id: UUID | None,
        class_id: UUID | None,
    ) -> list[AssignmentRecord]:
        return await self._repository.list_for_school(
            school_id, student_id=student_id, class_id=class_id
        )

    async def create(
        self,
        request: AssignmentCreateRequest,
        *,
        teacher_id: UUID,
    ) -> AssignmentCreateResult:
        return await self._repository.create(request, teacher_id=teacher_id)

    async def create_legacy(
        self,
        *,
        lesson_id: UUID,
        student_ids: list[UUID],
        teacher_id: UUID,
        class_id: UUID | None,
        due_at: datetime | None,
        available_from: datetime | None,
        note: str | None,
    ) -> list[UUID]:
        return await self._repository.create_legacy(
            lesson_id=lesson_id,
            student_ids=student_ids,
            teacher_id=teacher_id,
            class_id=class_id,
            due_at=due_at,
            available_from=available_from,
            note=note,
        )

    async def update(
        self,
        assignment_id: UUID,
        *,
        school_id: UUID,
        due_at: datetime | None,
        available_from: datetime | None,
        status: AssignmentStatus | None,
    ) -> AssignmentUpdate:
        return await self._repository.update(
            assignment_id,
            school_id=school_id,
            due_at=due_at,
            available_from=available_from,
            status=status,
        )

    async def cancel(
        self,
        assignment_id: UUID,
        *,
        school_id: UUID,
        reason: str,
    ) -> None:
        await self._repository.cancel(assignment_id, school_id=school_id, reason=reason)
