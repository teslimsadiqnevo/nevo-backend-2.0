from datetime import datetime
from uuid import UUID

from nevo.domain.school_profile.entities import (
    DpaAcceptanceRecord,
    SchoolNarrative,
    SchoolOverview,
    SchoolProfile,
)
from nevo.school_profile.errors import SchoolNotFoundError
from nevo.school_profile.ports import SchoolProfileRepository


class SchoolProfileService:
    def __init__(self, *, repository: SchoolProfileRepository) -> None:
        self._repository = repository

    async def get(self, school_id: UUID) -> SchoolProfile:
        school = await self._repository.get(school_id)
        if school is None:
            raise SchoolNotFoundError
        return school

    async def update(
        self,
        school_id: UUID,
        changes: dict[str, object],
    ) -> SchoolProfile:
        school = await self._repository.update(
            school_id,
            name=changes.get("name"),
            profile=changes.get("profile"),
            academic_config=changes.get("academic_config"),
            retention_policy=changes.get("retention_policy"),
            has_name="name" in changes,
            has_profile="profile" in changes,
            has_academic_config="academic_config" in changes,
            has_retention_policy="retention_policy" in changes,
        )
        if school is None:
            raise SchoolNotFoundError
        return school

    async def overview(self, school_id: UUID) -> SchoolOverview:
        return await self._repository.overview(school_id)

    async def narrative_counts(self, school_id: UUID) -> SchoolNarrative:
        return await self._repository.narrative_counts(school_id)

    async def current_dpa_acceptance(self, school_id: UUID) -> DpaAcceptanceRecord | None:
        return await self._repository.latest_dpa_acceptance(school_id)

    async def accept_dpa(
        self,
        *,
        school_id: UUID,
        version: str,
        accepted_by_user_id: UUID,
        accepted_at: datetime,
    ) -> DpaAcceptanceRecord:
        return await self._repository.create_dpa_acceptance(
            school_id=school_id,
            version=version,
            accepted_by_user_id=accepted_by_user_id,
            accepted_at=accepted_at,
        )
