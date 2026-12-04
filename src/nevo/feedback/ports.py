from typing import Protocol
from uuid import UUID

from nevo.domain.feedback.entities import FeedbackSubmissionRecord, OpsOverview


class FeedbackRepository(Protocol):
    async def submit(
        self,
        *,
        account_ref: str,
        school_id: UUID | None,
        role: str,
        feedback_type: str,
        note: str,
        context: str,
    ) -> FeedbackSubmissionRecord: ...

    async def list_for_school(self, school_id: UUID | None) -> list[FeedbackSubmissionRecord]: ...

    async def ops_overview(self, school_id: UUID | None) -> OpsOverview: ...
