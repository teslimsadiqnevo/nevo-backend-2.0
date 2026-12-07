from dataclasses import dataclass
from datetime import date
from uuid import UUID


@dataclass(frozen=True, slots=True)
class SchoolHealthSnapshot:
    school_id: UUID
    student_count: int
    active_students_last_30_days: int
    completed_lesson_sessions: int


@dataclass(frozen=True, slots=True)
class MonthlyOutcome:
    period: date
    sessions: int
    completed_sessions: int
    average_adaptations: float
