from typing import Protocol
from uuid import UUID

from nevo.domain.attention_flags.entities import (
    AttentionDetectionContext,
    AttentionFlagDraft,
    AttentionFlagRecord,
    InterventionRecommendationRecord,
)


class AttentionFlagRepository(Protocol):
    async def load_detection_context(
        self,
        *,
        student_id: UUID,
    ) -> AttentionDetectionContext: ...

    async def reconcile_attention_flag(
        self,
        student_id: UUID,
        draft: AttentionFlagDraft | None,
    ) -> tuple[AttentionFlagRecord | None, bool]: ...

    async def create_intervention_recommendation(
        self,
        *,
        attention_flag_id: UUID,
        student_id: UUID,
        recommendation_text: str,
        ai_gateway_call_id: UUID | None,
        lesson_id: UUID | None,
    ) -> InterventionRecommendationRecord: ...

    async def create_escalation(
        self,
        *,
        student_id: UUID,
        teacher_id: UUID,
        teacher_note: str,
        attention_flag_id: UUID | None = None,
    ) -> UUID: ...

    async def recent_recommendations(
        self,
        *,
        student_id: UUID,
        limit: int,
    ) -> list[InterventionRecommendationRecord]: ...
