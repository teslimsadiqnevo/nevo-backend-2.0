from dataclasses import dataclass
from datetime import datetime
from uuid import UUID


@dataclass(frozen=True, slots=True)
class SchoolProfile:
    id: UUID
    name: str
    code: str | None
    slug: str | None
    profile: dict[str, object]
    academic_config: dict[str, object] | None
    retention_policy: dict[str, object] | None
    retention_days: int | None
    school_type: str | None
    founding_partner: bool
    admin_seat_limit: int | None
    updated_at: datetime | None
    contract_start: datetime | None
    contract_end: datetime | None


@dataclass(frozen=True, slots=True)
class SchoolOverview:
    school_id: UUID
    active_students: int
    invited_students: int
    teachers: int
    senco_admins: int
    other_admins: int
    classes: int
    class_activity: list["ClassActivity"]


@dataclass(frozen=True, slots=True)
class ClassActivity:
    class_id: UUID
    class_name: str
    last_activity_at: datetime | None


@dataclass(frozen=True, slots=True)
class SchoolNarrative:
    active_student_count: int
    active_class_count: int
    lesson_session_count: int


@dataclass(frozen=True, slots=True)
class DpaAcceptanceRecord:
    id: UUID
    school_id: UUID
    version: str
    accepted_by_user_id: UUID
    accepted_by_name: str
    accepted_at: datetime
