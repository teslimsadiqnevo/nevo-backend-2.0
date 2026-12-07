from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True, slots=True)
class LearnerProfileSummary:
    student_id: UUID
    observed: bool
    observed_event_count: int | None
