from typing import Protocol
from uuid import UUID

from nevo.domain.learner_profile_summary.entities import LearnerProfileSummary


class LearnerProfileSummaryRepository(Protocol):
    async def summary_for(self, student_id: UUID) -> LearnerProfileSummary: ...


class LearnerProfileSummaryService:
    def __init__(self, *, repository: LearnerProfileSummaryRepository) -> None:
        self._repository = repository

    async def summary_for(self, student_id: UUID) -> LearnerProfileSummary:
        return await self._repository.summary_for(student_id)
