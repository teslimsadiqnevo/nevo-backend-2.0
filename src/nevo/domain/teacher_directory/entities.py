from dataclasses import dataclass
from datetime import datetime
from uuid import UUID


@dataclass(frozen=True, slots=True)
class LearningSupportMetadata:
    granted_at: datetime
    granted_by_user_id: UUID
    granted_by_name: str | None


@dataclass(frozen=True, slots=True)
class TeacherSummary:
    id: UUID
    first_name: str | None
    last_name: str | None
    email: str | None
    status: str
    class_count: int
    teaches: list[str]
    subjects: list[str]
    last_active_at: datetime | None
    learning_support: LearningSupportMetadata | None


@dataclass(frozen=True, slots=True)
class TeacherDetail:
    id: UUID
    first_name: str | None
    last_name: str | None
    email: str | None
    status: str
    class_ids: list[UUID]
    class_count: int
    last_active_at: datetime | None
    subjects: list[str]
    learning_support: LearningSupportMetadata | None
