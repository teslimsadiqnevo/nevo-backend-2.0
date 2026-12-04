import hashlib
import logging
import secrets
from datetime import UTC, date, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from nevo.api.auth import PrincipalDependency
from nevo.api.consent_summary import empty_consent_summary, student_consent_summaries
from nevo.api.dependencies import DatabaseSession
from nevo.api.learning_support import refuse_last_holder_change
from nevo.api.product_common import (
    actor_user,
    covered_by_a_current_invoice,
    require_class_access,
    require_school_actor,
    require_student_access,
)
from nevo.api.response_models import (
    AcademicConfig,
    CamelResponse,
    ClassSummaryResponse,
    IdCodeResponse,
    IdNameResponse,
    NotificationPreferenceResponse,
    NotificationPreferencesWriteResponse,
    OpsFeedbackResponse,
    OpsOverviewResponse,
    PersonalSettingsResponse,
    PinClearedResponse,
    SchoolOverviewResponse,
    SchoolResponse,
    StudentDetailResponse,
    StudentEnrollmentResponse,
    StudentMoveResponse,
    StudentSummaryResponse,
    TeacherDetailResponse,
    TeacherSummaryResponse,
)
from nevo.domain.consent.entities import ConsentActor
from nevo.consent.errors import ConsentError
from nevo.consent.service import DEFAULT_REQUESTED_CONSENT
from nevo.db.models.account import Class, School, StudentClassEnrollment, User
from nevo.db.models.auth import AuthAuditEvent, AuthSession
from nevo.db.models.consent import ParentLink
from nevo.db.models.permission import Admin
from nevo.db.models.product import (
    DpaAcceptance,
    EnrollmentHistory,
)
from nevo.db.models.signal_event import LessonSession
from nevo.db.models.teacher_assignment import TeacherClassAssignment
from nevo.domain.accounts.age_bands import (
    AgeBand,
    band_for_date_of_birth,
    coerce_band,
)
from nevo.class_roster.errors import ClassNotFoundError, DuplicateClassError
from nevo.class_roster.service import ClassRosterService
from nevo.domain.class_roster.entities import ClassWriteRequest
from nevo.domain.accounts.vocabulary import (
    AuthMethod,
    UserRole,
    UserStatus,
)
from nevo.domain.consent.vocabulary import ParentContactMethod
from nevo.domain.permissions.vocabulary import AdminAccessLevel
from nevo.feedback.service import FeedbackService
from nevo.notification_inbox.errors import NotificationNotFoundError
from nevo.notification_inbox.service import NotificationInboxService
from nevo.personal_settings.errors import LearningStyleNotStoredError
from nevo.personal_settings.service import PersonalSettingsService
from nevo.retention.anonymisation import anonymise_student
from nevo.domain.school_profile.entities import DpaAcceptanceRecord, SchoolProfile
from nevo.domain.teacher_directory.entities import LearningSupportMetadata
from nevo.school_profile.errors import SchoolNotFoundError
from nevo.school_profile.service import SchoolProfileService
from nevo.teacher_directory.errors import TeacherNotFoundError
from nevo.teacher_directory.service import TeacherDirectoryService
from nevo.subjects.resolution import (
    set_class_subjects,
    subjects_for_class,
    subjects_for_classes,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1", tags=["school administration"])
SearchQuery = Annotated[str | None, Query(max_length=100)]
ClassFilter = Annotated[UUID | None, Query(alias="classId")]
InactiveFilter = Annotated[bool, Query(alias="includeInactive")]


def get_personal_settings_service(request: Request) -> PersonalSettingsService:
    service = getattr(request.app.state, "personal_settings_service", None)
    if not isinstance(service, PersonalSettingsService):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "service_unavailable",
                "message": "Settings are temporarily unavailable.",
            },
        )
    return service


PersonalSettingsServiceDependency = Annotated[
    PersonalSettingsService,
    Depends(get_personal_settings_service),
]


def get_feedback_service(request: Request) -> FeedbackService:
    service = getattr(request.app.state, "feedback_service", None)
    if not isinstance(service, FeedbackService):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "service_unavailable",
                "message": "Feedback is temporarily unavailable.",
            },
        )
    return service


FeedbackServiceDependency = Annotated[
    FeedbackService,
    Depends(get_feedback_service),
]


def get_school_profile_service(request: Request) -> SchoolProfileService:
    service = getattr(request.app.state, "school_profile_service", None)
    if not isinstance(service, SchoolProfileService):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "service_unavailable",
                "message": "School settings are temporarily unavailable.",
            },
        )
    return service


SchoolProfileServiceDependency = Annotated[
    SchoolProfileService,
    Depends(get_school_profile_service),
]


def get_teacher_directory_service(request: Request) -> TeacherDirectoryService:
    service = getattr(request.app.state, "teacher_directory_service", None)
    if not isinstance(service, TeacherDirectoryService):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "service_unavailable",
                "message": "Teachers are temporarily unavailable.",
            },
        )
    return service


TeacherDirectoryServiceDependency = Annotated[
    TeacherDirectoryService,
    Depends(get_teacher_directory_service),
]


def get_notification_inbox_service(request: Request) -> NotificationInboxService:
    service = getattr(request.app.state, "notification_inbox_service", None)
    if not isinstance(service, NotificationInboxService):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "service_unavailable",
                "message": "Notifications are temporarily unavailable.",
            },
        )
    return service


NotificationInboxServiceDependency = Annotated[
    NotificationInboxService,
    Depends(get_notification_inbox_service),
]


def get_class_roster_service(request: Request) -> ClassRosterService:
    service = getattr(request.app.state, "class_roster_service", None)
    if not isinstance(service, ClassRosterService):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "service_unavailable",
                "message": "Classes are temporarily unavailable.",
            },
        )
    return service


ClassRosterServiceDependency = Annotated[
    ClassRosterService,
    Depends(get_class_roster_service),
]


class StudentSignInDetailResponse(CamelResponse):
    student_id: UUID
    first_name: str | None
    last_name: str | None
    admission_number: str
    school_code: str
    class_id: UUID | None = None
    class_name: str | None = None


class SchoolPatch(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    name: str | None = Field(default=None, min_length=2, max_length=255)
    profile: dict[str, object] | None = None
    #: Validated rather than waved through: billing reads termStartDates, and
    #: an unreadable date there used to be swallowed with a log line, which
    #: meant a school was invoiced on dates it had not chosen.
    academic_config: AcademicConfig | None = Field(default=None, alias="academicConfig")
    retention_policy: str | None = Field(
        default=None,
        alias="retentionPolicy",
        pattern="^(contract|contract_plus_3_years|contract_plus_7_years)$",
    )


class ClassWrite(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    name: str = Field(min_length=1, max_length=255)
    #: Read from the name ("JSS 2A" is JSS 2, section A) when not sent, so the
    #: console's one-field create still files a class under its year group.
    year_group: str | None = Field(default=None, alias="yearGroup", max_length=20)
    section: str | None = Field(default=None, max_length=20)
    #: Defaults to the school year the request falls in. A school creating
    #: next year's classes early sends the session it means.
    academic_session: str | None = Field(
        default=None,
        alias="academicSession",
        max_length=20,
    )
    capacity: int | None = Field(default=None, gt=0, le=500)
    #: What this class is taught, stated rather than derived. Sending a list
    #: replaces whatever was derived from assigned lessons; sending an empty
    #: list goes back to deriving them.
    subjects: list[Annotated[str, Field(min_length=1, max_length=80)]] | None = Field(
        default=None,
        max_length=20,
    )


class BulkClassWrite(BaseModel):
    """The year-group grid: a screen's worth of classes in one call."""

    model_config = ConfigDict(populate_by_name=True)

    classes: list[ClassWrite] = Field(min_length=1, max_length=200)


class ClassRejection(CamelResponse):
    """Why one class in a bulk create was not made.

    Per row, with the value that caused it, because a school creating thirty
    classes will not notice a count of failures - and did not, when an import
    of four hundred children reported only that some rows failed.
    """

    index: int
    field: str
    value: str
    reason: str


class BulkClassResponse(CamelResponse):
    created: list[IdCodeResponse]
    rejected: list[ClassRejection]


class StudentEnroll(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    first_name: str = Field(alias="firstName", min_length=1, max_length=100)
    last_name: str = Field(alias="lastName", min_length=1, max_length=100)
    class_id: UUID = Field(alias="classId")
    #: The school's own Student ID or Admission Number, and how this child
    #: signs in. Any string: Nigerian schools format these completely
    #: differently, so only uniqueness within the school is checked.
    #:
    #: Required, because a child without one cannot identify themselves at the
    #: door. SCRUM-202.
    admission_number: Annotated[str, Field(alias="admissionNumber", min_length=1, max_length=60)]
    #: Optional and rarely needed: the band is derived from the date of birth
    #: below, which is the better source. Accepted only as a fallback for a
    #: school that has an age but not a birthday to hand. SCRUM-175, ask B5.
    age_band: AgeBand | None = Field(default=None, alias="ageBand")
    #: The school's own record of when the child was born.
    #:
    #: Optional, because a school office mid-term may not have it to hand and
    #: refusing the enrolment over it would keep a child out of lessons. But
    #: it is the school's half of the two-point age check - the parent
    #: confirms the other half - so a child enrolled without one cannot have
    #: that check done until it is filled in.
    date_of_birth: date | None = Field(default=None, alias="dateOfBirth")
    #: Where this child's consent request is sent.
    #:
    #: Email only on this path, deliberately. A proprietor enrolling one child
    #: mid-term should not have to go and find a parent's full name first, and
    #: the parent supplies their own name at consent - which is better evidence
    #: than a name a school transcribed. The roster CSV asks for both because
    #: a school filling that file already has them to hand.
    #:
    #: This was briefly removed on the advice that a contact we do not yet act
    #: on should not be stored. That was wrong: consent gates activation, so
    #: the address has a purpose the moment it is entered.
    parent_email: EmailStr | None = Field(default=None, alias="parentEmail")

    @field_validator("date_of_birth")
    @classmethod
    def _not_in_the_future(cls, value: date | None) -> date | None:
        if value is not None and value > datetime.now(UTC).date():
            raise ValueError("A date of birth cannot be in the future.")
        return value


class StudentMove(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    class_id: UUID = Field(alias="classId")


class FeedbackRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    feedback_type: str = Field(alias="type", min_length=1, max_length=40)
    note: str = Field(min_length=1, max_length=5000)
    context: str = Field(default="unknown", max_length=120)


class PreferenceWrite(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    # Deliberately a string, not the enum: an unknown category has to reach
    # the handler so it can be rejected on its own line. Typed on the way out.
    category: str = Field(min_length=1, max_length=80)
    in_app: bool = Field(alias="inApp")
    email: bool


#: One row per category, so the natural bound is the vocabulary itself plus
#: room for a client that repeats one. Unbounded, this was a query per row.
PreferenceWriteList = Annotated[list[PreferenceWrite], Field(max_length=50)]


class PersonalSettingsWrite(BaseModel):
    #: Merged into what is already stored, not swapped for it. Two clients
    #: hold different partial views of the same bag, so a replacing write
    #: means whichever saved last erases the other's keys. Send a key as null
    #: to remove it.
    preferences: dict[str, object] = Field(default_factory=dict)


class SchoolNarrativeResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    headline: str
    summary: str
    highlights: list[str]
    generated_at: datetime = Field(alias="generatedAt")
    source: Literal["live_school_data"] = "live_school_data"


class DpaAcceptanceRequest(BaseModel):
    version: str = Field(min_length=1, max_length=40)


class DpaAcceptanceResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: UUID
    school_id: UUID = Field(alias="schoolId")
    version: str
    accepted_by_user_id: UUID = Field(alias="acceptedByUserId")
    accepted_by_name: str = Field(alias="acceptedByName")
    accepted_at: datetime = Field(alias="acceptedAt")


DPA_CURRENT_VERSION = "2026-10"


class DpaAgreementResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    version: str
    school_id: UUID = Field(alias="schoolId")
    school_name: str = Field(alias="schoolName")
    school_address: str | None = Field(alias="schoolAddress")
    contract_start: datetime | None = Field(alias="contractStart")
    contract_end: datetime | None = Field(alias="contractEnd")
    controller: str = "The school"
    processor: str = "Nevo Learning Limited"
    summary: list[str]


def _name(user: User) -> str:
    return " ".join(part for part in (user.first_name, user.last_name) if part) or "Nevo user"


def _school_payload(school: SchoolProfile) -> dict[str, object]:
    return {
        "id": str(school.id),
        "name": school.name,
        "code": school.code,
        "slug": school.slug,
        "profile": school.profile,
        "academicConfig": school.academic_config,
        "retentionPolicy": school.retention_policy,
        "retentionDays": school.retention_days,
        "schoolType": school.school_type,
        "foundingPartner": school.founding_partner,
        "adminSeatLimit": school.admin_seat_limit,
        # When the school record last changed, so a console can show whether
        # what it is displaying is current rather than implying it is. The
        # column already existed on TimestampMixin; only the read was missing.
        # Part of T19, 19 November.
        "updatedAt": school.updated_at,
    }


async def _require_senior_school_admin(
    session: AsyncSession,
    principal: object,
) -> User:
    user = await require_school_actor(
        session,
        principal,
        roles={UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN},
    )
    level = await session.scalar(select(Admin.access_level).where(Admin.user_id == user.id))
    if level is not AdminAccessLevel.SENIOR:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "senior_admin_required",
                "message": "A senior administrator manages school settings.",
            },
        )
    return user


@router.get("/school", response_model=SchoolResponse)
async def school_detail(
    principal: PrincipalDependency,
    session: DatabaseSession,
    school_profile: SchoolProfileServiceDependency,
) -> dict[str, object]:
    user = await require_school_actor(session, principal)
    try:
        school = await school_profile.get(user.school_id)
    except SchoolNotFoundError as error:
        raise HTTPException(status_code=404, detail="School not found") from error
    return _school_payload(school)


@router.get(
    "/settings/school",
    response_model=SchoolResponse,
    responses={403: {"description": "senior_admin_required"}},
)
async def school_settings(
    principal: PrincipalDependency,
    session: DatabaseSession,
    school_profile: SchoolProfileServiceDependency,
):
    user = await _require_senior_school_admin(session, principal)
    try:
        school = await school_profile.get(user.school_id)
    except SchoolNotFoundError as error:
        raise HTTPException(status_code=404, detail="School not found") from error
    return _school_payload(school)


@router.patch("/school", response_model=SchoolResponse)
async def update_school(
    payload: SchoolPatch,
    principal: PrincipalDependency,
    session: DatabaseSession,
    school_profile: SchoolProfileServiceDependency,
) -> dict[str, object]:
    user = await _require_senior_school_admin(session, principal)
    changes = payload.model_dump(exclude_unset=True)
    if "academic_config" in changes and payload.academic_config is not None:
        # Dumped in JSON mode so the dates land as ISO strings, which is what
        # billing parses them back out of.
        changes["academic_config"] = payload.academic_config.model_dump(
            mode="json",
            by_alias=False,
        )
    try:
        school = await school_profile.update(user.school_id, changes)
    except SchoolNotFoundError as error:
        raise HTTPException(status_code=404, detail="School not found") from error
    return _school_payload(school)


@router.get("/school/overview", response_model=SchoolOverviewResponse)
async def school_overview(
    principal: PrincipalDependency,
    session: DatabaseSession,
    school_profile: SchoolProfileServiceDependency,
) -> dict[str, object]:
    """Roster headcounts for this school.

    Students are reported active and invited separately. A plan-cost screen
    multiplies a headcount by a rate, and whether a student who was invited
    but has never signed in should be billed is a commercial decision - not
    one this endpoint should make silently by returning a single total.
    """
    user = await require_school_actor(session, principal)
    overview = await school_profile.overview(user.school_id)
    return {
        "schoolId": str(overview.school_id),
        "counts": {
            "activeStudents": overview.active_students,
            "invitedStudents": overview.invited_students,
            "teachers": overview.teachers,
            "sencoAdmins": overview.senco_admins,
            "otherAdmins": overview.other_admins,
            "classes": overview.classes,
        },
        "period": "current",
        "classActivity": [
            {
                "classId": activity.class_id,
                "className": activity.class_name,
                "lastActivityAt": activity.last_activity_at,
            }
            for activity in overview.class_activity
        ],
    }


@router.get("/school/narrative", response_model=SchoolNarrativeResponse)
async def school_narrative(
    principal: PrincipalDependency,
    session: DatabaseSession,
    school_profile: SchoolProfileServiceDependency,
) -> SchoolNarrativeResponse:
    actor = await require_school_actor(
        session,
        principal,
        roles={UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN},
    )
    narrative = await school_profile.narrative_counts(actor.school_id)
    student_count = narrative.active_student_count
    class_count = narrative.active_class_count
    sessions_count = narrative.lesson_session_count
    highlights = [
        f"{student_count} active learner{'s' if student_count != 1 else ''}",
        f"{class_count} active class{'es' if class_count != 1 else ''}",
        f"{sessions_count} lesson session{'s' if sessions_count != 1 else ''} recorded",
    ]
    return SchoolNarrativeResponse(
        headline="Your school at a glance",
        summary=(
            f"Your school currently supports {student_count} active learners across "
            f"{class_count} active classes. Nevo has recorded {sessions_count} lesson "
            "sessions so far."
        ),
        highlights=highlights,
        generatedAt=datetime.now(UTC),
    )


def _dpa_response(record: DpaAcceptanceRecord) -> DpaAcceptanceResponse:
    return DpaAcceptanceResponse(
        id=record.id,
        schoolId=record.school_id,
        version=record.version,
        acceptedByUserId=record.accepted_by_user_id,
        acceptedByName=record.accepted_by_name,
        acceptedAt=record.accepted_at,
    )


@router.get("/school/dpa-acceptance", response_model=DpaAcceptanceResponse | None)
async def current_dpa_acceptance(
    principal: PrincipalDependency,
    session: DatabaseSession,
    school_profile: SchoolProfileServiceDependency,
) -> DpaAcceptanceResponse | None:
    actor = await require_school_actor(
        session,
        principal,
        roles={UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN},
    )
    record = await school_profile.current_dpa_acceptance(actor.school_id)
    return _dpa_response(record) if record else None


@router.get("/school/dpa-agreement", response_model=DpaAgreementResponse)
async def current_dpa_agreement(
    principal: PrincipalDependency,
    session: DatabaseSession,
    school_profile: SchoolProfileServiceDependency,
) -> DpaAgreementResponse:
    actor = await require_school_actor(
        session,
        principal,
        roles={UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN},
    )
    try:
        school = await school_profile.get(actor.school_id)
    except SchoolNotFoundError as error:
        raise HTTPException(status_code=404, detail="School not found") from error
    profile = school.profile if isinstance(school.profile, dict) else {}
    raw_address = profile.get("address")
    if isinstance(raw_address, dict):
        address = (
            ", ".join(str(value).strip() for value in raw_address.values() if str(value).strip())
            or None
        )
    else:
        address = str(raw_address).strip() if raw_address else None
    return DpaAgreementResponse(
        version=DPA_CURRENT_VERSION,
        schoolId=school.id,
        schoolName=school.name,
        schoolAddress=address,
        contractStart=school.contract_start,
        contractEnd=school.contract_end,
        summary=[
            "The school remains the data controller for its learners and staff.",
            "Nevo processes school data only to provide the contracted learning service.",
            (
                "Access, retention, deletion and subprocessors follow the "
                "school's configured agreement."
            ),
        ],
    )


@router.post(
    "/school/dpa-acceptance",
    response_model=DpaAcceptanceResponse,
    status_code=status.HTTP_201_CREATED,
)
async def accept_dpa(
    payload: DpaAcceptanceRequest,
    principal: PrincipalDependency,
    session: DatabaseSession,
    school_profile: SchoolProfileServiceDependency,
) -> DpaAcceptanceResponse:
    actor = await require_school_actor(
        session,
        principal,
        roles={UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN},
    )
    record = await school_profile.accept_dpa(
        school_id=actor.school_id,
        version=payload.version.strip(),
        accepted_by_user_id=actor.id,
        accepted_at=datetime.now(UTC),
    )
    return _dpa_response(record)


class ClassOptionsResponse(CamelResponse):
    """What the class form's two pickers offer. S5 R10."""

    #: A to F, then any other section this school already uses.
    sections: list[str]
    #: Last year, this year and next, then any other year this school's
    #: classes are filed under; newest first.
    academic_sessions: list[str]
    #: The year new classes default to: the school's own (L75) or today's.
    default_academic_session: str


def _school_of(user: User) -> UUID:
    """The actor's school, narrowed.

    require_school_actor has already established there is one; the column is
    nullable because a Nevo-side account has no school, and that account cannot
    reach these routes. Raising rather than asserting so a wrong turn is a 403
    and not a 500.
    """

    if user.school_id is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "school_context_required",
                "message": "This action belongs to a school account.",
            },
        )
    return user.school_id


def _class_write_request(payload: ClassWrite) -> ClassWriteRequest:
    return ClassWriteRequest(
        name=payload.name,
        year_group=payload.year_group,
        section=payload.section,
        academic_session=payload.academic_session,
        capacity=payload.capacity,
        subjects=payload.subjects,
        fields_set=frozenset(payload.model_fields_set),
    )


def _duplicate_class_detail(error: DuplicateClassError) -> dict[str, object]:
    return {
        "code": "class_already_exists",
        "message": error.public_message,
        "classId": str(error.existing_id),
        "name": error.attempted_name,
        "academicSession": error.existing_academic_session,
    }


@router.get("/classes/options", response_model=ClassOptionsResponse)
async def class_options(
    principal: PrincipalDependency,
    session: DatabaseSession,
    class_roster: ClassRosterServiceDependency,
) -> ClassOptionsResponse:
    """Option lists for a class's section and academic session. S5 R10."""

    user = await require_school_actor(session, principal)
    options = await class_roster.class_options(_school_of(user))
    return ClassOptionsResponse(
        sections=options.sections,
        academic_sessions=options.academic_sessions,
        default_academic_session=options.default_academic_session,
    )


@router.get("/classes", response_model=list[ClassSummaryResponse])
async def list_classes(
    principal: PrincipalDependency,
    session: DatabaseSession,
    class_roster: ClassRosterServiceDependency,
    include_archived: bool = Query(False, alias="includeArchived"),
) -> list[dict[str, object]]:
    user = await require_school_actor(session, principal)
    classes = await class_roster.list_classes(
        _school_of(user), include_archived=include_archived
    )
    return [
        {
            "id": str(item.id),
            "name": item.name,
            "code": item.code,
            "yearGroup": item.year_group,
            "section": item.section,
            "academicSession": item.academic_session,
            "term": item.term,
            "capacity": item.capacity,
            "source": item.source,
            "subjects": item.subjects,
            "studentCount": item.student_count,
            "teachers": [
                {"id": str(teacher.id), "name": teacher.name, "role": teacher.role}
                for teacher in item.teachers
            ],
            "teacherCount": len(item.teachers),
            "archivedAt": item.archived_at,
        }
        for item in classes
    ]


@router.post("/classes", response_model=IdCodeResponse, status_code=status.HTTP_201_CREATED)
async def create_class(
    payload: ClassWrite,
    principal: PrincipalDependency,
    session: DatabaseSession,
    class_roster: ClassRosterServiceDependency,
) -> dict[str, object]:
    user = await require_school_actor(
        session, principal, roles={UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN}
    )
    try:
        created = await class_roster.create_class(
            _school_of(user), _class_write_request(payload), created_by_user_id=user.id
        )
    except DuplicateClassError as error:
        # Named rather than reported as a status, because a school told only
        # that something conflicted has nowhere to go.
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=_duplicate_class_detail(error),
        ) from error
    return {"id": str(created.id), "code": created.code}


@router.post(
    "/classes/bulk",
    response_model=BulkClassResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_classes(
    payload: BulkClassWrite,
    principal: PrincipalDependency,
    session: DatabaseSession,
    class_roster: ClassRosterServiceDependency,
) -> BulkClassResponse:
    """The year-group grid: a screen's worth of classes at once.

    A class already there is rejected by name rather than failing the call, so
    an administrator who adds JSS 3C to a grid of classes that already exist
    gets JSS 3C, not an error and nothing.
    """

    user = await require_school_actor(
        session, principal, roles={UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN}
    )
    result = await class_roster.create_classes(
        _school_of(user),
        [_class_write_request(item) for item in payload.classes],
        created_by_user_id=user.id,
    )
    return BulkClassResponse(
        created=[
            IdCodeResponse(id=item.id, code=item.code) for item in result.created
        ],
        rejected=[
            ClassRejection(
                index=item.index, field=item.field, value=item.value, reason=item.reason
            )
            for item in result.rejected
        ],
    )


@router.patch("/classes/{class_id}", response_model=IdNameResponse)
async def update_class(
    class_id: UUID,
    payload: ClassWrite,
    principal: PrincipalDependency,
    session: DatabaseSession,
    class_roster: ClassRosterServiceDependency,
) -> dict[str, object]:
    user = await require_school_actor(
        session, principal, roles={UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN}
    )
    await require_class_access(session, user, class_id)
    try:
        updated_id, updated_name = await class_roster.update_class(
            _school_of(user), class_id, _class_write_request(payload), created_by_user_id=user.id
        )
    except ClassNotFoundError as error:
        raise HTTPException(status_code=404, detail="Class not found") from error
    return {"id": str(updated_id), "name": updated_name}


@router.get("/classes/{class_id}", response_model=ClassSummaryResponse)
async def class_detail(
    class_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    class_roster: ClassRosterServiceDependency,
) -> dict[str, object]:
    actor = await require_school_actor(session, principal)
    await require_class_access(session, actor, class_id)
    try:
        detail = await class_roster.class_detail(_school_of(actor), class_id)
    except ClassNotFoundError as error:
        raise HTTPException(status_code=404, detail="Class not found") from error
    return {
        "id": str(detail.id),
        "name": detail.name,
        "code": detail.code,
        "yearGroup": detail.year_group,
        # This route answered with neither of these, so a detail view read as
        # a class with no year and no term while the list beside it showed
        # both. T11.
        "section": detail.section,
        "academicSession": detail.academic_session,
        "term": detail.term,
        "source": detail.source,
        "subjects": detail.subjects,
        "studentCount": detail.student_count,
        "archivedAt": detail.archived_at,
    }


@router.post("/classes/{class_id}/archive", status_code=204)
async def archive_class(
    class_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    class_roster: ClassRosterServiceDependency,
) -> None:
    user = await require_school_actor(
        session, principal, roles={UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN}
    )
    await require_class_access(session, user, class_id)
    try:
        await class_roster.archive_class(_school_of(user), class_id)
    except ClassNotFoundError as error:
        raise HTTPException(status_code=404, detail="Class not found") from error


@router.post("/classes/{class_id}/restore", status_code=204)
async def restore_class(
    class_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    class_roster: ClassRosterServiceDependency,
) -> None:
    user = await require_school_actor(
        session, principal, roles={UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN}
    )
    await require_class_access(session, user, class_id)
    try:
        await class_roster.restore_class(_school_of(user), class_id)
    except ClassNotFoundError as error:
        raise HTTPException(status_code=404, detail="Class not found") from error


def _learning_support_payload(metadata: LearningSupportMetadata | None) -> dict[str, object]:
    if metadata is None:
        return {"learningSupport": False}
    return {
        "learningSupport": True,
        "learningSupportGrantedAt": metadata.granted_at,
        "learningSupportGrantedBy": metadata.granted_by_user_id,
        "learningSupportGrantedByName": metadata.granted_by_name,
    }


@router.get("/teachers", response_model=list[TeacherSummaryResponse])
async def list_teachers(
    principal: PrincipalDependency,
    session: DatabaseSession,
    teacher_directory: TeacherDirectoryServiceDependency,
    search: SearchQuery = None,
) -> list[dict[str, object]]:
    actor = await require_school_actor(session, principal)
    teachers = await teacher_directory.list_teachers(actor.school_id, search=search)
    return [
        {
            "id": str(item.id),
            "name": " ".join(part for part in (item.first_name, item.last_name) if part)
            or "Nevo user",
            "firstName": item.first_name,
            "lastName": item.last_name,
            "email": item.email,
            "status": item.status,
            "classCount": item.class_count,
            "teaches": item.teaches,
            "subjects": item.subjects,
            "lastActiveAt": item.last_active_at,
            **_learning_support_payload(item.learning_support),
        }
        for item in teachers
    ]


@router.get("/teachers/{teacher_id}", response_model=TeacherDetailResponse)
async def teacher_detail(
    teacher_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    teacher_directory: TeacherDirectoryServiceDependency,
) -> dict[str, object]:
    actor = await require_school_actor(session, principal)
    try:
        teacher = await teacher_directory.get_teacher(actor.school_id, teacher_id)
    except TeacherNotFoundError as error:
        raise HTTPException(status_code=404, detail="Teacher not found") from error
    return {
        "id": str(teacher.id),
        "name": " ".join(part for part in (teacher.first_name, teacher.last_name) if part)
        or "Nevo user",
        "firstName": teacher.first_name,
        "lastName": teacher.last_name,
        "email": teacher.email,
        "status": teacher.status,
        "classIds": [str(item) for item in teacher.class_ids],
        "classCount": teacher.class_count,
        "lastActiveAt": teacher.last_active_at,
        "subjects": teacher.subjects,
        **_learning_support_payload(teacher.learning_support),
    }


@router.post(
    "/teachers/{teacher_id}/revoke",
    status_code=204,
    responses={409: {"description": "The final Learning Support holder cannot be deactivated"}},
)
async def revoke_teacher(
    teacher_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> None:
    actor = await require_school_actor(
        session, principal, roles={UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN}
    )
    teacher = await session.get(User, teacher_id)
    if (
        teacher is None
        or teacher.school_id != actor.school_id
        or teacher.role is not UserRole.TEACHER
    ):
        raise HTTPException(status_code=404, detail="Teacher not found")
    await refuse_last_holder_change(
        session,
        school_id=actor.school_id,
        user_id=teacher.id,
        operation="deactivate_staff",
    )
    teacher.status = UserStatus.DEACTIVATED
    teacher.deactivated_at = datetime.now(UTC)
    await session.execute(
        update(AuthSession)
        .where(AuthSession.user_id == teacher.id, AuthSession.revoked_at.is_(None))
        .values(revoked_at=datetime.now(UTC), revocation_reason="admin_revoked")
    )
    await session.commit()


@router.post("/teachers/{teacher_id}/restore", status_code=204)
async def restore_teacher(
    teacher_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    teacher_directory: TeacherDirectoryServiceDependency,
) -> None:
    actor = await require_school_actor(
        session, principal, roles={UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN}
    )
    try:
        await teacher_directory.restore_teacher(actor.school_id, teacher_id)
    except TeacherNotFoundError as error:
        raise HTTPException(status_code=404, detail="Teacher not found") from error


@router.get("/students", response_model=list[StudentSummaryResponse])
async def list_students(
    principal: PrincipalDependency,
    session: DatabaseSession,
    class_id: ClassFilter = None,
    include_inactive: InactiveFilter = False,
) -> list[dict[str, object]]:
    actor = await require_school_actor(session, principal)
    query = select(User).where(
        User.school_id == actor.school_id,
        User.role == UserRole.STUDENT,
    )
    if not include_inactive:
        query = query.where(User.status != UserStatus.DEACTIVATED)
    if class_id:
        await require_class_access(session, actor, class_id)
        query = query.join(StudentClassEnrollment).where(
            StudentClassEnrollment.class_id == class_id
        )
    students = (await session.scalars(query.order_by(User.first_name))).all()
    consent = await student_consent_summaries(session, (item.id for item in students))
    guardians = await _guardian_names(session, [item.id for item in students])
    return [
        {
            "id": str(item.id),
            "name": _name(item),
            "guardianNames": guardians.get(item.id, []),
            "loginIdentifier": item.login_identifier,
            "admissionNumber": item.admission_number,
            "status": item.status.value,
            "ageBand": coerce_band(item.age_band, item.date_of_birth),
            "consent": consent.get(item.id, empty_consent_summary()),
        }
        for item in students
    ]


async def _guardian_names(session: AsyncSession, student_ids: list[UUID]) -> dict[UUID, list[str]]:
    """Each child's guardians by name, oldest link first. L48."""

    from nevo.db.models.consent import ParentLink

    if not student_ids:
        return {}
    parent = aliased(User)
    rows = await session.execute(
        select(ParentLink.student_id, ParentLink.parent_name, parent.first_name, parent.last_name)
        .outerjoin(parent, parent.id == ParentLink.parent_id)
        .where(ParentLink.student_id.in_(student_ids))
        .order_by(ParentLink.created_at)
    )
    found: dict[UUID, list[str]] = {}
    for student_id, entered, first, last in rows:
        own = " ".join(part.strip() for part in (first, last) if part and part.strip())
        name = own or " ".join((entered or "").split())
        if name and name not in found.setdefault(student_id, []):
            found[student_id].append(name)
    return found


@router.post(
    "/students",
    response_model=StudentEnrollmentResponse,
    status_code=status.HTTP_201_CREATED,
)
async def enroll_student(
    payload: StudentEnroll,
    principal: PrincipalDependency,
    session: DatabaseSession,
    request: Request,
) -> dict[str, object]:
    actor = await require_school_actor(
        session, principal, roles={UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN}
    )
    await require_class_access(session, actor, payload.class_id)
    # Students have no email and never will: the credential is a PIN and the
    # identity is the school's own admission number. SCRUM-202.
    admission_number = " ".join(payload.admission_number.split())
    taken = await session.scalar(
        select(User.id).where(
            User.school_id == actor.school_id,
            func.lower(User.admission_number) == admission_number.casefold(),
        )
    )
    if taken is not None:
        # Unique within the school, not globally: another school's 2024/001 is
        # a different child and does not block this one.
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "admission_number_in_use",
                "message": (
                    f"{admission_number} already belongs to a learner at this school. "
                    "Two children cannot share one, because it is how each of them signs in."
                ),
            },
        )
    # Kept as the internal handle. The child never reads or types it; their
    # admission number is what they sign in with.
    identifier = f"NV-{secrets.token_hex(3).upper()}"
    may_start = await covered_by_a_current_invoice(session, actor.school_id)
    student = User(
        school_id=actor.school_id,
        role=UserRole.STUDENT,
        auth_method=AuthMethod.PIN,
        first_name=payload.first_name,
        admission_number=admission_number,
        last_name=payload.last_name,
        login_identifier=identifier,
        # Derived from the date of birth where there is one, since that is the
        # fact the school actually holds and it stays true as the child ages.
        age_band=(band_for_date_of_birth(payload.date_of_birth) or payload.age_band),
        date_of_birth=payload.date_of_birth,
        status=UserStatus.ACTIVE if may_start else UserStatus.INVITED,
        added_by_user_id=actor.id,
    )
    session.add(student)
    await session.flush()
    session.add(StudentClassEnrollment(student_id=student.id, class_id=payload.class_id))
    if payload.parent_email:
        # Recorded now so the consent request has somewhere to go. The name is
        # left for the parent to supply when they answer: theirs is the version
        # the consent record should hold, and asking a proprietor to find it
        # first is what kept this field off the screen.
        session.add(
            ParentLink(
                school_id=actor.school_id,
                student_id=student.id,
                parent_name="",
                parent_contact=str(payload.parent_email).casefold(),
                contact_method=ParentContactMethod.EMAIL,
            )
        )
    session.add(
        EnrollmentHistory(
            student_id=student.id,
            to_class_id=payload.class_id,
            action="enrolled",
            actor_user_id=actor.id,
        )
    )
    try:
        await session.commit()
    except IntegrityError as error:
        # Two enrolments for the same address can both pass the check above
        # before either commits. The loser is a duplicate, not a fault.
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "email_already_in_use",
                "message": "That email address already belongs to a Nevo account.",
            },
        ) from error
    consent_requested = await _ask_this_parent_now(
        request,
        actor=actor,
        student_id=student.id,
        parent_email=str(payload.parent_email) if payload.parent_email else None,
    )
    return {
        "id": str(student.id),
        "loginIdentifier": identifier,
        "consentRequested": consent_requested,
    }


async def _ask_this_parent_now(
    request: Request,
    *,
    actor: User,
    student_id: UUID,
    parent_email: str | None,
) -> bool:
    """Send the parent's consent request as part of adding the child.

    A class upload has always asked every parent it was given an address
    for. Adding one child did not: it recorded the address and left the
    asking as a separate step somebody had to remember.

    That is not only an inconsistency. Nothing starts the removal countdown
    until a request exists - the sweep works off invitations that expire
    unanswered - so a child nobody got round to asking about stayed on the
    roster, was billed on it, and could never start a lesson. Lydia's
    ruling of 6 November is that a school pays for children it can still
    act on, with the countdown as the backstop; this is what arms it.

    Enrolment has already committed by this point and is not undone if the
    request fails. The child is on the roster either way, and the response
    says whether the parent was asked so the screen can show the ones still
    needing it.
    """

    if not parent_email or actor.school_id is None:
        return False
    service = getattr(request.app.state, "consent_service", None)
    if service is None:
        logger.warning(
            "Parent consent not requested for student %s: consent service is not configured",
            student_id,
        )
        return False
    try:
        await service.request_parent_consent(
            ConsentActor(user_id=actor.id, school_id=actor.school_id),
            student_id=student_id,
            # The parent supplies their own name when they answer. Theirs is
            # the version the consent record should hold, and asking a
            # proprietor to find it first is what kept the field off the
            # screen.
            parent_name="",
            parent_contact=parent_email,
            contact_method=ParentContactMethod.EMAIL,
            consent_types=DEFAULT_REQUESTED_CONSENT,
        )
    except ConsentError:
        # A parent who has already refused for this child is not asked again,
        # which is the refusal doing its job rather than a fault here.
        logger.warning("Parent consent not requested for student %s", student_id, exc_info=True)
        return False
    except Exception:
        logger.exception("Parent consent request failed for student %s", student_id)
        return False
    return True


@router.get(
    "/students/sign-in-details",
    response_model=list[StudentSignInDetailResponse],
)
async def student_sign_in_details(
    principal: PrincipalDependency,
    session: DatabaseSession,
    class_id: ClassFilter = None,
) -> list[StudentSignInDetailResponse]:
    """Printable school code and Student IDs for active children."""
    actor = await require_school_actor(session, principal)
    school = await session.get(School, actor.school_id)
    if school is None:
        raise HTTPException(status_code=404, detail="School not found")
    query = (
        select(User, Class)
        .outerjoin(StudentClassEnrollment, StudentClassEnrollment.student_id == User.id)
        .outerjoin(Class, Class.id == StudentClassEnrollment.class_id)
        .where(
            User.school_id == actor.school_id,
            User.role == UserRole.STUDENT,
            User.status == UserStatus.ACTIVE,
            User.admission_number.is_not(None),
        )
    )
    if class_id is not None:
        await require_class_access(session, actor, class_id)
        query = query.where(Class.id == class_id)
    rows = (await session.execute(query.order_by(Class.name, User.first_name))).all()
    return [
        StudentSignInDetailResponse(
            student_id=student.id,
            first_name=student.first_name,
            last_name=student.last_name,
            admission_number=student.admission_number or "",
            school_code=school.school_code,
            class_id=school_class.id if school_class else None,
            class_name=school_class.name if school_class else None,
        )
        for student, school_class in rows
    ]


@router.get("/students/{student_id}", response_model=StudentDetailResponse)
async def student_detail(
    student_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> dict[str, object]:
    await require_student_access(session, principal, student_id)
    student = await session.get(User, student_id)
    if student is None:
        raise HTTPException(status_code=404, detail="Student not found")
    class_ids = (
        await session.scalars(
            select(StudentClassEnrollment.class_id).where(
                StudentClassEnrollment.student_id == student_id
            )
        )
    ).all()
    consent = await student_consent_summaries(session, [student.id])
    added_by = (
        await session.get(User, student.added_by_user_id) if student.added_by_user_id else None
    )
    return {
        "id": str(student.id),
        "enrolledAt": student.created_at,
        "addedByUserId": student.added_by_user_id,
        "addedByName": _name(added_by) if added_by is not None else None,
        "removedAt": _removed_at(student),
        "guardians": await _guardians(session, student.id),
        "dateOfBirth": student.date_of_birth,
        "firstName": student.first_name,
        "lastName": student.last_name,
        "loginIdentifier": student.login_identifier,
        "admissionNumber": student.admission_number,
        "email": student.email,
        "status": student.status.value,
        "ageBand": coerce_band(student.age_band, student.date_of_birth),
        "classIds": [str(item) for item in class_ids],
        "firstUse": student.is_first_use,
        "consent": consent.get(student.id, empty_consent_summary()),
    }


def _removed_at(student: User) -> datetime | None:
    """When the school removed this child, if it did. S31.

    Ending the purpose is removal; so is erasure. A plain deactivation is a
    pause, not a removal, and answers null here.
    """

    return student.purpose_ended_at or student.anonymised_at


async def _guardians(session: AsyncSession, student_id: UUID) -> list[dict[str, object]]:
    """Each guardian linked to the child, oldest link first. S31.

    The first link is the school's primary contact: it is the one the school
    entered with the child. Relationship comes from what the guardian gave on
    a consent record or their own invitation; null where neither says.
    """

    from nevo.db.models.account import ConsentRecord
    from nevo.db.models.auth import AuthSession
    from nevo.db.models.consent import GuardianInvitation, ParentLink

    links = list(
        await session.scalars(
            select(ParentLink)
            .where(ParentLink.student_id == student_id)
            .order_by(ParentLink.created_at, ParentLink.id)
        )
    )
    guardians: list[dict[str, object]] = []
    for index, link in enumerate(links):
        parent = await session.get(User, link.parent_id) if link.parent_id else None
        relationship = await session.scalar(
            select(ConsentRecord.parent_relationship)
            .where(
                ConsentRecord.consent_holder_parent_link_id == link.id,
                ConsentRecord.parent_relationship.is_not(None),
            )
            .limit(1)
        ) or await session.scalar(
            select(GuardianInvitation.guardian_relationship)
            .where(
                GuardianInvitation.student_id == student_id,
                func.lower(GuardianInvitation.contact) == link.parent_contact.lower(),
                GuardianInvitation.guardian_relationship.is_not(None),
            )
            .limit(1)
        )
        last_active = (
            await session.scalar(
                select(func.max(AuthSession.last_seen_at)).where(
                    AuthSession.user_id == link.parent_id
                )
            )
            if link.parent_id
            else None
        )
        own = " ".join(
            part.strip()
            for part in ((parent.first_name, parent.last_name) if parent else ())
            if part and part.strip()
        )
        guardians.append(
            {
                "parentLinkId": link.id,
                "name": own or " ".join(link.parent_name.split()) or None,
                "relationship": relationship,
                "primaryContact": index == 0,
                "accountCreated": link.account_created,
                "lastActiveAt": last_active,
            }
        )
    return guardians


@router.patch("/students/{student_id}/class", response_model=StudentMoveResponse)
async def move_student(
    student_id: UUID,
    payload: StudentMove,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> dict[str, object]:
    actor = await require_school_actor(
        session, principal, roles={UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN}
    )
    student = await session.get(User, student_id)
    if student is None or student.school_id != actor.school_id:
        raise HTTPException(status_code=404, detail="Student not found")
    await require_class_access(session, actor, payload.class_id)
    old_class_id = await session.scalar(
        select(StudentClassEnrollment.class_id)
        .where(StudentClassEnrollment.student_id == student_id)
        .limit(1)
    )
    await session.execute(
        delete(StudentClassEnrollment).where(StudentClassEnrollment.student_id == student_id)
    )
    session.add(StudentClassEnrollment(student_id=student_id, class_id=payload.class_id))
    session.add(
        EnrollmentHistory(
            student_id=student_id,
            from_class_id=old_class_id,
            to_class_id=payload.class_id,
            action="moved",
            actor_user_id=actor.id,
        )
    )
    await session.commit()
    return {"studentId": str(student_id), "classId": str(payload.class_id)}


async def _set_student_status(
    student_id: UUID,
    actor: User,
    db: DatabaseSession,
    active: bool,
) -> None:
    student = await db.get(User, student_id)
    if (
        student is None
        or student.school_id != actor.school_id
        or student.role is not UserRole.STUDENT
    ):
        raise HTTPException(status_code=404, detail="Student not found")
    if active:
        if student.retention_purged_at is not None:
            raise HTTPException(
                410,
                detail={
                    "code": "learner_retention_purged",
                    "message": "This learner's records have been erased and cannot be restored.",
                },
            )
        from nevo.db.models.account import ConsentRecord

        withdrawn = await db.scalar(
            select(ConsentRecord.id).where(
                ConsentRecord.subject_user_id == student.id,
                ConsentRecord.consent_type == "data_processing",
                ConsentRecord.status == "withdrawn",
            )
        )
        if withdrawn is not None:
            raise HTTPException(
                409,
                detail={
                    "code": "consent_withdrawn",
                    "message": "Processing consent must be renewed before restoring access.",
                },
            )
        student.purpose_ended_at = None
    student.status = UserStatus.ACTIVE if active else UserStatus.DEACTIVATED
    student.deactivated_at = None if active else datetime.now(UTC)
    await db.commit()


@router.post("/students/{student_id}/deactivate", status_code=204)
async def deactivate_student(
    student_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> None:
    actor = await require_school_actor(
        session, principal, roles={UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN}
    )
    await _set_student_status(student_id, actor, session, active=False)


@router.post("/students/{student_id}/restore", status_code=204)
async def restore_student(
    student_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> None:
    actor = await require_school_actor(
        session, principal, roles={UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN}
    )
    await _set_student_status(student_id, actor, session, active=True)


@router.delete("/students/{student_id}", status_code=204)
async def anonymize_student(
    student_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> None:
    actor = await require_school_actor(
        session, principal, roles={UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN}
    )
    student = await session.get(User, student_id)
    if (
        student is None
        or student.school_id != actor.school_id
        or student.role is not UserRole.STUDENT
    ):
        raise HTTPException(status_code=404, detail="Student not found")
    anonymise_student(student, now=datetime.now(UTC))
    await session.commit()


@router.post(
    "/students/{student_id}/pin/clear",
    response_model=PinClearedResponse,
    responses={
        403: {"description": "teacher_required: only a class teacher may clear a PIN"},
        404: {"description": "Student not found in one of this teacher's active classes"},
    },
)
async def clear_student_pin(
    student_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> dict[str, object]:
    """Clear a child's PIN so the child can set a new one. SCRUM-216.

    A clear, not a reset. It never accepts a PIN, never returns one and never
    generates one, so there is no code path by which an adult can learn or
    choose a child's PIN.

    Open only to a teacher who takes one of that child's classes. An
    administrator, including a SENCo administrator, cannot use this route and
    there is no school-wide clear.

    The residual risk in this model is a teacher clearing a PIN and setting
    one themselves on the tablet before the child reaches it. Nothing in the
    API can prevent that, so it is logged against the teacher who did it, with
    the child and the time, which is what makes it visible rather than silent.
    """

    actor = await actor_user(session, principal)
    if actor.role is not UserRole.TEACHER:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "teacher_required",
                "message": "Only a teacher of this child's class can clear their PIN.",
            },
        )
    student = await session.get(User, student_id)
    if (
        student is None
        or student.role is not UserRole.STUDENT
        or student.school_id != actor.school_id
    ):
        raise HTTPException(status_code=404, detail="Student not found")
    class_ids = list(
        await session.scalars(
            select(StudentClassEnrollment.class_id)
            .join(
                TeacherClassAssignment,
                TeacherClassAssignment.class_id == StudentClassEnrollment.class_id,
            )
            .where(
                StudentClassEnrollment.student_id == student.id,
                TeacherClassAssignment.teacher_id == actor.id,
                TeacherClassAssignment.removed_at.is_(None),
            )
        )
    )
    if not class_ids:
        # A 404 does not reveal that the child exists elsewhere in the school.
        raise HTTPException(status_code=404, detail="Student not found")
    if student.pin_hash is None and student.pin_cleared_at is not None:
        return {
            "studentId": str(student.id),
            "clearedAt": student.pin_cleared_at,
            "childSetsNext": True,
            "pinLength": 4,
            "alreadyCleared": True,
        }
    now = datetime.now(UTC)
    student.pin_hash = None
    student.pin_cleared_at = now
    student.auth_method = AuthMethod.PIN
    await session.execute(
        update(AuthSession)
        .where(AuthSession.user_id == student.id, AuthSession.revoked_at.is_(None))
        .values(revoked_at=now, revocation_reason="pin_cleared")
    )
    # The auth audit log, not the student record events table - that one is
    # the IEP export trail, with a foreign key to iep_exports and a native
    # enum of four export values, so "pin_cleared" was refused by the
    # database and the whole call 500'd. A credential being cleared is an
    # authentication event and belongs here with the logins.
    session.add(
        AuthAuditEvent(
            event_type="pin_cleared",
            occurred_at=now,
            # The child whose credential it was. The adult who did it is in
            # the details, because this column is the account the event
            # happened *to*, which is how every other row here reads.
            user_id=student.id,
            details={
                "clearedBy": str(actor.id),
                "clearedByRole": actor.role.value,
                "classIds": [str(item) for item in class_ids],
            },
        )
    )
    await session.commit()
    return {
        "studentId": str(student.id),
        "clearedAt": now,
        "childSetsNext": True,
        "pinLength": 4,
        "alreadyCleared": False,
    }


@router.get("/notifications/unread-exists")
async def unread_exists(
    principal: PrincipalDependency,
    inbox_service: NotificationInboxServiceDependency,
) -> dict[str, bool]:
    return {"unread": await inbox_service.unread_exists(principal.user_id)}


@router.post("/notifications/read-all", status_code=204)
async def read_all_notifications(
    principal: PrincipalDependency,
    inbox_service: NotificationInboxServiceDependency,
) -> None:
    await inbox_service.mark_all_read(principal.user_id)


@router.post("/notifications/{notification_id}/archive", status_code=204)
async def archive_notification(
    notification_id: UUID,
    principal: PrincipalDependency,
    inbox_service: NotificationInboxServiceDependency,
) -> None:
    try:
        await inbox_service.archive(principal.user_id, notification_id)
    except NotificationNotFoundError:
        raise HTTPException(status_code=404, detail="Notification not found") from None


@router.post("/notifications/{notification_id}/restore", status_code=204)
async def restore_notification(
    notification_id: UUID,
    principal: PrincipalDependency,
    inbox_service: NotificationInboxServiceDependency,
) -> None:
    try:
        await inbox_service.restore(principal.user_id, notification_id)
    except NotificationNotFoundError:
        raise HTTPException(status_code=404, detail="Notification not found") from None


@router.get("/notification-preferences", response_model=list[NotificationPreferenceResponse])
async def notification_preferences(
    principal: PrincipalDependency,
    inbox_service: NotificationInboxServiceDependency,
) -> list[dict[str, object]]:
    records = await inbox_service.preferences(principal.user_id)
    return [
        {"category": item.category, "inApp": item.in_app, "email": item.email} for item in records
    ]


@router.put(
    "/notification-preferences",
    response_model=NotificationPreferencesWriteResponse,
)
async def update_notification_preferences(
    payload: PreferenceWriteList,
    principal: PrincipalDependency,
    inbox_service: NotificationInboxServiceDependency,
) -> dict[str, object]:
    """Save notification preferences, row by row.

    An unknown category is rejected on its own line rather than failing the
    whole request. A settings screen posts every toggle in one call, so
    all-or-nothing meant one unrecognised category discarded the user's other,
    valid changes with nothing saved and nothing to show for it.
    """
    records, outcome = await inbox_service.update_preferences(
        principal.user_id,
        [(str(item.category), item.in_app, item.email) for item in payload],
    )
    return {
        "preferences": [
            {"category": item.category, "inApp": item.in_app, "email": item.email}
            for item in records
        ],
        "savedCount": len(outcome.saved),
        "rejected": outcome.rejected,
    }


@router.get("/settings/me", response_model=PersonalSettingsResponse)
async def personal_settings(
    principal: PrincipalDependency,
    session: DatabaseSession,
    settings_service: PersonalSettingsServiceDependency,
) -> dict[str, object]:
    user = await actor_user(session, principal)
    snapshot = await settings_service.settings_for(user.id)
    preferences = {**snapshot.preferences, "avatarTone": snapshot.avatar_tone}
    return {"userId": str(snapshot.user_id), "preferences": preferences}


@router.put("/settings/me", response_model=PersonalSettingsResponse)
async def update_personal_settings(
    payload: PersonalSettingsWrite,
    principal: PrincipalDependency,
    session: DatabaseSession,
    settings_service: PersonalSettingsServiceDependency,
) -> dict[str, object]:
    """Merge preferences into what is stored.

    This used to replace the whole bag, while /api/settings/me merged into it.
    Same column, two write rules: a client using this one silently erased
    every key the other had set.
    """
    user = await actor_user(session, principal)
    try:
        snapshot = await settings_service.update_settings(user.id, payload.preferences)
    except LearningStyleNotStoredError:
        raise HTTPException(
            422,
            detail={
                "code": "learning_style_not_stored",
                "message": "Learning-format preferences are not stored on an account.",
            },
        ) from None
    preferences = {**snapshot.preferences, "avatarTone": snapshot.avatar_tone}
    return {"userId": str(snapshot.user_id), "preferences": preferences}


@router.post("/feedback", status_code=status.HTTP_201_CREATED)
async def submit_feedback(
    payload: FeedbackRequest,
    principal: PrincipalDependency,
    session: DatabaseSession,
    feedback_service: FeedbackServiceDependency,
) -> dict[str, str]:
    user = await actor_user(session, principal)
    account_ref = hashlib.sha256(str(user.id).encode()).hexdigest()[:16]
    record = await feedback_service.submit(
        account_ref=account_ref,
        school_id=user.school_id,
        role=user.role.value,
        feedback_type=payload.feedback_type,
        note=payload.note,
        context=payload.context,
    )
    return {"id": str(record.id), "status": record.status}


@router.get("/ops/feedback", response_model=list[OpsFeedbackResponse])
async def ops_feedback(
    principal: PrincipalDependency,
    session: DatabaseSession,
    feedback_service: FeedbackServiceDependency,
) -> list[dict[str, object]]:
    user = await actor_user(session, principal)
    if user.role is not UserRole.OTHER_ADMIN:
        raise HTTPException(status_code=403, detail="Ops access required")
    rows = await feedback_service.list_for_school(user.school_id)
    return [
        {
            "id": str(item.id),
            "accountRef": item.account_ref,
            "role": item.role,
            "type": item.feedback_type,
            "note": item.note,
            "context": item.context,
            "status": item.status,
            "createdAt": item.created_at,
        }
        for item in rows
    ]


@router.get("/ops/overview", response_model=OpsOverviewResponse)
async def ops_overview(
    principal: PrincipalDependency,
    session: DatabaseSession,
    feedback_service: FeedbackServiceDependency,
) -> dict[str, object]:
    user = await actor_user(session, principal)
    if user.role is not UserRole.OTHER_ADMIN:
        raise HTTPException(status_code=403, detail="Ops access required")
    overview = await feedback_service.ops_overview(user.school_id)
    return {
        "schools": overview.schools,
        "activeUsers": overview.active_users,
        "lessonSessions": overview.lesson_sessions,
        "rawTouchSignalsExposed": overview.raw_touch_signals_exposed,
    }
