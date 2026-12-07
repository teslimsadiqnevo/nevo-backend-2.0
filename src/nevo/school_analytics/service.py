from uuid import UUID

from nevo.domain.school_analytics.entities import MonthlyOutcome, SchoolHealthSnapshot
from nevo.school_analytics.ports import SchoolAnalyticsRepository


class SchoolAnalyticsService:
    def __init__(self, *, repository: SchoolAnalyticsRepository) -> None:
        self._repository = repository

    async def health(self, school_id: UUID) -> SchoolHealthSnapshot:
        return await self._repository.health(school_id)

    async def monthly_outcomes(self, school_id: UUID) -> list[MonthlyOutcome]:
        return await self._repository.monthly_outcomes(school_id)
