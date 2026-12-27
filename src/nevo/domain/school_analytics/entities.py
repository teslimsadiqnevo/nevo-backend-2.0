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
class PeriodOutcome:
    """One month's or week's lessons, and how many learners they are."""

    period: date
    sessions: int
    completed_sessions: int
    average_adaptations: float
    learners: int
