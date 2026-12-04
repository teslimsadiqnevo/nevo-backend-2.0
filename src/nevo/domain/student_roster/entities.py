from dataclasses import dataclass, field
from datetime import date, datetime
from uuid import UUID

from nevo.domain.accounts.age_bands import AgeBand
from nevo.domain.accounts.vocabulary import UserStatus


@dataclass(frozen=True, slots=True)
class StudentSummary:
    id: UUID
    name: str
    guardian_names: list[str]
    login_identifier: str | None
    admission_number: str | None
    status: UserStatus
    age_band: AgeBand | None


@dataclass(frozen=True, slots=True)
class GuardianInfo:
    parent_link_id: UUID
    name: str | None
    relationship: str | None
    primary_contact: bool
    account_created: bool
    last_active_at: datetime | None


@dataclass(frozen=True, slots=True)
class StudentDetail:
    id: UUID
    enrolled_at: datetime | None
    added_by_user_id: UUID | None
    added_by_name: str | None
    removed_at: datetime | None
    guardians: list[GuardianInfo]
    date_of_birth: date | None
    first_name: str | None
    last_name: str | None
    login_identifier: str | None
    admission_number: str | None
    email: str | None
    status: UserStatus
    age_band: AgeBand | None
    class_ids: list[UUID]
    first_use: bool


@dataclass(frozen=True, slots=True)
class StudentSignInDetail:
    student_id: UUID
    first_name: str | None
    last_name: str | None
    admission_number: str
    school_code: str
    class_id: UUID | None
    class_name: str | None


@dataclass(frozen=True, slots=True)
class EnrollStudentRequest:
    first_name: str
    last_name: str
    class_id: UUID
    admission_number: str
    age_band: AgeBand | None
    date_of_birth: date | None
    parent_email: str | None


@dataclass(frozen=True, slots=True)
class EnrollmentResult:
    student_id: UUID
    login_identifier: str


@dataclass(frozen=True, slots=True)
class MoveResult:
    student_id: UUID
    class_id: UUID


@dataclass(frozen=True, slots=True)
class PinClearResult:
    student_id: UUID
    cleared_at: datetime
    already_cleared: bool
    class_ids: list[UUID] = field(default_factory=list)
