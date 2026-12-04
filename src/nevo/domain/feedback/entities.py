from dataclasses import dataclass
from datetime import datetime
from uuid import UUID


@dataclass(frozen=True, slots=True)
class FeedbackSubmissionRecord:
    id: UUID
    account_ref: str
    role: str
    feedback_type: str
    note: str
    context: str
    status: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class OpsOverview:
    schools: int
    active_users: int
    lesson_sessions: int
    raw_touch_signals_exposed: int
