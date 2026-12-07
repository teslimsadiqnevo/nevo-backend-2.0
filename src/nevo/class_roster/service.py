from uuid import UUID

from nevo.class_roster.errors import ClassNotFoundError
from nevo.class_roster.ports import ClassRosterRepository
from nevo.domain.class_roster.entities import (
    BulkClassResult,
    ClassDetail,
    ClassOptions,
    ClassSummary,
    ClassWriteRequest,
    CreatedClass,
    UnfinishedClassCheck,
)


class ClassRosterService:
    def __init__(self, *, repository: ClassRosterRepository) -> None:
        self._repository = repository

    async def class_options(self, school_id: UUID) -> ClassOptions:
        return await self._repository.class_options(school_id)

    async def list_classes(
        self, school_id: UUID, *, include_archived: bool
    ) -> list[ClassSummary]:
        return await self._repository.list_classes(school_id, include_archived=include_archived)

    async def create_class(
        self, school_id: UUID, payload: ClassWriteRequest, *, created_by_user_id: UUID
    ) -> CreatedClass:
        return await self._repository.create_class(
            school_id, payload, created_by_user_id=created_by_user_id
        )

    async def create_classes(
        self,
        school_id: UUID,
        items: list[ClassWriteRequest],
        *,
        created_by_user_id: UUID,
    ) -> BulkClassResult:
        return await self._repository.create_classes(
            school_id, items, created_by_user_id=created_by_user_id
        )

    async def update_class(
        self,
        school_id: UUID,
        class_id: UUID,
        payload: ClassWriteRequest,
        *,
        created_by_user_id: UUID,
    ) -> tuple[UUID, str]:
        updated = await self._repository.update_class(
            school_id, class_id, payload, created_by_user_id=created_by_user_id
        )
        if updated is None:
            raise ClassNotFoundError
        return updated

    async def class_detail(self, school_id: UUID, class_id: UUID) -> ClassDetail:
        detail = await self._repository.class_detail(school_id, class_id)
        if detail is None:
            raise ClassNotFoundError
        return detail

    async def archive_class(self, school_id: UUID, class_id: UUID) -> None:
        archived = await self._repository.archive_class(school_id, class_id)
        if not archived:
            raise ClassNotFoundError

    async def restore_class(self, school_id: UUID, class_id: UUID) -> None:
        restored = await self._repository.restore_class(school_id, class_id)
        if not restored:
            raise ClassNotFoundError

    async def unfinished_checks(self, class_id: UUID) -> list[UnfinishedClassCheck]:
        return await self._repository.unfinished_checks(class_id)
