from datetime import datetime
from typing import Literal
from uuid import UUID

from nevo.domain.school_analytics.entities import PeriodOutcome, SchoolHealthSnapshot
from nevo.school_analytics.ports import SchoolAnalyticsRepository


class SchoolAnalyticsService:
    def __init__(self, *, repository: SchoolAnalyticsRepository) -> None:
        self._repository = repository

    async def health(self, school_id: UUID) -> SchoolHealthSnapshot:
        return await self._repository.health(school_id)

    async def outcomes(
        self,
        school_id: UUID,
        *,
        interval: Literal["month", "week"] = "month",
        learners: list[UUID] | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> list[PeriodOutcome]:
        return await self._repository.outcomes(
            school_id, interval=interval, learners=learners, since=since, until=until
        )
