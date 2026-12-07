from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID


@dataclass(frozen=True, slots=True)
class ClassTeacherRef:
    id: UUID
    name: str
    role: str


@dataclass(frozen=True, slots=True)
class ClassSummary:
    id: UUID
    name: str
    code: str | None
    year_group: str | None
    section: str | None
    academic_session: str | None
    term: str | None
    capacity: int | None
    source: str | None
    subjects: list[str]
    student_count: int
    teachers: list[ClassTeacherRef]
    archived_at: datetime | None


@dataclass(frozen=True, slots=True)
class ClassDetail:
    id: UUID
    name: str
    code: str | None
    year_group: str | None
    section: str | None
    academic_session: str | None
    term: str | None
    source: str | None
    subjects: list[str]
    student_count: int
    archived_at: datetime | None


@dataclass(frozen=True, slots=True)
class ClassOptions:
    sections: list[str]
    academic_sessions: list[str]
    default_academic_session: str


@dataclass(frozen=True, slots=True)
class CreatedClass:
    id: UUID
    code: str


@dataclass(frozen=True, slots=True)
class ClassWriteRequest:
    name: str
    year_group: str | None
    section: str | None
    academic_session: str | None
    capacity: int | None
    subjects: list[str] | None = None
    #: Which fields the caller actually sent, mirroring pydantic's
    #: `model_fields_set` - a PATCH that omits "section" must leave it alone,
    #: while one that sends `"section": null` must clear it, and only this
    #: tells the two apart.
    fields_set: frozenset[str] = field(default_factory=frozenset)


@dataclass(frozen=True, slots=True)
class ClassRejection:
    index: int
    field: str
    value: str
    reason: str


@dataclass(frozen=True, slots=True)
class BulkClassResult:
    created: list[CreatedClass] = field(default_factory=list)
    rejected: list[ClassRejection] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class UnfinishedClassCheck:
    student_id: UUID
    student_name: str
    lesson_id: UUID
    lesson_title: str
    check_position: int
    resumable_until: datetime
