import hashlib
import logging
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from pydantic import BaseModel, ConfigDict, EmailStr, Field, ValidationError, field_validator
from sqlalchemy import ColumnElement, delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from nevo.api.auth import PrincipalDependency
from nevo.api.dependencies import DatabaseSession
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
from nevo.class_roster.errors import ClassNotFoundError, DuplicateClassError
from nevo.class_roster.service import ClassRosterService
from nevo.compliance.documents import DATA_SHARING_VERSION, EFFECTIVE
from nevo.consent.errors import ConsentError
from nevo.consent.service import DEFAULT_REQUESTED_CONSENT
from nevo.consent.summary import empty_consent_summary, student_consent_summaries
from nevo.db.models.account import School, User
from nevo.db.models.auth import AuthSession
from nevo.db.models.permission import Admin
from nevo.domain.accounts.age_bands import (
    AgeBand,
    band_for_date_of_birth,
)
from nevo.domain.accounts.vocabulary import (
    UserRole,
    UserStatus,
)
from nevo.domain.auth.entities import AuthPrincipal
from nevo.domain.class_roster.entities import ClassWriteRequest
from nevo.domain.consent.entities import ConsentActor
from nevo.domain.consent.vocabulary import ParentContactMethod
from nevo.domain.permissions.vocabulary import AdminAccessLevel, PermissionScope
from nevo.domain.school_profile.entities import DpaAcceptanceRecord, SchoolProfile
from nevo.domain.student_roster.entities import EnrollStudentRequest
from nevo.domain.teacher_directory.entities import LearningSupportMetadata
from nevo.feedback.service import FeedbackService
from nevo.learning_support.grants import refuse_last_holder_change
from nevo.notification_inbox.errors import NotificationNotFoundError
from nevo.notification_inbox.service import NotificationInboxService
from nevo.permissions.errors import PermissionDeniedError
from nevo.personal_settings.errors import LearningStyleNotStoredError
from nevo.personal_settings.service import PersonalSettingsService
from nevo.school_profile.errors import SchoolNotFoundError
from nevo.school_profile.service import SchoolProfileService
from nevo.student_roster.errors import (
    AdmissionNumberInUseError,
    ConsentWithdrawnError,
    RetentionPurgedError,
    StudentEmailAlreadyInUseError,
    StudentNotFoundError,
)
from nevo.student_roster.service import StudentRosterService
from nevo.teacher_directory.errors import TeacherNotFoundError
from nevo.teacher_directory.service import TeacherDirectoryService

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


def get_student_roster_service(request: Request) -> StudentRosterService:
    service = getattr(request.app.state, "student_roster_service", None)
    if not isinstance(service, StudentRosterService):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "service_unavailable",
                "message": "Students are temporarily unavailable.",
            },
        )
    return service


StudentRosterServiceDependency = Annotated[
    StudentRosterService,
    Depends(get_student_roster_service),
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
    #: S156 (AO-038): optional, as D24b asks for them. Kept on the parent
    #: link the way the roster import keeps them; the parent can still
    #: correct them on the consent screen (Lydia's L115).
    parent_first_name: str | None = Field(default=None, max_length=100, alias="parentFirstName")
    parent_last_name: str | None = Field(default=None, max_length=100, alias="parentLastName")

    @field_validator("date_of_birth")
    @classmethod
    def _not_in_the_future(cls, value: date | None) -> date | None:
        if value is not None and value > datetime.now(UTC).date():
            raise ValueError("A date of birth cannot be in the future.")
        return value


class StudentMove(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    class_id: UUID = Field(alias="classId")
    #: S135: "Choose a date". Omitted or today moves now; a later day waits
    #: and the record shows it as scheduled. A day already past is refused.
    effective_on: date | None = Field(default=None, alias="effectiveOn")


class ClassPromotion(BaseModel):
    """Move a class's pupils up together (S102, AO-182 to 184)."""

    model_config = ConfigDict(populate_by_name=True)

    to_class_id: UUID = Field(alias="toClassId")
    #: Only these pupils; omitted means every pupil enrolled in the class.
    #: Someone held back is left out of the list, and stays where they are.
    student_ids: list[UUID] | None = Field(default=None, alias="studentIds")


class ClassPromotionResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    from_class_id: UUID = Field(alias="fromClassId")
    to_class_id: UUID = Field(alias="toClassId")
    moved_student_ids: list[UUID] = Field(alias="movedStudentIds")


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


class DpaAgreementResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    version: str
    school_id: UUID = Field(alias="schoolId")
    school_name: str = Field(alias="schoolName")
    school_address: str | None = Field(alias="schoolAddress")
    contract_start: datetime | None = Field(alias="contractStart")
    contract_end: datetime | None = Field(alias="contractEnd")
    #: When this version takes effect (S193).
    effective_date: date = Field(alias="effectiveDate")
    #: Lydia's agreement, 1.1: each is a controller in its own right, and
    #: Nevo is not the school's processor.
    controllers: list[str]
    controller: str
    processor: str | None = Field(
        default=None,
        description="Always null: the agreement is not a processor arrangement (S193).",
    )
    summary: list[str]


def _name(user: User) -> str:
    return " ".join(part for part in (user.first_name, user.last_name) if part) or "Nevo user"


def _school_payload(school: SchoolProfile, logo_url: str | None = None) -> dict[str, object]:
    return {
        "logoUrl": logo_url,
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


#: A logo is small and drawn on an invoice header and a console; no SVG,
#: which can carry script.
LOGO_TYPES = {b"\x89PNG\r\n\x1a\n": "image/png", b"\xff\xd8\xff": "image/jpeg"}
LOGO_MAX_BYTES = 256 * 1024


async def _logo_url(session: AsyncSession, school_id: UUID) -> str | None:
    from nevo.db.models.school_logo import SchoolLogo

    stamp = await session.scalar(
        select(SchoolLogo.updated_at).where(SchoolLogo.school_id == school_id)
    )
    if stamp is None:
        return None
    # The stamp changes the URL when the logo changes, so a cached copy
    # never outlives a replacement.
    return f"/api/v1/schools/{school_id}/logo?v={int(stamp.timestamp())}"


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
    return _school_payload(school, await _logo_url(session, school.id))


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
    return _school_payload(school, await _logo_url(session, school.id))


@router.put(
    "/school/logo",
    response_model=SchoolResponse,
    responses={
        403: {"description": "senior_admin_required"},
        413: {"description": "logo_too_large: over 256 KB"},
        415: {"description": "logo_type_unsupported: PNG or JPEG only"},
    },
)
async def set_school_logo(
    file: Annotated[UploadFile, File()],
    principal: PrincipalDependency,
    session: DatabaseSession,
    school_profile: SchoolProfileServiceDependency,
) -> dict[str, object]:
    """Set or replace the school's logo (S102, AO-229)."""

    from nevo.db.models.school_logo import SchoolLogo

    user = await _require_senior_school_admin(session, principal)
    content = await file.read(LOGO_MAX_BYTES + 1)
    if len(content) > LOGO_MAX_BYTES:
        raise HTTPException(
            status_code=413,
            detail={"code": "logo_too_large", "message": "Choose an image under 256 KB."},
        )
    media_type = next(
        (kind for magic, kind in LOGO_TYPES.items() if content.startswith(magic)), None
    )
    if media_type is None:
        raise HTTPException(
            status_code=415,
            detail={"code": "logo_type_unsupported", "message": "Choose a PNG or JPEG image."},
        )
    record = await session.get(SchoolLogo, user.school_id)
    if record is None:
        session.add(SchoolLogo(school_id=user.school_id, content=content, media_type=media_type))
    else:
        record.content, record.media_type = content, media_type
        record.updated_at = datetime.now(UTC)
    await session.commit()
    if user.school_id is None:
        raise HTTPException(status_code=404, detail="School not found")
    try:
        school = await school_profile.get(user.school_id)
    except SchoolNotFoundError as error:
        raise HTTPException(status_code=404, detail="School not found") from error
    return _school_payload(school, await _logo_url(session, school.id))


@router.delete("/school/logo", status_code=204)
async def remove_school_logo(principal: PrincipalDependency, session: DatabaseSession) -> None:
    from nevo.db.models.school_logo import SchoolLogo

    user = await _require_senior_school_admin(session, principal)
    await session.execute(delete(SchoolLogo).where(SchoolLogo.school_id == user.school_id))
    await session.commit()


@router.get("/schools/{school_id}/logo", include_in_schema=True)
async def school_logo(school_id: UUID, session: DatabaseSession) -> Response:
    """The logo as an image. Public, as an <img> cannot send a token; a
    school's logo is not private, and the id is not guessable."""

    from nevo.db.models.school_logo import SchoolLogo

    record = await session.get(SchoolLogo, school_id)
    if record is None:
        raise HTTPException(status_code=404, detail={"code": "logo_not_found"})
    return Response(
        content=record.content,
        media_type=record.media_type,
        headers={"Cache-Control": "public, max-age=86400"},
    )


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
    return _school_payload(school, await _logo_url(session, school.id))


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
        **(await _this_week(session, user.school_id)),
    }


def _half_term(academic_config: dict[str, object], today: date) -> str | None:
    """Where today is against this term's own break (S167).

    Only the current term's: in the first term, after its break, the second
    term's is still ahead and says nothing about this one. Null where the
    school set no term dates, or no break in this term.
    """

    from nevo.parents.subject_reader import BREAKS_KEY, TERM_DATES_KEY, _breaks, _dates

    starts = _dates(academic_config.get(TERM_DATES_KEY))
    if not starts:
        return None
    begun = max((start for start in starts if start <= today), default=starts[0])
    following = min((start for start in starts if start > begun), default=date.max)
    for start, end in _breaks(academic_config.get(BREAKS_KEY)):
        if begun <= start < following:
            if start <= today <= end:
                return "half_term_break"
            return "before_half_term" if today < start else "after_half_term"
    return None


async def _this_week(session: AsyncSession, school_id: UUID | None) -> dict[str, object]:
    """S98 (AO-042, SCRUM-39): this week's learners, and where the term is.

    activeThisWeek counts each child once who opened a lesson since Monday,
    school time (Lagos). termLabel and halfTerm come from the school's own
    term dates and half-term breaks, and are null where it set none.
    """

    from nevo.db.models.signal_event import LessonSession
    from nevo.onboarding.service import _current_term_label
    from nevo.student_roster.class_moves import school_today

    school = await session.get(School, school_id)
    today = school_today()
    monday = today - timedelta(days=today.weekday())
    week_start = datetime.combine(monday, datetime.min.time(), tzinfo=ZoneInfo("Africa/Lagos"))
    active = await session.scalar(
        select(func.count(func.distinct(LessonSession.student_id)))
        .join(User, User.id == LessonSession.student_id)
        .where(User.school_id == school_id, LessonSession.started_at >= week_start)
    )
    half_term: str | None = None
    term_label: str | None = None
    if school is not None:
        term_label = _current_term_label(school, today)
        half_term = _half_term(school.academic_config or {}, today)
    return {"activeThisWeek": int(active or 0), "termLabel": term_label, "halfTerm": half_term}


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
        version=DATA_SHARING_VERSION,
        effectiveDate=EFFECTIVE,
        controllers=[school.name, "Nevo Learning Limited"],
        controller=f"{school.name} and Nevo Learning Limited, each in its own right",
        schoolId=school.id,
        schoolName=school.name,
        schoolAddress=address,
        contractStart=school.contract_start,
        contractEnd=school.contract_end,
        summary=[
            # The agreement's own clauses, by number: 1.1, 1.1, 4.2, 7, 8.
            (
                "Nevo Learning Limited and the school are each a data controller in "
                "their own right. This is not a processor arrangement."
            ),
            (
                "The school decides which learners use Nevo, what they are taught, and "
                "in what order. Nevo decides how the platform works, how a lesson is "
                "adapted to a learner, and what is needed to run and secure the service."
            ),
            (
                "Nevo processes learner data only to provide, run and secure the "
                "platform, and for nothing else. It does not sell personal data."
            ),
            (
                "What a learner did in a lesson is kept for 180 days, and safety records "
                "for twelve months. Lesson material and roster data go when the "
                "agreement ends."
            ),
            "Nevo uses the providers listed on its provider page, and keeps that page current.",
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
    classes = await class_roster.list_classes(_school_of(user), include_archived=include_archived)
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
        created=[IdCodeResponse(id=item.id, code=item.code) for item in result.created],
        rejected=[
            ClassRejection(index=item.index, field=item.field, value=item.value, reason=item.reason)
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


class TeachingHistoryEntry(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    class_id: UUID = Field(alias="classId")
    class_name: str = Field(alias="className")
    year_group: str | None = Field(alias="yearGroup")
    academic_session: str = Field(alias="academicSession")
    subject: str | None
    role: str
    assigned_at: datetime = Field(alias="assignedAt")
    removed_at: datetime | None = Field(alias="removedAt")
    current: bool
    teacher_id: UUID = Field(alias="teacherId")
    teacher_name: str = Field(alias="teacherName")
    #: S170: who gave the class, and who ended it. Null where a roster sync
    #: did, or for one ended before 27 December 2026, when it wasn't recorded.
    assigned_by_name: str | None = Field(default=None, alias="assignedByName")
    removed_by_name: str | None = Field(default=None, alias="removedByName")
    #: roster_sync: the school's connected roster made it, not a person.
    source: str


async def _teaching_history(
    session: AsyncSession, school_id: UUID, *conditions: ColumnElement[bool]
) -> list[TeachingHistoryEntry]:
    """Assignments, ended ones included, newest first. Rows are never rewritten."""

    from nevo.db.models.account import Class
    from nevo.db.models.subject import SchoolSubject
    from nevo.db.models.teacher_assignment import TeacherClassAssignment

    teacher, assigner, remover = aliased(User), aliased(User), aliased(User)
    rows = await session.execute(
        select(TeacherClassAssignment, Class, SchoolSubject.name, teacher, assigner, remover)
        .join(Class, Class.id == TeacherClassAssignment.class_id)
        .join(teacher, teacher.id == TeacherClassAssignment.teacher_id)
        .outerjoin(SchoolSubject, SchoolSubject.id == TeacherClassAssignment.school_subject_id)
        .outerjoin(assigner, assigner.id == TeacherClassAssignment.assigned_by_user_id)
        .outerjoin(remover, remover.id == TeacherClassAssignment.removed_by_user_id)
        .where(TeacherClassAssignment.school_id == school_id, *conditions)
        .order_by(TeacherClassAssignment.assigned_at.desc())
    )
    return [
        TeachingHistoryEntry(
            classId=school_class.id,
            className=school_class.name,
            yearGroup=school_class.year_group,
            academicSession=school_class.academic_session,
            subject=subject,
            role=getattr(assignment.role, "value", str(assignment.role)),
            assignedAt=assignment.assigned_at,
            removedAt=assignment.removed_at,
            current=assignment.removed_at is None,
            teacherId=person.id,
            teacherName=_name(person),
            assignedByName=_name(by) if by else None,
            removedByName=_name(ended_by) if ended_by else None,
            source=getattr(assignment.source, "value", str(assignment.source)),
        )
        for assignment, school_class, subject, person, by, ended_by in rows
    ]


@router.get("/classes/{class_id}/teaching-history", response_model=list[TeachingHistoryEntry])
async def class_teaching_history(
    class_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> list[TeachingHistoryEntry]:
    """S170: every teacher this class has had, newest first. For an administrator."""

    from nevo.db.models.account import Class
    from nevo.db.models.teacher_assignment import TeacherClassAssignment

    actor = await require_school_actor(
        session, principal, roles={UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN}
    )
    school_class = await session.get(Class, class_id)
    if school_class is None or school_class.school_id != actor.school_id:
        raise HTTPException(status_code=404, detail="Class not found")
    return await _teaching_history(
        session, _school_of(actor), TeacherClassAssignment.class_id == class_id
    )


@router.get("/teachers/{teacher_id}/teaching-history", response_model=list[TeachingHistoryEntry])
async def teaching_history(
    teacher_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> list[TeachingHistoryEntry]:
    """S98 (AO-109): every class this teacher has taught here, newest first.

    Ended assignments included, with when they began and ended, so a profile
    can show what a teacher took over and from when. For an administrator,
    or the teacher reading their own.
    """

    from nevo.db.models.teacher_assignment import TeacherClassAssignment

    actor = await require_school_actor(session, principal)
    if actor.id != teacher_id and actor.role not in {UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN}:
        raise HTTPException(status_code=403, detail={"code": "not_your_history"})
    teacher = await session.get(User, teacher_id)
    if teacher is None or teacher.school_id != actor.school_id:
        raise HTTPException(status_code=404, detail="Teacher not found")
    return await _teaching_history(
        session, _school_of(actor), TeacherClassAssignment.teacher_id == teacher_id
    )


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
    student_roster: StudentRosterServiceDependency,
    class_id: ClassFilter = None,
    include_inactive: InactiveFilter = False,
) -> list[dict[str, object]]:
    actor = await require_school_actor(session, principal)
    if class_id:
        await require_class_access(session, actor, class_id)
    students = await student_roster.list_students(
        actor.school_id, class_id=class_id, include_inactive=include_inactive
    )
    consent = await student_consent_summaries(session, (item.id for item in students))
    return [
        {
            "id": str(item.id),
            "name": item.name,
            "guardianNames": item.guardian_names,
            "loginIdentifier": item.login_identifier,
            "admissionNumber": item.admission_number,
            "status": item.status.value,
            "ageBand": item.age_band,
            "consent": consent.get(item.id, empty_consent_summary()),
        }
        for item in students
    ]


@router.post(
    "/students",
    response_model=StudentEnrollmentResponse,
    status_code=status.HTTP_201_CREATED,
)
async def enroll_student(
    payload: StudentEnroll,
    principal: PrincipalDependency,
    session: DatabaseSession,
    student_roster: StudentRosterServiceDependency,
    request: Request,
) -> dict[str, object]:
    actor = await require_school_actor(
        session, principal, roles={UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN}
    )
    await require_class_access(session, actor, payload.class_id)
    may_start = await covered_by_a_current_invoice(session, actor.school_id)
    request_entity = EnrollStudentRequest(
        first_name=payload.first_name,
        last_name=payload.last_name,
        class_id=payload.class_id,
        admission_number=payload.admission_number,
        # Derived from the date of birth where there is one, since that is the
        # fact the school actually holds and it stays true as the child ages.
        age_band=(band_for_date_of_birth(payload.date_of_birth) or payload.age_band),
        date_of_birth=payload.date_of_birth,
        parent_email=str(payload.parent_email) if payload.parent_email else None,
    )
    try:
        result = await student_roster.enroll_student(
            actor.school_id,
            request_entity,
            created_by_user_id=actor.id,
            may_start=may_start,
        )
    except AdmissionNumberInUseError as error:
        # Unique within the school, not globally: another school's 2024/001 is
        # a different child and does not block this one.
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": error.code, "message": error.public_message},
        ) from error
    except StudentEmailAlreadyInUseError as error:
        # Two enrolments for the same address can both pass the check above
        # before either commits. The loser is a duplicate, not a fault.
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": error.code, "message": error.public_message},
        ) from error
    consent_requested = await _may_ask_parents(request, principal) and await _ask_this_parent_now(
        request,
        actor=actor,
        student_id=result.student_id,
        parent_email=request_entity.parent_email,
        parent_name=" ".join(
            part.strip()
            for part in (payload.parent_first_name, payload.parent_last_name)
            if part and part.strip()
        ),
    )
    return {
        "id": str(result.student_id),
        "loginIdentifier": result.login_identifier,
        "consentRequested": consent_requested,
    }


class ReadStudentRow(CamelResponse):
    """One line that read cleanly, in the fields POST /students/bulk takes."""

    row_number: int
    first_name: str
    last_name: str
    class_id: UUID
    class_name: str
    admission_number: str
    date_of_birth: date
    parent_email: str
    parent_first_name: str | None = None
    parent_last_name: str | None = None


class RejectedStudentRow(CamelResponse):
    row_number: int
    field: str
    value: str
    reason: str


class StudentFileRead(CamelResponse):
    file_name: str | None
    rows: list[ReadStudentRow]
    rejected: list[RejectedStudentRow]


@router.post("/students/bulk/read", response_model=StudentFileRead)
async def read_student_file(
    principal: PrincipalDependency,
    session: DatabaseSession,
    file: Annotated[UploadFile, File()],
) -> StudentFileRead:
    """S169: read and check a class list at a school that is already running.

    Setup's own reading and checks, and two a running school adds: the class
    has to be one it has, and the admission number has to be free. Creates
    nothing and keeps nothing; send ``rows`` to POST /students/bulk, at most
    500 a call.
    """

    from nevo.db.models.account import Class
    from nevo.domain.accounts.classes import school_academic_session
    from nevo.domain.onboarding.vocabulary import OnboardingRowKind
    from nevo.onboarding.service import MAX_UPLOAD_BYTES, _parse_date, _read_rows
    from nevo.student_roster.class_moves import school_today

    actor = await require_school_actor(
        session, principal, roles={UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN}
    )
    school_id = _school_of(actor)
    raw = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail={
                "code": "file_too_large",
                "message": "That file is larger than a school roster. "
                "Check you picked the right one.",
            },
        )
    lines = _read_rows(raw, OnboardingRowKind.STUDENT)
    school = await session.get(School, school_id)
    current = school_academic_session(school.academic_config if school else None, school_today())
    classes: dict[str, Class] = {}
    for school_class in await session.scalars(
        select(Class).where(Class.school_id == school_id, Class.archived_at.is_(None))
    ):
        held = classes.get(school_class.normalised_name)
        # The same name in two school years: this year's class is the one meant.
        if held is None or school_class.academic_session == current:
            classes[school_class.normalised_name] = school_class
    numbers = {
        " ".join(str((line.values or {}).get("admission_number", "")).split()).casefold()
        for line in lines
    }
    taken: set[str | None] = set(
        await session.scalars(
            select(func.lower(User.admission_number)).where(
                User.school_id == school_id, func.lower(User.admission_number).in_(numbers)
            )
        )
    )

    rows: list[ReadStudentRow] = []
    rejected: list[RejectedStudentRow] = []
    for line in lines:
        values = {key: str(value or "") for key, value in (line.values or {}).items()}
        number = " ".join(values.get("admission_number", "").split())
        found = classes.get(line.normalised_class_name or "")

        def refuse(
            field: str, reason: str, line: Any = line, values: dict[str, str] = values
        ) -> None:
            rejected.append(
                RejectedStudentRow(
                    row_number=line.row_number,
                    field=field,
                    value=values.get(field, ""),
                    reason=reason,
                )
            )

        if line.rejected:
            refuse(line.rejection_field or "", line.rejection_reason or "")
        elif found is None:
            refuse(
                "class",
                f"There is no class called {values['class']} at your school. "
                "Add the class first, or correct its name in the file.",
            )
        elif number.casefold() in taken:
            refuse(
                "admission_number",
                f"A student at your school already has the admission number {number}.",
            )
        else:
            born = _parse_date(values["date_of_birth"])
            assert born is not None  # an unreadable date was refused above
            try:
                # What /students/bulk would say of this row, said now.
                student = StudentEnroll.model_validate(
                    {
                        "firstName": values["first_name"],
                        "lastName": values["last_name"],
                        "classId": found.id,
                        "admissionNumber": number,
                        "dateOfBirth": born,
                        "parentEmail": values["guardian_email"],
                        "parentFirstName": values.get("guardian_first_name") or None,
                        "parentLastName": values.get("guardian_last_name") or None,
                    }
                )
            except ValidationError as error:
                field = _FILE_COLUMNS.get(str(error.errors()[0]["loc"][0]), "")
                refuse(
                    field,
                    f"Row {line.row_number}'s {field.replace('_', ' ')} is not one Nevo can use. "
                    "Correct it in the file.",
                )
                continue
            rows.append(
                ReadStudentRow(
                    row_number=line.row_number,
                    first_name=student.first_name,
                    last_name=student.last_name,
                    class_id=found.id,
                    class_name=found.name,
                    admission_number=number,
                    date_of_birth=born,
                    parent_email=str(student.parent_email),
                    parent_first_name=student.parent_first_name,
                    parent_last_name=student.parent_last_name,
                )
            )
    return StudentFileRead(file_name=file.filename, rows=rows, rejected=rejected)


#: The file's column behind each field of StudentEnroll.
_FILE_COLUMNS = {
    "firstName": "first_name",
    "lastName": "last_name",
    "admissionNumber": "admission_number",
    "dateOfBirth": "date_of_birth",
    "parentEmail": "guardian_email",
    "parentFirstName": "guardian_first_name",
    "parentLastName": "guardian_last_name",
}


class BulkStudentRejected(BaseModel):
    row: int
    code: str | None = None
    reason: str


class BulkStudentEnrollmentResponse(BaseModel):
    created: list[StudentEnrollmentResponse]
    rejected: list[BulkStudentRejected]


@router.post(
    "/students/bulk",
    response_model=BulkStudentEnrollmentResponse,
    status_code=status.HTTP_201_CREATED,
)
async def enroll_students_in_bulk(
    payloads: list[StudentEnroll],
    principal: PrincipalDependency,
    session: DatabaseSession,
    student_roster: StudentRosterServiceDependency,
    request: Request,
) -> dict[str, object]:
    """S98 (AO-041): a file of pupils, for a school that is already running.

    Setup's import is closed once a school is live, so this is how a running
    school adds a class list. Each row goes through exactly what adding one
    child does - its class, its admission number, its parent's consent
    request - and a row that cannot be added is named, not the whole file
    refused. At most 500 rows a call.
    """

    created: list[dict[str, object]] = []
    rejected: list[dict[str, object]] = []
    for index, payload in enumerate(payloads[:500]):
        try:
            created.append(
                await enroll_student(payload, principal, session, student_roster, request)
            )
        except HTTPException as error:
            detail = error.detail
            rejected.append(
                {
                    "row": index + 1,
                    "code": detail.get("code") if isinstance(detail, dict) else None,
                    "reason": (
                        str(detail.get("message") or detail.get("code") or "Not added")
                        if isinstance(detail, dict)
                        else str(detail)
                    ),
                }
            )
    return {"created": created, "rejected": rejected}


async def _may_ask_parents(request: Request, principal: AuthPrincipal) -> bool:
    """S163: the consent request route's own rule, for the request enrolment sends.

    An administrator with neither Roster nor Learning Support adds the child
    and the parent's address; consentRequested false says the parent is still
    to be asked, by somebody who may.
    """

    service = getattr(request.app.state, "permission_service", None)
    if service is None:
        logger.warning("Parent consent not requested: permission service is not configured")
        return False
    try:
        snapshot = await service.permissions_for(principal)
    except PermissionDeniedError:
        return False
    return bool({PermissionScope.ROSTER, PermissionScope.SENCO} & set(snapshot.assigned_scopes))


async def _ask_this_parent_now(
    request: Request,
    *,
    actor: User,
    student_id: UUID,
    parent_email: str | None,
    parent_name: str = "",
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
            # Optional (S156): the parent supplies their own name when they
            # answer, and theirs is what the consent record holds. A name the
            # school gave is kept on the link, as the import does, until then.
            parent_name=parent_name,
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
    student_roster: StudentRosterServiceDependency,
    class_id: ClassFilter = None,
) -> list[StudentSignInDetailResponse]:
    """Printable school code and Student IDs for active children."""
    actor = await require_school_actor(session, principal)
    if class_id is not None:
        await require_class_access(session, actor, class_id)
    try:
        details = await student_roster.sign_in_details(actor.school_id, class_id=class_id)
    except StudentNotFoundError as error:
        raise HTTPException(status_code=404, detail="School not found") from error
    return [
        StudentSignInDetailResponse(
            student_id=item.student_id,
            first_name=item.first_name,
            last_name=item.last_name,
            admission_number=item.admission_number,
            school_code=item.school_code,
            class_id=item.class_id,
            class_name=item.class_name,
        )
        for item in details
    ]


@router.get("/students/{student_id}", response_model=StudentDetailResponse)
async def student_detail(
    student_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    student_roster: StudentRosterServiceDependency,
) -> dict[str, object]:
    await require_student_access(session, principal, student_id)
    try:
        student = await student_roster.student_detail(student_id)
    except StudentNotFoundError as error:
        raise HTTPException(status_code=404, detail="Student not found") from error
    consent = await student_consent_summaries(session, [student.id])
    record = await session.get(User, student.id)
    school = await session.get(School, record.school_id) if record and record.school_id else None
    if principal.role in {UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN}:
        await _mark_resolved_date_checks_seen(session, student.id, principal.user_id)
    due = record.retention_due_at if record else None
    days = min(school.data_retention_days, 180) if school else None
    extra = await _record_extras(session, student.id, [g.parent_link_id for g in student.guardians])
    return {
        "deletionDueAt": due,
        "retentionDays": days,
        "deactivatedAt": record.deactivated_at if record else None,
        "deletionDueIfRemovedToday": (
            datetime.now(UTC) + timedelta(days=days)
            if days is not None and due is None and record and record.purpose_ended_at is None
            else None
        ),
        "classes": extra["classes"],
        "id": str(student.id),
        "enrolledAt": student.enrolled_at,
        "addedByUserId": student.added_by_user_id,
        "addedByName": student.added_by_name,
        "removedAt": student.removed_at,
        "guardians": [
            {
                "parentLinkId": guardian.parent_link_id,
                "name": guardian.name,
                "relationship": guardian.relationship,
                "primaryContact": guardian.primary_contact,
                "accountCreated": guardian.account_created,
                "lastActiveAt": guardian.last_active_at,
                **extra["guardians"].get(guardian.parent_link_id, {}),
            }
            for guardian in student.guardians
        ],
        "dateOfBirth": student.date_of_birth,
        "firstName": student.first_name,
        "lastName": student.last_name,
        "loginIdentifier": student.login_identifier,
        "admissionNumber": student.admission_number,
        "email": student.email,
        "status": student.status.value,
        "ageBand": student.age_band,
        "classIds": [str(item) for item in student.class_ids],
        "firstUse": student.first_use,
        "consent": consent.get(student.id, empty_consent_summary()),
        # S154: the parent read's rule (S12, S80), so both say the same.
        "lessonsOpen": await _lessons_open(session, record),
        "scheduledMove": await _scheduled_move(session, student.id),
    }


async def _scheduled_move(session: AsyncSession, student_id: UUID) -> dict[str, Any] | None:
    from nevo.student_roster.class_moves import scheduled_move_for

    return await scheduled_move_for(session, student_id)


async def _lessons_open(session: AsyncSession, record: User | None) -> bool:
    """Whether this child's lessons open: an active account with learning
    consent confirmed, as the parent read and the lesson gate have it."""

    from nevo.db.models.account import ConsentRecord
    from nevo.domain.accounts.vocabulary import ConsentStatus
    from nevo.domain.consent.vocabulary import REQUIRED_LEARNING_CONSENT

    if record is None or record.status is not UserStatus.ACTIVE:
        return False
    confirmed = await session.scalar(
        select(ConsentRecord.id)
        .where(
            ConsentRecord.subject_user_id == record.id,
            ConsentRecord.consent_type == REQUIRED_LEARNING_CONSENT,
            ConsentRecord.status == ConsentStatus.CONFIRMED,
        )
        .limit(1)
    )
    return confirmed is not None


async def _record_extras(
    session: AsyncSession, student_id: UUID, link_ids: list[UUID]
) -> dict[str, Any]:
    """S102's additions to the student record: classes with dates, guardians'
    consent and who added them."""

    from nevo.db.models.account import Class, ConsentRecord, StudentClassEnrollment
    from nevo.db.models.consent import ParentLink
    from nevo.domain.accounts.vocabulary import ConsentStatus
    from nevo.domain.consent.vocabulary import REQUIRED_LEARNING_CONSENT

    classes = [
        {"classId": class_id, "className": name, "joinedAt": joined}
        for class_id, name, joined in await session.execute(
            select(Class.id, Class.name, StudentClassEnrollment.created_at)
            .join(Class, Class.id == StudentClassEnrollment.class_id)
            .where(StudentClassEnrollment.student_id == student_id)
            .order_by(Class.name)
        )
    ]
    consenting = await session.scalar(
        select(ConsentRecord.confirmed_by_parent_id).where(
            ConsentRecord.subject_user_id == student_id,
            ConsentRecord.consent_type == REQUIRED_LEARNING_CONSENT,
            ConsentRecord.status == ConsentStatus.CONFIRMED,
        )
    )
    from nevo.consent.repositories import parent_can_sign_in

    adder = aliased(User)
    parent_user = aliased(User)
    guardians: dict[UUID, dict[str, object]] = {}
    if link_ids:
        for link, added_by, parent in await session.execute(
            select(ParentLink, adder, parent_user)
            .outerjoin(adder, adder.id == ParentLink.added_by_user_id)
            .outerjoin(parent_user, parent_user.id == ParentLink.parent_id)
            .where(ParentLink.id.in_(link_ids))
        ):
            guardians[link.id] = {
                "consented": consenting is not None and consenting == link.parent_id,
                # S155: an account that sign-in would let in today. A guardian
                # with an invited stub has accountCreated but not this.
                "accountActive": parent_can_sign_in(parent),
                "addedByUserId": link.added_by_user_id,
                "addedByName": (
                    " ".join(p for p in (added_by.first_name, added_by.last_name) if p) or None
                    if added_by is not None
                    else None
                ),
            }
    return {"classes": classes, "guardians": guardians}


async def _mark_resolved_date_checks_seen(
    session: AsyncSession, student_id: UUID, admin_id: UUID
) -> None:
    """An admin opened the record: resolved date checks are now seen (S126)."""

    from nevo.db.models.consent_assurance import AgeCheck

    await session.execute(
        update(AgeCheck)
        .where(
            AgeCheck.student_id == student_id,
            AgeCheck.resolved_at.is_not(None),
            AgeCheck.seen_at.is_(None),
        )
        .values(seen_at=datetime.now(UTC), seen_by_user_id=admin_id)
    )
    await session.commit()


@router.patch("/students/{student_id}/class", response_model=StudentMoveResponse)
async def move_student(
    student_id: UUID,
    payload: StudentMove,
    principal: PrincipalDependency,
    session: DatabaseSession,
    student_roster: StudentRosterServiceDependency,
) -> dict[str, object]:
    actor = await require_school_actor(
        session, principal, roles={UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN}
    )
    await require_class_access(session, actor, payload.class_id)
    from nevo.student_roster import class_moves

    today = class_moves.school_today()
    if payload.effective_on is not None and payload.effective_on < today:
        raise HTTPException(
            status_code=422,
            detail={"code": "date_in_the_past", "message": "Choose today or a later day."},
        )
    student = await session.get(User, student_id)
    if student is None or student.school_id != actor.school_id or actor.school_id is None:
        raise HTTPException(status_code=404, detail="Student not found")
    if payload.effective_on is not None and payload.effective_on > today:
        await class_moves.schedule_move(
            session,
            school_id=actor.school_id,
            student_id=student_id,
            to_class_id=payload.class_id,
            effective_on=payload.effective_on,
            actor_user_id=actor.id,
        )
        await session.commit()
        return {
            "studentId": str(student_id),
            "classId": str(payload.class_id),
            "scheduledFor": payload.effective_on,
        }
    # Moving now replaces any move that was waiting for a later day.
    if await class_moves.cancel_scheduled(session, student_id):
        await session.commit()
    try:
        await student_roster.move_student(
            actor.school_id, student_id, payload.class_id, actor_user_id=actor.id
        )
    except StudentNotFoundError as error:
        raise HTTPException(status_code=404, detail="Student not found") from error
    return {"studentId": str(student_id), "classId": str(payload.class_id)}


@router.delete("/students/{student_id}/scheduled-move", status_code=204)
async def cancel_scheduled_move(
    student_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> None:
    """S135: call off a move waiting for a later day. Nothing waiting is a 404."""

    from nevo.student_roster import class_moves

    actor = await require_school_actor(
        session, principal, roles={UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN}
    )
    student = await session.get(User, student_id)
    if student is None or student.school_id != actor.school_id:
        raise HTTPException(status_code=404, detail="Student not found")
    if not await class_moves.cancel_scheduled(session, student_id):
        raise HTTPException(
            status_code=404,
            detail={"code": "no_scheduled_move", "message": "No move is waiting for this child."},
        )
    await session.commit()


@router.post(
    "/classes/{class_id}/promotion",
    response_model=ClassPromotionResponse,
    responses={
        409: {"description": "same_class: toClassId is the class itself"},
        422: {"description": "not_in_class: a studentId is not enrolled in this class"},
    },
)
async def promote_class(
    class_id: UUID,
    payload: ClassPromotion,
    principal: PrincipalDependency,
    session: DatabaseSession,
    student_roster: StudentRosterServiceDependency,
) -> dict[str, object]:
    """Move a class's pupils into another class in one step (S102).

    Each pupil moves exactly as a single move does, with its own history row,
    so a promotion is never anything a one-by-one move would not be.
    """

    from nevo.db.models.account import StudentClassEnrollment

    actor = await require_school_actor(
        session, principal, roles={UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN}
    )
    await require_class_access(session, actor, class_id)
    await require_class_access(session, actor, payload.to_class_id)
    if payload.to_class_id == class_id:
        raise HTTPException(
            status_code=409,
            detail={"code": "same_class", "message": "Choose a different class to move them to."},
        )
    enrolled = set(
        await session.scalars(
            select(StudentClassEnrollment.student_id).where(
                StudentClassEnrollment.class_id == class_id
            )
        )
    )
    wanted = list(dict.fromkeys(payload.student_ids)) if payload.student_ids else sorted(enrolled)
    if not set(wanted) <= enrolled:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "not_in_class",
                "message": "Some of these pupils are not in this class.",
            },
        )
    school_id = actor.school_id
    if school_id is None:
        raise HTTPException(status_code=403, detail="School administrator required")
    moved: list[UUID] = []
    for student_id in wanted:
        await student_roster.move_student(
            school_id, student_id, payload.to_class_id, actor_user_id=actor.id
        )
        moved.append(student_id)
    return {"fromClassId": class_id, "toClassId": payload.to_class_id, "movedStudentIds": moved}


@router.post("/students/{student_id}/deactivate", status_code=204)
async def deactivate_student(
    student_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    student_roster: StudentRosterServiceDependency,
) -> None:
    actor = await require_school_actor(
        session, principal, roles={UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN}
    )
    try:
        await student_roster.deactivate_student(actor.school_id, student_id)
    except StudentNotFoundError as error:
        raise HTTPException(status_code=404, detail="Student not found") from error


@router.post("/students/{student_id}/restore", status_code=204)
async def restore_student(
    student_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    student_roster: StudentRosterServiceDependency,
) -> None:
    actor = await require_school_actor(
        session, principal, roles={UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN}
    )
    try:
        await student_roster.restore_student(actor.school_id, student_id)
    except StudentNotFoundError as error:
        raise HTTPException(status_code=404, detail="Student not found") from error
    except RetentionPurgedError as error:
        raise HTTPException(
            status_code=410,
            detail={"code": error.code, "message": error.public_message},
        ) from error
    except ConsentWithdrawnError as error:
        raise HTTPException(
            status_code=409,
            detail={"code": error.code, "message": error.public_message},
        ) from error


@router.delete("/students/{student_id}", status_code=204)
async def anonymize_student(
    student_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    student_roster: StudentRosterServiceDependency,
) -> None:
    actor = await require_school_actor(
        session, principal, roles={UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN}
    )
    try:
        await student_roster.anonymize_student(actor.school_id, student_id)
    except StudentNotFoundError as error:
        raise HTTPException(status_code=404, detail="Student not found") from error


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
    student_roster: StudentRosterServiceDependency,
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
    try:
        # A 404 does not reveal that the child exists elsewhere in the school.
        result = await student_roster.clear_pin(student_id, teacher_id=actor.id)
    except StudentNotFoundError as error:
        raise HTTPException(status_code=404, detail="Student not found") from error
    return {
        "studentId": str(result.student_id),
        "clearedAt": result.cleared_at,
        "childSetsNext": True,
        "pinLength": 4,
        "alreadyCleared": result.already_cleared,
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
    session: DatabaseSession,
    scope: Annotated[
        Literal["mine", "all"],
        Query(
            description=(
                "S99 (AO-204): mine (the default) returns the switches this "
                "account's settings screen shows, in its order, each with its "
                "saved value or the default (on, on). all returns only the rows "
                "saved, as before."
            )
        ),
    ] = "mine",
) -> list[dict[str, object]]:
    from nevo.domain.accounts.vocabulary import (
        NOTIFICATION_CATEGORIES_BY_SCOPE,
        notification_scope,
    )

    records = await inbox_service.preferences(principal.user_id)
    saved = {str(item.category): item for item in records}
    if scope == "all":
        return [
            {"category": item.category, "inApp": item.in_app, "email": item.email}
            for item in records
        ]
    screen = notification_scope(principal.role)
    categories = list(NOTIFICATION_CATEGORIES_BY_SCOPE[screen])
    if screen == "admin" and principal.school_id is not None:
        # S144 (Lydia, 19 Dec): only the switches for what this admin is
        # actually sent. Billing, consent and roster notices follow scopes,
        # and come to everyone when nobody at the school holds the scope.
        from nevo.notifications.admin_recipients import admin_receives

        categories = [
            category
            for category in categories
            if await admin_receives(
                session,
                school_id=principal.school_id,
                user_id=principal.user_id,
                category=category,
            )
        ]
    return [
        {
            "category": category,
            "inApp": saved[category.value].in_app if category.value in saved else True,
            "email": saved[category.value].email if category.value in saved else True,
        }
        for category in categories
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
