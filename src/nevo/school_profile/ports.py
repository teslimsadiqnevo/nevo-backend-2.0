from datetime import datetime
from typing import Protocol
from uuid import UUID

from nevo.domain.school_profile.entities import (
    DpaAcceptanceRecord,
    SchoolNarrative,
    SchoolOverview,
    SchoolProfile,
)


class SchoolProfileRepository(Protocol):
    async def get(self, school_id: UUID) -> SchoolProfile | None: ...

    async def update(
        self,
        school_id: UUID,
        *,
        name: str | None,
        profile: dict[str, object] | None,
        academic_config: dict[str, object] | None,
        retention_policy: dict[str, object] | None,
        has_name: bool,
        has_profile: bool,
        has_academic_config: bool,
        has_retention_policy: bool,
    ) -> SchoolProfile | None: ...

    async def overview(self, school_id: UUID) -> SchoolOverview: ...

    async def narrative_counts(self, school_id: UUID) -> SchoolNarrative: ...

    async def latest_dpa_acceptance(self, school_id: UUID) -> DpaAcceptanceRecord | None: ...

    async def create_dpa_acceptance(
        self,
        *,
        school_id: UUID,
        version: str,
        accepted_by_user_id: UUID,
        accepted_at: datetime,
    ) -> DpaAcceptanceRecord: ...
