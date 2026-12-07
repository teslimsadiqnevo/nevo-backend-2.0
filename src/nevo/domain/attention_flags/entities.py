from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from nevo.domain.attention_flags.vocabulary import AttentionFlagType


@dataclass(frozen=True, slots=True)
class SessionEngagementSnapshot:
    session_id: UUID
    started_at: datetime
    engagement_score: float
    event_count: int = 0
    lesson_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class AttentionFlagDraft:
    student_id: UUID
    flag_type: AttentionFlagType
    description: str
    session_ids: tuple[UUID, ...]
    baseline_score: float | None
    current_score: float | None


@dataclass(frozen=True, slots=True)
class AttentionDetectionContext:
    student_id: UUID
    sessions: tuple[SessionEngagementSnapshot, ...]


@dataclass(frozen=True, slots=True)
class AttentionFlagRecord:
    id: UUID
    student_id: UUID
    flag_type: AttentionFlagType
    description: str
    generated_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class InterventionRecommendationRecord:
    id: UUID
    attention_flag_id: UUID
    student_id: UUID
    recommendation_text: str
    ai_gateway_call_id: UUID | None
    lesson_id: UUID | None = None
    generated_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class AttentionFlagOutcome:
    attention_flag_id: UUID | None
    recommendation_id: UUID | None
    flag_type: AttentionFlagType | None
    status: str
