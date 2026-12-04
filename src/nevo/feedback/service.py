from uuid import UUID

from nevo.domain.feedback.entities import FeedbackSubmissionRecord, OpsOverview
from nevo.feedback.ports import FeedbackRepository


class FeedbackService:
    def __init__(self, *, repository: FeedbackRepository) -> None:
        self._repository = repository

    async def submit(
        self,
        *,
        account_ref: str,
        school_id: UUID | None,
        role: str,
        feedback_type: str,
        note: str,
        context: str,
    ) -> FeedbackSubmissionRecord:
        return await self._repository.submit(
            account_ref=account_ref,
            school_id=school_id,
            role=role,
            feedback_type=feedback_type,
            note=note,
            context=context,
        )

    async def list_for_school(self, school_id: UUID | None) -> list[FeedbackSubmissionRecord]:
        return await self._repository.list_for_school(school_id)

    async def ops_overview(self, school_id: UUID | None) -> OpsOverview:
        return await self._repository.ops_overview(school_id)
