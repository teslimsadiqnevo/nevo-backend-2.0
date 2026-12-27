from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID

from nevo.domain.school_analytics.entities import PeriodOutcome, SchoolHealthSnapshot


class SchoolAnalyticsRepository(Protocol):
    async def health(self, school_id: UUID) -> SchoolHealthSnapshot: ...

    async def outcomes(
        self,
        school_id: UUID,
        *,
        interval: Literal["month", "week"],
        learners: list[UUID] | None,
        since: datetime | None,
        until: datetime | None,
    ) -> list[PeriodOutcome]: ...
