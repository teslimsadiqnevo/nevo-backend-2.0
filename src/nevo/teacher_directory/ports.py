from typing import Protocol
from uuid import UUID

from nevo.domain.teacher_directory.entities import TeacherDetail, TeacherSummary


class TeacherDirectoryRepository(Protocol):
    async def list_teachers(
        self,
        school_id: UUID,
        *,
        search: str | None,
    ) -> list[TeacherSummary]: ...

    async def get_teacher(self, school_id: UUID, teacher_id: UUID) -> TeacherDetail | None: ...

    async def restore_teacher(self, school_id: UUID, teacher_id: UUID) -> bool: ...
