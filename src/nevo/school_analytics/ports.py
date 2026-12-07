from typing import Protocol
from uuid import UUID

from nevo.domain.school_analytics.entities import MonthlyOutcome, SchoolHealthSnapshot


class SchoolAnalyticsRepository(Protocol):
    async def health(self, school_id: UUID) -> SchoolHealthSnapshot: ...

    async def monthly_outcomes(self, school_id: UUID) -> list[MonthlyOutcome]: ...
