from uuid import UUID

from nevo.domain.teacher_directory.entities import TeacherDetail, TeacherSummary
from nevo.teacher_directory.errors import TeacherNotFoundError
from nevo.teacher_directory.ports import TeacherDirectoryRepository


class TeacherDirectoryService:
    def __init__(self, *, repository: TeacherDirectoryRepository) -> None:
        self._repository = repository

    async def list_teachers(
        self,
        school_id: UUID,
        *,
        search: str | None,
    ) -> list[TeacherSummary]:
        return await self._repository.list_teachers(school_id, search=search)

    async def get_teacher(self, school_id: UUID, teacher_id: UUID) -> TeacherDetail:
        teacher = await self._repository.get_teacher(school_id, teacher_id)
        if teacher is None:
            raise TeacherNotFoundError
        return teacher

    async def restore_teacher(self, school_id: UUID, teacher_id: UUID) -> None:
        restored = await self._repository.restore_teacher(school_id, teacher_id)
        if not restored:
            raise TeacherNotFoundError
