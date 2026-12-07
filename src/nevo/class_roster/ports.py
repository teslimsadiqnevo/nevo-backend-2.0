from typing import Protocol
from uuid import UUID

from nevo.domain.class_roster.entities import (
    BulkClassResult,
    ClassDetail,
    ClassOptions,
    ClassSummary,
    ClassWriteRequest,
    CreatedClass,
    UnfinishedClassCheck,
)


class ClassRosterRepository(Protocol):
    async def class_options(self, school_id: UUID) -> ClassOptions: ...

    async def list_classes(
        self, school_id: UUID, *, include_archived: bool
    ) -> list[ClassSummary]: ...

    async def create_class(
        self, school_id: UUID, payload: ClassWriteRequest, *, created_by_user_id: UUID
    ) -> CreatedClass: ...

    async def create_classes(
        self,
        school_id: UUID,
        items: list[ClassWriteRequest],
        *,
        created_by_user_id: UUID,
    ) -> BulkClassResult: ...

    async def update_class(
        self,
        school_id: UUID,
        class_id: UUID,
        payload: ClassWriteRequest,
        *,
        created_by_user_id: UUID,
    ) -> tuple[UUID, str]: ...

    async def class_detail(self, school_id: UUID, class_id: UUID) -> ClassDetail | None: ...

    async def archive_class(self, school_id: UUID, class_id: UUID) -> bool: ...

    async def restore_class(self, school_id: UUID, class_id: UUID) -> bool: ...

    async def unfinished_checks(self, class_id: UUID) -> list[UnfinishedClassCheck]: ...
