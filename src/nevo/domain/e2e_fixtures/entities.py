from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True, slots=True)
class E2eFixtureSnapshot:
    student_id: UUID
    class_id: UUID
    assignment_id: UUID
    assignable_lesson_id: UUID
    review_lesson_id: UUID
    review_segment_id: UUID
    thread_id: UUID
    flag_id: UUID
    recommendation_id: UUID
    reset: bool
