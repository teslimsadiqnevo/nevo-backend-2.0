from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from nevo.domain.intelligence.vocabulary import AssignmentStatus


@dataclass(frozen=True, slots=True)
class AssignmentRecord:
    id: UUID
    #: Response-shaped already (matches the router's `_lesson_summary`
    #: output, with the same defaults assignments always used). This is
    #: presentation formatting, not a business rule, so the repository
    #: builds it directly rather than this module depending on an ORM row.
    lesson: dict[str, object]
    student_id: UUID
    class_id: UUID | None
    status: AssignmentStatus
    due_at: datetime | None
    available_from: datetime | None
    note: str | None
    cancellation_reason: str | None
    recall_withdrawn: bool
    assigned_by_id: UUID | None
    assigned_by_name: str | None
    assigned_at: datetime


@dataclass(frozen=True, slots=True)
class AssignmentCreateRequest:
    lesson_ids: tuple[UUID, ...]
    student_ids: frozenset[UUID]
    class_id: UUID | None
    due_at: datetime | None
    available_from: datetime | None
    note: str | None


@dataclass(frozen=True, slots=True)
class AssignmentCreateResult:
    assignment_ids: tuple[UUID, ...]
    created_count: int
    duplicate_count: int


@dataclass(frozen=True, slots=True)
class AssignmentUpdate:
    id: UUID
    status: AssignmentStatus
    due_at: datetime | None
    available_from: datetime | None
