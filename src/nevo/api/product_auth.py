import hashlib
import logging
import secrets
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    Request,
    Response,
    status,
)
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator
from sqlalchemy import and_, delete, func, insert, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.api.auth import (
    AuthServiceDependency,
    LoginPin,
    OptionalPrincipalDependency,
    PrincipalDependency,
    SessionResponse,
    StudentPin,
    client_ip,
)
from nevo.api.consent import ConsentServiceDependency
from nevo.api.dependencies import DatabaseSession
from nevo.api.product_common import actor_user, covered_by_a_current_invoice, require_school_actor
from nevo.api.response_models import (
    AuthSessionRecordResponse,
    BulkInvitationResponse,
    InvitationResponse,
    JoinAcceptedResponse,
    JoinInspectionResponse,
    ParentRightResponse,
    SchoolCodeResponse,
)
from nevo.auth.config import AuthSettings
from nevo.auth.parent_codes import ParentLoginCodes
from nevo.auth.security import Argon2idCredentialHasher
from nevo.domain.consent.entities import ConsentActor, ParentAccount
from nevo.consent.errors import ConsentError
from nevo.consent.service import ConsentService
from nevo.db.models.account import (
    Class,
    School,
    StudentClassEnrollment,
    User,
)
from nevo.db.models.auth import AuthLoginAttempt, AuthSession
from nevo.db.models.frontend_support import Notification, PasswordResetToken
from nevo.db.models.invitation_class import SchoolInvitationClass
from nevo.db.models.permission import Admin, AdminScopeAssignment, LearningSupportGrant
from nevo.db.models.product import (
    SchoolInvitation,
    SharedDeviceProfile,
    StudentOnboardingGrant,
)
from nevo.db.models.subject import SchoolSubject
from nevo.db.models.teacher_assignment import TeacherClassAssignment
from nevo.domain.accounts.age_bands import band_for_age
from nevo.domain.accounts.codes import new_school_code
from nevo.domain.accounts.vocabulary import (
    AuthMethod,
    ConsentStatus,
    ConsentType,
    InvitableRole,
    NotificationType,
    UserRole,
    UserStatus,
)
from nevo.domain.consent.vocabulary import ParentContactMethod, ParentRightType
from nevo.domain.permissions.vocabulary import AdminAccessLevel, PermissionScope
from nevo.domain.teacher_assignments.vocabulary import (
    TeacherAssignmentRole,
    TeacherAssignmentSource,
)
from nevo.notifications.branding import render_email
from nevo.notifications.email import EmailDeliveryUnavailableError, ResendEmailDelivery
from nevo.notifications.links import join_url
from nevo.ops.background import spawn

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1", tags=["product access"])

PIN_CHANGE_MAX_ATTEMPTS = 5
PIN_CHANGE_WINDOW = timedelta(minutes=15)


def _pin_change_digest(prefix: str, value: object) -> str:
    return hashlib.sha256(f"pin-change:{prefix}:{value}".encode()).hexdigest()


async def _pin_change_pause(
    session: DatabaseSession,
    identity_digest: str,
    ip_digest: str,
) -> tuple[int, datetime | None]:
    cutoff = datetime.now(UTC) - PIN_CHANGE_WINDOW
    row = (
        await session.execute(
            select(func.count(), func.min(AuthLoginAttempt.occurred_at)).where(
                AuthLoginAttempt.succeeded.is_(False),
                AuthLoginAttempt.occurred_at >= cutoff,
                or_(
                    AuthLoginAttempt.identity_digest == identity_digest,
                    AuthLoginAttempt.ip_digest == ip_digest,
                ),
            )
        )
    ).one()
    return int(row[0] or 0), row[1]


def _pin_change_throttled(retry_at: datetime) -> HTTPException:
    retry_seconds = max(1, int((retry_at - datetime.now(UTC)).total_seconds()) + 1)
    return HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail={
            "code": "too_many_attempts",
            "message": "Too many attempts. Please wait before trying again.",
            "retryAt": retry_at.isoformat(),
        },
        headers={"Retry-After": str(retry_seconds)},
    )


def get_parent_login_codes(request: Request) -> ParentLoginCodes:
    codes = getattr(request.app.state, "parent_login_codes", None)
    if not isinstance(codes, ParentLoginCodes):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "service_unavailable",
                "message": "Parent sign-in is temporarily unavailable.",
            },
        )
    return codes


ParentLoginCodesDependency = Annotated[
    ParentLoginCodes,
    Depends(get_parent_login_codes),
]


@lru_cache
def credential_hasher() -> Argon2idCredentialHasher:
    settings = AuthSettings()  # type: ignore[call-arg]
    return Argon2idCredentialHasher(
        settings.auth_password_pepper.get_secret_value(),
        settings.auth_pin_pepper.get_secret_value(),
    )


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class SchoolCodeRequest(BaseModel):
    school_code: str = Field(alias="schoolCode", min_length=2, max_length=50)


class PinUpdateRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    pin: StudentPin
    #: The PIN being replaced. Required when the account already has one, and
    #: ignored when it does not - a child setting their first PIN has nothing
    #: to prove, and a child who has forgotten theirs goes through an
    #: administrator's reset.
    #:
    #: Without it, anyone who found a signed-in tablet could change the PIN on
    #: it, which in a classroom is a shared device and a locked-out child.
    current_pin: LoginPin | None = Field(default=None, alias="currentPin")
    onboarding_token: str | None = Field(default=None, alias="onboardingToken", min_length=32)
    first_name: str | None = Field(default=None, alias="firstName", min_length=1, max_length=100)
    last_name: str | None = Field(default=None, alias="lastName", max_length=100)
    age: int | None = Field(default=None, ge=5, le=21)


class PinUpdateResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    status: str
    user_id: UUID = Field(alias="userId")
    login_identifier: str | None = Field(alias="loginIdentifier")
    session: SessionResponse | None = None
    pin_length: Literal[4] = Field(default=4, alias="pinLength")


class PinResetRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    school_code: str = Field(alias="schoolCode", min_length=2, max_length=50)
    login_identifier: str = Field(alias="loginIdentifier", min_length=1, max_length=60)


class PasswordResetCompleteRequest(BaseModel):
    token: str = Field(min_length=32, max_length=512)
    password: str = Field(min_length=8, max_length=1024)


class PasswordChangeRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    current_password: str = Field(alias="currentPassword", min_length=8, max_length=1024)
    new_password: str = Field(alias="newPassword", min_length=8, max_length=1024)
    end_other_sessions: bool = Field(default=True, alias="endOtherSessions")


class SchoolRegistrationRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    school_name: str = Field(alias="schoolName", min_length=2, max_length=255)
    admin_name: str = Field(alias="adminName", min_length=2, max_length=200)
    email: EmailStr
    password: str = Field(min_length=8, max_length=1024)

    @field_validator("school_name", "admin_name")
    @classmethod
    def _must_not_be_blank(cls, value: str) -> str:
        """min_length counts characters, so "  " reached the handler.

        There it named a school nothing at all, and raised IndexError on the
        administrator's name split - a 500 for what is a bad request.
        """
        stripped = value.strip()
        if len(stripped) < 2:
            raise ValueError("must contain at least two non-blank characters")
        return stripped


class InvitationRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    #: Only the roles this flow can actually create. It used to declare the
    #: full UserRole enum and then reject three of its five values in a
    #: pattern, so a client generated from the spec would send
    #: parent_guardian and 422 at runtime. Parents are not invited here:
    #: they arrive through the consent link, which is the only place the
    #: child they belong to is known.
    role: InvitableRole = InvitableRole.TEACHER
    first_name: str | None = Field(default=None, alias="firstName", max_length=100)
    last_name: str | None = Field(default=None, alias="lastName", max_length=100)
    email: EmailStr | None = None
    parent_contact: str | None = Field(default=None, alias="parentContact", max_length=255)
    class_id: UUID | None = Field(default=None, alias="classId")
    #: Several classes, each with the subject the teacher takes to it.
    #:
    #: A subject teacher covering six classes is normal, and one invitation
    #: per class meant inviting the same person six times on day one of
    #: setup. Lydia approved this on 20 November. The subject is required per
    #: class because SCRUM-194 means a teacher cannot be assigned without
    #: one, so an invitation naming a class and no subject could never be
    #: applied - better refused when it is written than discovered at
    #: acceptance.
    #:
    #: classId above is untouched and keeps its old meaning. It is recorded
    #: and, for a teacher, still not applied: applying it would mean
    #: inventing a subject, and changing what invitations already sent do on
    #: acceptance would be a surprise. T15.
    classes: list["InvitedClass"] = Field(default_factory=list, max_length=40)


class InvitedClass(BaseModel):
    """One class an invited teacher will hold, and the subject they take."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    class_id: UUID = Field(alias="classId")
    #: A SchoolSubject id rather than a name. The school's own subject list is
    #: what the invite screen picks from, and resolving a name here would
    #: duplicate the spelling machinery that exists precisely because two
    #: spellings of one subject is a real problem.
    subject_id: UUID = Field(alias="subjectId")


class JoinRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    password: str | None = Field(default=None, min_length=8, max_length=1024)
    pin: StudentPin | None = None
    first_name: str | None = Field(default=None, alias="firstName", max_length=100)
    last_name: str | None = Field(default=None, alias="lastName", max_length=100)
    #: The child's age, stored on the account rather than used once to pick a
    #: baseline band and then thrown away. The class-code path already sent
    #: this; an invite-link child had no age on their account at all, so
    #: nothing downstream that bands by age could see them.
    #:
    #: Only read for a student, and only where the roster has no date of birth
    #: to compute from - a date of birth is the better source and is never
    #: overwritten by this.
    age: int | None = Field(default=None, ge=2, le=25)


class ParentRightRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    request_type: ParentRightType = Field(alias="requestType")
    reason: str | None = Field(default=None, max_length=2000)


SHARED_DEVICE_SHAPES = ("circle", "triangle", "diamond", "square", "hexagon", "star")
SHARED_DEVICE_COLOURWAYS = ("navy", "near_black", "cream_elevated")
SHARED_DEVICE_AVATARS = tuple(
    (shape, colourway) for shape in SHARED_DEVICE_SHAPES for colourway in SHARED_DEVICE_COLOURWAYS
)


class SharedDeviceProvisionRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    student_ids: list[UUID] = Field(alias="studentIds", min_length=1, max_length=6)

    @field_validator("student_ids")
    @classmethod
    def profiles_are_distinct(cls, value: list[UUID]) -> list[UUID]:
        if len(set(value)) != len(value):
            raise ValueError("studentIds must not contain duplicates")
        return value


class SharedDeviceAvatar(BaseModel):
    shape: Literal["circle", "triangle", "diamond", "square", "hexagon", "star"]
    colourway: Literal["navy", "near_black", "cream_elevated"]


class SharedDeviceProfileResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    student_id: UUID = Field(alias="studentId")
    first_name: str | None = Field(alias="firstName")
    login_identifier: str = Field(alias="loginIdentifier")
    avatar: SharedDeviceAvatar


class SharedDeviceProvisionResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    device_id: UUID = Field(alias="deviceId")
    profiles: list[SharedDeviceProfileResponse]
    shapes: list[str]
    colourways: list[str]


@router.put(
    "/shared-devices/{device_id}/profiles",
    response_model=SharedDeviceProvisionResponse,
)
async def provision_shared_device_profiles(
    device_id: UUID,
    payload: SharedDeviceProvisionRequest,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> dict[str, object]:
    """Assign non-colliding sign-in tiles before a tablet is handed over."""

    actor = await require_school_actor(
        session,
        principal,
        roles={UserRole.TEACHER, UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN},
    )
    students = (
        await session.scalars(
            select(User).where(
                User.id.in_(payload.student_ids),
                User.school_id == actor.school_id,
                User.role == UserRole.STUDENT,
                User.status == UserStatus.ACTIVE,
            )
        )
    ).all()
    students_by_id = {student.id: student for student in students}
    if set(students_by_id) != set(payload.student_ids):
        raise HTTPException(status_code=404, detail="One or more students were not found")
    if any(student.login_identifier is None for student in students):
        raise HTTPException(status_code=409, detail="Every device profile needs a login identifier")

    foreign_device = await session.scalar(
        select(SharedDeviceProfile.id).where(
            SharedDeviceProfile.device_id == device_id,
            SharedDeviceProfile.school_id != actor.school_id,
        )
    )
    if foreign_device is not None:
        # Do not reveal that another school has provisioned this identifier.
        raise HTTPException(status_code=404, detail="Shared device not found")

    existing = (
        await session.scalars(
            select(SharedDeviceProfile).where(
                SharedDeviceProfile.device_id == device_id,
                SharedDeviceProfile.school_id == actor.school_id,
            )
        )
    ).all()
    requested = set(payload.student_ids)
    await session.execute(
        delete(SharedDeviceProfile).where(
            SharedDeviceProfile.device_id == device_id,
            SharedDeviceProfile.school_id == actor.school_id,
            SharedDeviceProfile.student_id.not_in(requested),
        )
    )
    retained = {item.student_id: item for item in existing if item.student_id in requested}
    # SCRUM-314: the avatar belongs to the child. A child who already has one
    # keeps it here, so their identity does not change when they pick up a
    # different tablet, and the collision rule applies only where it is
    # useful - choosing one for a child who has none yet, excluding what the
    # other children on this tablet already hold.
    students = {
        student.id: student
        for student in await session.scalars(select(User).where(User.id.in_(requested)))
    }
    taken = {
        (student.avatar_shape, student.avatar_colourway)
        for student in students.values()
        if student.avatar_shape and student.avatar_colourway
    }
    unclaimed = iter(combo for combo in SHARED_DEVICE_AVATARS if combo not in taken)
    for student_id in payload.student_ids:
        student = students.get(student_id)
        if student is None:
            continue
        if not (student.avatar_shape and student.avatar_colourway):
            student.avatar_shape, student.avatar_colourway = next(unclaimed)
        if student_id in retained:
            continue
        record = SharedDeviceProfile(
            device_id=device_id,
            school_id=actor.school_id,
            student_id=student_id,
            avatar_shape=student.avatar_shape,
            avatar_colourway=student.avatar_colourway,
            provisioned_by_user_id=actor.id,
        )
        session.add(record)
        retained[student_id] = record
    await session.commit()
    return {
        "deviceId": device_id,
        "profiles": [
            {
                "studentId": student_id,
                "firstName": students_by_id[student_id].first_name,
                "loginIdentifier": students_by_id[student_id].login_identifier,
                "avatar": {
                    # The child's, so a tile shows the same avatar on every
                    # tablet rather than whatever this one was given.
                    "shape": students[student_id].avatar_shape,
                    "colourway": students[student_id].avatar_colourway,
                },
            }
            for student_id in payload.student_ids
        ],
        "shapes": list(SHARED_DEVICE_SHAPES),
        "colourways": list(SHARED_DEVICE_COLOURWAYS),
    }


@router.post("/auth/school-code/verify", response_model=SchoolCodeResponse)
async def verify_school_code(
    payload: SchoolCodeRequest,
    session: DatabaseSession,
) -> dict[str, object]:
    school = await session.scalar(
        select(School).where(func.lower(School.school_code) == payload.school_code.casefold())
    )
    if school is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="School code not found")
    classes = (
        await session.scalars(
            select(Class)
            .where(Class.school_id == school.id, Class.archived_at.is_(None))
            .order_by(Class.name)
        )
    ).all()
    return {
        "schoolId": str(school.id),
        "schoolName": school.name,
        "slug": school.school_url_slug,
        "authMethod": school.auth_method.value,
        "classes": [
            {"id": str(item.id), "name": item.name, "yearGroup": item.year_group}
            for item in classes
        ],
    }


@router.get("/schools/by-slug/{school_slug}", response_model=SchoolCodeResponse)
async def school_by_sign_in_slug(
    school_slug: str,
    session: DatabaseSession,
) -> dict[str, object]:
    school = await session.scalar(
        select(School).where(func.lower(School.school_url_slug) == school_slug.casefold())
    )
    if school is None:
        raise HTTPException(status_code=404, detail="School not found")
    classes = list(
        await session.scalars(
            select(Class)
            .where(Class.school_id == school.id, Class.archived_at.is_(None))
            .order_by(Class.name)
        )
    )
    return {
        "schoolId": school.id,
        "schoolName": school.name,
        "slug": school.school_url_slug,
        "authMethod": school.auth_method,
        "classes": [
            {"id": item.id, "name": item.name, "yearGroup": item.year_group} for item in classes
        ],
    }


@router.post(
    "/auth/pin",
    response_model=PinUpdateResponse,
    responses={429: {"description": "too_many_attempts with retryAt"}},
    # Either, not neither: the handler takes an optional principal and
    # behaves differently signed in, so a flat [] told a client the one
    # thing it must not conclude - that sending a bearer changes nothing.
    openapi_extra={"security": [{"HTTPBearer": []}, {}]},
)
async def set_pin(
    payload: PinUpdateRequest,
    principal: OptionalPrincipalDependency,
    session: DatabaseSession,
    auth_service: AuthServiceDependency,
    request: Request,
    response: Response,
) -> dict[str, object]:
    if principal is not None:
        user = await actor_user(session, principal)
        if user.role is not UserRole.STUDENT:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="PIN is for student accounts",
            )
        hasher = credential_hasher()
        identity_digest = _pin_change_digest("student", user.id)
        ip_digest = _pin_change_digest("ip", client_ip(request))
        failures, oldest = await _pin_change_pause(session, identity_digest, ip_digest)
        if failures >= PIN_CHANGE_MAX_ATTEMPTS and oldest is not None:
            raise _pin_change_throttled(oldest + PIN_CHANGE_WINDOW)
        if user.pin_hash is not None and not await hasher.verify_pin_async(
            user.pin_hash, payload.current_pin or ""
        ):
            now = datetime.now(UTC)
            session.add(
                AuthLoginAttempt(
                    identity_digest=identity_digest,
                    ip_digest=ip_digest,
                    succeeded=False,
                    occurred_at=now,
                )
            )
            await session.commit()
            failures, oldest = await _pin_change_pause(session, identity_digest, ip_digest)
            if failures >= PIN_CHANGE_MAX_ATTEMPTS and oldest is not None:
                raise _pin_change_throttled(oldest + PIN_CHANGE_WINDOW)
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "code": "current_pin_required",
                    "message": (
                        "Enter the PIN you use now before choosing a new one. "
                        "If you cannot remember it, your teacher can reset it."
                    ),
                },
            )
        user.pin_hash = await hasher.hash_pin_async(payload.pin)
        user.auth_method = AuthMethod.PIN
        await session.execute(
            delete(AuthLoginAttempt).where(
                AuthLoginAttempt.identity_digest == identity_digest,
            )
        )
        await session.commit()
        return {
            "status": "updated",
            "userId": user.id,
            "loginIdentifier": user.login_identifier,
            "session": None,
        }

    if not payload.onboarding_token or not payload.first_name:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="onboardingToken and firstName are required before sign-in",
        )
    grant = await session.scalar(
        select(StudentOnboardingGrant).where(
            StudentOnboardingGrant.token_digest == _digest(payload.onboarding_token),
            StudentOnboardingGrant.used_at.is_(None),
            StudentOnboardingGrant.expires_at > datetime.now(UTC),
        )
    )
    if grant is None:
        raise HTTPException(status_code=404, detail="Onboarding session is invalid or expired")
    identifier = f"NV-{secrets.token_hex(3).upper()}"
    user = User(
        school_id=grant.school_id,
        role=UserRole.STUDENT,
        auth_method=AuthMethod.PIN,
        first_name=payload.first_name.strip(),
        last_name=payload.last_name.strip() if payload.last_name else None,
        login_identifier=identifier,
        # The band, not the age. This used to store str(age) - "11" - which
        # no consumer could match, so the mastery engine's reading seed fell
        # through to its default for every child ever created here. SCRUM-175.
        age_band=band_for_age(payload.age),
        pin_hash=await credential_hasher().hash_pin_async(payload.pin),
        # Same rule as the other two routes into a roster: active only when
        # the school is covered by an invoice that is not overdue. This one
        # activated unconditionally, so a child joining from an invite link
        # bypassed the check the single add was making.
        status=(
            UserStatus.ACTIVE
            if await covered_by_a_current_invoice(session, grant.school_id)
            else UserStatus.INVITED
        ),
    )
    session.add(user)
    await session.flush()
    session.add(StudentClassEnrollment(student_id=user.id, class_id=grant.class_id))
    grant.used_at = datetime.now(UTC)
    await session.commit()
    issued = await auth_service.issue_for_provisioned_user(user.id)
    response.headers["Cache-Control"] = "no-store"
    return {
        "status": "created",
        "userId": user.id,
        "loginIdentifier": identifier,
        "session": SessionResponse.from_issued(issued),
    }


@router.post("/auth/pin/reset", status_code=status.HTTP_202_ACCEPTED)
async def request_pin_reset(
    payload: PinResetRequest,
    session: DatabaseSession,
) -> dict[str, str]:
    school = await session.scalar(
        select(School).where(func.lower(School.school_code) == payload.school_code.casefold())
    )
    student = None
    if school:
        student = await session.scalar(
            select(User).where(
                User.school_id == school.id,
                User.role == UserRole.STUDENT,
                or_(
                    func.lower(User.login_identifier) == payload.login_identifier.casefold(),
                    func.lower(User.admission_number) == payload.login_identifier.casefold(),
                ),
            )
        )
    if student and school:
        from nevo.db.models.frontend_support import Notification

        admins = (
            await session.scalars(
                select(User).where(
                    User.school_id == school.id,
                    User.role.in_({UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN}),
                    User.status == UserStatus.ACTIVE,
                )
            )
        ).all()
        for admin in admins:
            session.add(
                Notification(
                    recipient_id=admin.id,
                    recipient_role=admin.role.value,
                    type="pin_reset_requested",
                    category="account",
                    title="Student needs a new PIN",
                    description=(f"{student.first_name or 'A student'} requested help signing in."),
                    navigates_to=f"/admin/students/{student.id}",
                )
            )
        assignments = (
            await session.execute(
                select(TeacherClassAssignment.teacher_id, TeacherClassAssignment.class_id)
                .join(
                    StudentClassEnrollment,
                    StudentClassEnrollment.class_id == TeacherClassAssignment.class_id,
                )
                .join(User, User.id == TeacherClassAssignment.teacher_id)
                .where(
                    StudentClassEnrollment.student_id == student.id,
                    TeacherClassAssignment.removed_at.is_(None),
                    User.status == UserStatus.ACTIVE,
                )
                .order_by(TeacherClassAssignment.class_id)
            )
        ).all()
        notified = set()
        for teacher_id, class_id in assignments:
            if teacher_id in notified:
                continue
            notified.add(teacher_id)
            session.add(
                Notification(
                    recipient_id=teacher_id,
                    recipient_role=UserRole.TEACHER.value,
                    type="pin_reset_requested",
                    category="account",
                    title="Student needs a new PIN",
                    description=f"{student.first_name or 'A student'} requested help signing in.",
                    navigates_to=f"/teacher/students/{student.id}/clear-pin?class={class_id}",
                )
            )
        await session.commit()
    return {"status": "accepted"}


#: S20. A code the app can switch on, where it had only an English sentence.
#: Used, expired and never-issued read the same on purpose: saying which would
#: tell someone holding a guessed token whether it was ever real.
RESET_LINK_INVALID = {
    "code": "reset_link_invalid",
    "message": "Reset link is invalid or expired",
}


@router.post(
    "/auth/password-reset/complete",
    responses={
        400: {
            "description": "reset_link_invalid: the link was used, has expired, "
            "or was never issued. Ask for a new one."
        }
    },
)
async def complete_password_reset(
    payload: PasswordResetCompleteRequest,
    session: DatabaseSession,
) -> dict[str, str]:
    now = datetime.now(UTC)
    record = await session.scalar(
        select(PasswordResetToken).where(
            PasswordResetToken.token_digest == _digest(payload.token),
            PasswordResetToken.used_at.is_(None),
            PasswordResetToken.expires_at > now,
        )
    )
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=RESET_LINK_INVALID,
        )
    user = await session.get(User, record.user_id)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=RESET_LINK_INVALID,
        )
    user.password_hash = await credential_hasher().hash_password_async(payload.password)
    user.auth_method = AuthMethod.EMAIL_PASSWORD
    record.used_at = now
    await session.execute(
        update(AuthSession)
        .where(AuthSession.user_id == user.id, AuthSession.revoked_at.is_(None))
        .values(revoked_at=now, revocation_reason="password_reset")
    )
    await session.commit()
    return {"status": "password_updated"}


@router.get("/auth/sessions", response_model=list[AuthSessionRecordResponse])
async def list_auth_sessions(
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> list[dict[str, object]]:
    now = datetime.now(UTC)
    rows = (
        await session.scalars(
            select(AuthSession)
            .where(AuthSession.user_id == principal.user_id)
            .order_by(AuthSession.created_at.desc())
        )
    ).all()
    return [
        {
            "id": str(item.id),
            "current": item.id == principal.session_id,
            "createdAt": item.created_at,
            "lastSeenAt": item.last_seen_at,
            "expiresAt": item.expires_at,
            "active": item.revoked_at is None and item.expires_at > now,
            "device": item.device,
            "browser": item.browser,
        }
        for item in rows
    ]


@router.post("/auth/sessions/revoke-others", status_code=204)
async def revoke_other_auth_sessions(
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> None:
    await session.execute(
        update(AuthSession)
        .where(
            AuthSession.user_id == principal.user_id,
            AuthSession.id != principal.session_id,
            AuthSession.revoked_at.is_(None),
        )
        .values(
            revoked_at=datetime.now(UTC),
            revocation_reason="user_revoked",
        )
    )
    await session.commit()


@router.delete("/auth/sessions/{session_id}", status_code=204)
async def revoke_auth_session(
    session_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> None:
    record = await session.get(AuthSession, session_id)
    if record is None or record.user_id != principal.user_id:
        raise HTTPException(status_code=404, detail="Session not found")
    if record.revoked_at is None:
        record.revoked_at = datetime.now(UTC)
        record.revocation_reason = "user_revoked"
        await session.commit()


@router.post("/auth/password/change")
async def change_password(
    payload: PasswordChangeRequest,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> dict[str, str]:
    user = await actor_user(session, principal)
    hasher = credential_hasher()
    if not await hasher.verify_password_async(user.password_hash, payload.current_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={
                "code": "current_password_incorrect",
                "message": "The current password did not match.",
            },
        )
    user.password_hash = await hasher.hash_password_async(payload.new_password)
    if payload.end_other_sessions:
        await session.execute(
            update(AuthSession)
            .where(
                AuthSession.user_id == user.id,
                AuthSession.id != principal.session_id,
                AuthSession.revoked_at.is_(None),
            )
            .values(revoked_at=datetime.now(UTC), revocation_reason="password_change")
        )
    await session.commit()
    return {"status": "password_updated"}


class SchoolRegistrationResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    school_id: UUID = Field(alias="schoolId")
    admin_id: UUID = Field(alias="adminId")
    school_code: str = Field(alias="schoolCode")


@router.post(
    "/schools/register",
    response_model=SchoolRegistrationResponse,
    status_code=status.HTTP_201_CREATED,
)
async def register_school(
    payload: SchoolRegistrationRequest,
    request: Request,
    session: DatabaseSession,
) -> SchoolRegistrationResponse:
    existing_id = await session.scalar(
        select(User.id).where(func.lower(User.email) == str(payload.email).casefold())
    )
    if existing_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email already belongs to an account",
        )
    school_name = payload.school_name
    admin_name = payload.admin_name
    school_id, user_id, admin_id = uuid4(), uuid4(), uuid4()
    slug_base = "-".join(school_name.casefold().split())[:80] or "school"
    school = School(
        id=school_id,
        name=school_name,
        school_code=new_school_code(),
        school_url_slug=f"{slug_base}-{secrets.token_hex(2)}",
        auth_method=AuthMethod.EMAIL_PASSWORD,
    )
    # A blank name is a 422, not a 500. split() on an empty string returns an
    # empty list and names[0] would raise, which is a server fault reported for
    # a client mistake.
    names = admin_name.split(maxsplit=1) or [""]
    user = User(
        id=user_id,
        school_id=school_id,
        role=UserRole.OTHER_ADMIN,
        auth_method=AuthMethod.EMAIL_PASSWORD,
        first_name=names[0],
        last_name=names[1] if len(names) > 1 else None,
        email=str(payload.email).casefold(),
        password_hash=await credential_hasher().hash_password_async(payload.password),
        status=UserStatus.ACTIVE,
    )
    # These models intentionally use raw UUID foreign keys rather than ORM
    # relationships. Flush each dependency tier so SQLAlchemy cannot schedule
    # the admin row before the user it references.
    session.add(school)
    await session.flush()
    session.add(user)
    await session.flush()
    session.add(
        Notification(
            recipient_id=user_id,
            recipient_role=UserRole.OTHER_ADMIN.value,
            type=NotificationType.ADMIN_WELCOME.value,
            title="Your school workspace is ready",
            description="You can now add your team, classes, and learners.",
            navigates_to="/admin/overview",
            category="account",
        )
    )
    session.add(
        Admin(
            id=admin_id,
            user_id=user_id,
            school_id=school_id,
            access_level=AdminAccessLevel.SENIOR,
        )
    )
    await session.flush()
    # One statement for every scope. Seven separate inserts meant seven round
    # trips to the database, which is most of what registration used to spend
    # its time on.
    await session.execute(
        insert(AdminScopeAssignment),
        [
            {
                "admin_id": admin_id,
                "scope": scope,
                "granted_by_user_id": user_id,
            }
            for scope in PermissionScope
        ],
    )
    session.add(
        LearningSupportGrant(
            school_id=school_id,
            holder_user_id=user_id,
            granted_by_user_id=user_id,
        )
    )
    try:
        await session.commit()
    except IntegrityError as error:
        # Two registrations for the same address can both pass the check above
        # before either commits. The loser is a duplicate, not a server fault.
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email already belongs to an account",
        ) from error
    # The first email Nevo ever sends anyone. The account is the highest
    # permission in its tenant, and until this is answered it can read the
    # console and write nothing to it.
    confirmation_token = await _start_email_confirmation(session, user)
    # Sent off the request. Inline, registration spent most of its three and a
    # half seconds waiting on Resend, and a slow provider held a school on the
    # signup form after its account had already been written. The invitation
    # path already worked this way. SCRUM-118.
    recipient, greeting_name = str(user.email), user.first_name
    spawn(
        lambda: _send_email_confirmation(request, recipient, greeting_name, confirmation_token),
        name=f"confirmation-email-{user_id}",
    )
    return SchoolRegistrationResponse(
        schoolId=school_id,
        adminId=user_id,
        schoolCode=school.school_code,
    )


async def _start_email_confirmation(session: DatabaseSession, user: User) -> str:
    from nevo.api.email_confirmation import issue_confirmation

    _, token = await issue_confirmation(session, user)
    await session.commit()
    return token


async def _send_email_confirmation(
    request: Request, to: str, admin_name: str | None, token: str
) -> None:
    from nevo.api.email_confirmation import send_confirmation

    try:
        mailer = _mailer(request)
    except HTTPException:
        # No mail provider configured is not a failed registration: the school
        # exists, and the console offers a resend.
        return
    # Takes the address and the name rather than the User row: this runs after
    # the request's session is closed, and touching the row there would be a
    # lazy load against nothing.
    await send_confirmation(mailer, to=to, token=token, admin_name=admin_name)


#: A role that is no longer invitable but may sit on a row created before
#: SCRUM-215. Refused loudly wherever it is met, rather than accepted and
#: quietly doing nothing: a stale caller should fail where it can be seen.
def _refuse_student_invitation(role: str) -> None:
    if role != UserRole.STUDENT.value:
        return
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail={
            "code": "student_not_invitable",
            "message": (
                "A child is never sent a link. They appear on the roster when "
                "the school uploads it and sign in with their Student ID, the "
                "school code and a PIN."
            ),
        },
    )


async def _invited_class_rows(
    session: AsyncSession, invitation_id: UUID
) -> list[tuple[UUID, str | None, UUID, str | None]]:
    """The classes on one invitation, with the names a screen needs.

    One query with both joins rather than a lookup per class: an invitation
    can carry forty, and at ~280ms a round trip that would be a visible wait
    on a screen that just created one.
    """
    return list(
        (
            await session.execute(
                select(
                    SchoolInvitationClass.class_id,
                    Class.name,
                    SchoolInvitationClass.school_subject_id,
                    SchoolSubject.name,
                )
                .outerjoin(Class, Class.id == SchoolInvitationClass.class_id)
                .outerjoin(
                    SchoolSubject,
                    SchoolSubject.id == SchoolInvitationClass.school_subject_id,
                )
                .where(SchoolInvitationClass.invitation_id == invitation_id)
                .order_by(Class.name)
            )
        ).all()
    )


async def _invited_class_rows_for(
    session: AsyncSession, invitation_ids: list[UUID]
) -> dict[UUID, list[dict[str, str | None]]]:
    """_invited_class_rows for a whole page of invitations, in one query.

    The list route showed no classes at all (S8, 25 November): only create
    and reissue carried them. One grouped query, never one per invitation.
    """

    if not invitation_ids:
        return {}
    rows = (
        await session.execute(
            select(
                SchoolInvitationClass.invitation_id,
                SchoolInvitationClass.class_id,
                Class.name,
                SchoolInvitationClass.school_subject_id,
                SchoolSubject.name,
            )
            .outerjoin(Class, Class.id == SchoolInvitationClass.class_id)
            .outerjoin(SchoolSubject, SchoolSubject.id == SchoolInvitationClass.school_subject_id)
            .where(SchoolInvitationClass.invitation_id.in_(invitation_ids))
            .order_by(SchoolInvitationClass.invitation_id, Class.name)
        )
    ).all()
    grouped: dict[UUID, list[dict[str, str | None]]] = {}
    for invitation_id, class_id, class_name, subject_id, subject_name in rows:
        grouped.setdefault(invitation_id, []).append(
            {
                "classId": str(class_id),
                "className": class_name,
                "subjectId": str(subject_id),
                "subjectName": subject_name,
            }
        )
    return grouped


async def _attach_invited_classes(
    session: AsyncSession,
    *,
    record: SchoolInvitation,
    teacher: User,
) -> None:
    """Give an accepting teacher every class their invitation named.

    In the caller's transaction, deliberately: the account and its classes
    land together or not at all.

    Attributed to whoever wrote the invitation rather than to the teacher
    accepting it, because the decision that this person teaches this class
    was the administrator's. Re-accepting cannot double up: an assignment
    that is already live for the same class and subject is left alone.
    """
    invited = list(
        await session.scalars(
            select(SchoolInvitationClass).where(SchoolInvitationClass.invitation_id == record.id)
        )
    )
    if not invited:
        return
    existing = {
        (row.class_id, row.school_subject_id)
        for row in await session.scalars(
            select(TeacherClassAssignment).where(
                TeacherClassAssignment.teacher_id == teacher.id,
                TeacherClassAssignment.removed_at.is_(None),
            )
        )
    }
    now = datetime.now(UTC)
    for item in invited:
        if (item.class_id, item.school_subject_id) in existing:
            continue
        session.add(
            TeacherClassAssignment(
                school_id=record.school_id,
                teacher_id=teacher.id,
                class_id=item.class_id,
                school_subject_id=item.school_subject_id,
                # CO_TEACHER, not PRIMARY. Primary is the class's own
                # teacher, and deciding that an invited subject teacher holds
                # that position is a policy call nobody has made - it would
                # also collide with whoever already has it.
                role=TeacherAssignmentRole.CO_TEACHER,
                source=TeacherAssignmentSource.MANUAL,
                source_reference=f"invitation:{record.id}",
                assigned_by_user_id=record.created_by_id,
                assigned_at=now,
            )
        )
    await session.flush()


async def _checked_invited_classes(
    payload: "InvitationRequest",
    actor: User,
    session: AsyncSession,
) -> list[tuple[UUID, UUID]]:
    """The classes and subjects this invitation may carry, or a refusal.

    Checked here rather than at acceptance. The teacher accepting has no way
    to fix a class that was deleted or a subject that belongs to another
    school, and discovering it then means they have set a password and
    arrived holding nothing. T15.
    """
    if not payload.classes:
        return []
    if payload.role != "teacher":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "code": "classes_are_for_teachers",
                "message": "Only a teacher invitation carries classes to teach.",
            },
        )
    pairs: list[tuple[UUID, UUID]] = []
    seen: set[tuple[UUID, UUID]] = set()
    for item in payload.classes:
        pair = (item.class_id, item.subject_id)
        if pair in seen:
            # A duplicated pair is the caller repeating itself, not two
            # assignments. Dropped rather than refused: the intent is clear.
            continue
        seen.add(pair)
        school_class = await session.get(Class, item.class_id)
        if (
            school_class is None
            or school_class.school_id != actor.school_id
            or school_class.archived_at is not None
        ):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"code": "class_not_found", "classId": str(item.class_id)},
            )
        subject = await session.get(SchoolSubject, item.subject_id)
        if subject is None or subject.school_id != actor.school_id:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"code": "subject_not_found", "subjectId": str(item.subject_id)},
            )
        pairs.append(pair)
    return pairs


async def _create_invitation(
    payload: InvitationRequest,
    actor: User,
    session: DatabaseSession,
    mailer: ResendEmailDelivery,
    *,
    defer_delivery: bool = False,
) -> dict[str, object]:
    if payload.email:
        # Ruling C1: one email, one account type. An address that already
        # holds a personal (/me) account cannot also be a school account, and
        # saying so beats a teacher who cannot be invited with nobody knowing
        # why. The school already holds the address, so naming the reason
        # tells it nothing about anyone it does not already know.
        held_individually = await session.scalar(
            select(User.id).where(
                func.lower(User.email) == str(payload.email).casefold(),
                User.account_type == "individual",
            )
        )
        if held_individually is not None:
            raise HTTPException(
                409,
                detail={
                    "code": "email_held_by_individual_account",
                    "message": (
                        "This address already belongs to a personal Nevo account. "
                        "Invite them with a different address."
                    ),
                },
            )
    if payload.role == "teacher" and payload.email:
        existing = await session.scalar(
            select(SchoolInvitation)
            .where(
                SchoolInvitation.school_id == actor.school_id,
                SchoolInvitation.role == "teacher",
                SchoolInvitation.email == str(payload.email).casefold(),
                SchoolInvitation.status == "pending",
            )
            .order_by(SchoolInvitation.created_at.desc())
            .limit(1)
        )
        if existing is not None:
            reserved = await session.get(User, existing.id)
            conflict = reserved is not None and not _reserved_teacher_matches(existing, reserved)
            raise HTTPException(
                409,
                detail={
                    "code": "invited_teacher_conflict"
                    if conflict
                    else "invitation_already_pending",
                    "message": (
                        "The reserved teacher account needs an administrator's "
                        "review before another link is sent."
                        if conflict
                        else "This teacher already has an invitation. Resend "
                        "that invitation instead."
                    ),
                    "invitationId": str(existing.id),
                },
            )
        revoked = await session.scalar(
            select(SchoolInvitation)
            .where(
                SchoolInvitation.school_id == actor.school_id,
                SchoolInvitation.role == "teacher",
                SchoolInvitation.email == str(payload.email).casefold(),
                SchoolInvitation.status == "revoked",
            )
            .order_by(SchoolInvitation.created_at.desc())
            .limit(1)
        )
        revoked_user = await session.get(User, revoked.id) if revoked is not None else None
        if (
            revoked_user is not None
            and revoked_user.status == UserStatus.DEACTIVATED
            and revoked_user.deactivated_at == revoked.revoked_at
        ):
            raise HTTPException(
                409,
                detail={
                    "code": "invitation_reissue_available",
                    "message": (
                        "Reissue the original teacher invitation to keep its "
                        "reserved class assignments."
                    ),
                    "invitationId": str(revoked.id),
                },
            )
    if payload.class_id:
        school_class = await session.get(Class, payload.class_id)
        if school_class is None or school_class.school_id != actor.school_id:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Class not found")
    # Every class and subject checked before the invitation exists, because an
    # invitation that cannot be applied is worse than one refused on the way
    # in - the teacher would set a password and arrive holding nothing.
    invited_classes = await _checked_invited_classes(payload, actor, session)
    token = secrets.token_urlsafe(32)
    record = SchoolInvitation(
        school_id=actor.school_id,
        role=payload.role,
        first_name=payload.first_name,
        last_name=payload.last_name,
        email=str(payload.email).casefold() if payload.email else None,
        parent_contact=payload.parent_contact,
        class_id=payload.class_id,
        token_digest=_digest(token),
        expires_at=datetime.now(UTC) + timedelta(days=14),
        created_by_id=actor.id,
    )
    session.add(record)
    await session.flush()
    for class_id, subject_id in invited_classes:
        session.add(
            SchoolInvitationClass(
                invitation_id=record.id,
                class_id=class_id,
                school_subject_id=subject_id,
            )
        )
    await session.commit()
    delivery_status = "not_requested"
    if record.email and defer_delivery:
        # A bulk import can carry five hundred rows. Sending each email while
        # the caller waits turns a roster upload into minutes of provider
        # round trips, so the rows are created now and the sending follows.
        invitation_id = record.id
        recipient = record.email

        async def deliver() -> None:
            try:
                await _send_invitation(mailer, record, token)
            except EmailDeliveryUnavailableError:
                logger.warning(
                    "Invitation %s to %s was not sent: email is not configured",
                    invitation_id,
                    recipient,
                )

        spawn(deliver, name=f"invitation-email-{invitation_id}")
        delivery_status = "queued"
    elif record.email:
        try:
            await _send_invitation(mailer, record, token)
            delivery_status = "sent"
        except EmailDeliveryUnavailableError:
            delivery_status = "email_not_configured"
    return {
        "id": str(record.id),
        "token": token,
        "status": record.status,
        "classId": record.class_id,
        "classes": [
            {
                "classId": str(class_id),
                "className": class_name,
                "subjectId": str(subject_id),
                "subjectName": subject_name,
            }
            for class_id, class_name, subject_id, subject_name in await _invited_class_rows(
                session, record.id
            )
        ],
        "createdAt": record.created_at,
        "expiresAt": record.expires_at,
        "deliveryStatus": delivery_status,
        "consentStatus": record.consent_request_status,
    }


@router.post("/invites", response_model=InvitationResponse, status_code=status.HTTP_201_CREATED)
async def create_invite(
    payload: InvitationRequest,
    principal: PrincipalDependency,
    session: DatabaseSession,
    request: Request,
) -> dict[str, object]:
    actor = await require_school_actor(session, principal, roles={"senco_admin", "other_admin"})
    return await _create_invitation(payload, actor, session, _mailer(request))


@router.post(
    "/invites/bulk",
    response_model=BulkInvitationResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_bulk_invites(
    payloads: list[InvitationRequest],
    principal: PrincipalDependency,
    session: DatabaseSession,
    request: Request,
) -> dict[str, object]:
    actor = await require_school_actor(session, principal, roles={"senco_admin", "other_admin"})
    created, rejected = [], []
    for index, payload in enumerate(payloads[:500]):
        try:
            created.append(
                await _create_invitation(
                    payload,
                    actor,
                    session,
                    _mailer(request),
                    defer_delivery=True,
                )
            )
        except HTTPException as error:
            detail = error.detail
            rejected.append(
                {
                    "row": index + 1,
                    "reason": (
                        detail.get("message") or detail.get("code") or "Invitation refused"
                        if isinstance(detail, dict)
                        else str(detail)
                    ),
                    "code": detail.get("code") if isinstance(detail, dict) else None,
                    "value": str(payload.email or payload.class_id or payload.role),
                }
            )
    return {"created": created, "rejected": rejected}


@router.get("/invites", response_model=list[InvitationResponse])
async def list_invites(
    principal: PrincipalDependency,
    session: DatabaseSession,
    status_filter: str | None = Query(default=None, alias="status"),
) -> list[dict[str, object]]:
    actor = await require_school_actor(session, principal, roles={"senco_admin", "other_admin"})
    query = select(SchoolInvitation).where(SchoolInvitation.school_id == actor.school_id)
    if status_filter:
        query = query.where(
            SchoolInvitation.status
            == ("pending" if status_filter == "conflicted" else status_filter)
        )
    rows = (await session.scalars(query.order_by(SchoolInvitation.created_at.desc()))).all()
    classes_by_invitation = await _invited_class_rows_for(session, [row.id for row in rows])
    reserved = {
        row.id: await session.get(User, row.id)
        for row in rows
        if row.role == "teacher" and row.status == "pending"
    }
    items = [
        {
            "id": str(item.id),
            "role": item.role,
            "email": item.email,
            "name": " ".join(filter(None, (item.first_name, item.last_name))),
            "status": (
                "conflicted"
                if item.id in reserved
                and reserved[item.id] is not None
                and not _reserved_teacher_matches(item, reserved[item.id])
                else item.status
            ),
            "classId": item.class_id,
            # S8: the same classes create and reissue return, so a teacher
            # invited with several classes shows them in the list too.
            "classes": classes_by_invitation.get(item.id, []),
            "createdAt": item.created_at,
            "expiresAt": item.expires_at,
            "consentStatus": item.consent_request_status,
        }
        for item in rows
    ]
    return (
        [item for item in items if item["status"] == "conflicted"]
        if status_filter == "conflicted"
        else items
    )


def _reserved_teacher_matches(record: SchoolInvitation, user: User) -> bool:
    return (
        user.school_id == record.school_id
        and user.role == UserRole.TEACHER
        and user.status == UserStatus.INVITED
        and user.email == record.email
    )


@router.patch("/invites/{invitation_id}/resend", response_model=InvitationResponse)
async def resend_invite(
    invitation_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    request: Request,
) -> dict[str, object]:
    actor = await require_school_actor(session, principal, roles={"senco_admin", "other_admin"})
    record = await session.get(SchoolInvitation, invitation_id)
    if record is None or record.school_id != actor.school_id or record.status != "pending":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invitation not found")
    # The role is a stored string, so a row created before SCRUM-215 can still
    # be reached here even though none can be created now.
    _refuse_student_invitation(record.role)
    if record.role == "teacher":
        reserved = await session.get(User, record.id)
        if reserved is not None and not _reserved_teacher_matches(record, reserved):
            raise HTTPException(
                409,
                detail={
                    "code": "invited_teacher_conflict",
                    "message": (
                        "This invitation cannot be accepted. Ask a school "
                        "administrator to review the reserved teacher account "
                        "before sending another link."
                    ),
                },
            )
    token = secrets.token_urlsafe(32)
    record.token_digest = _digest(token)
    record.expires_at = datetime.now(UTC) + timedelta(days=14)
    await session.commit()
    delivery_status = "not_requested"
    if record.email:
        try:
            await _send_invitation(_mailer(request), record, token)
            delivery_status = "sent"
        except EmailDeliveryUnavailableError:
            delivery_status = "email_not_configured"
    if delivery_status == "sent" and record.school_id is not None:
        # S53: the activation warning for this teacher goes once the
        # invitation has actually gone.
        from nevo.delivery_failures import clear_delivery_failure

        await clear_delivery_failure(
            session, record.school_id, kind="teacher_invitation", user_id=record.id
        )
        await session.commit()
    return {
        "id": str(record.id),
        "token": token,
        "expiresAt": record.expires_at,
        "deliveryStatus": delivery_status,
        "consentStatus": record.consent_request_status,
        "classId": record.class_id,
        "createdAt": record.created_at,
    }


@router.post("/invites/{invitation_id}/reissue", response_model=InvitationResponse)
async def reissue_teacher_invite(
    invitation_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    request: Request,
) -> dict[str, object]:
    actor = await require_school_actor(session, principal, roles={"senco_admin", "other_admin"})
    record = await session.get(SchoolInvitation, invitation_id, with_for_update=True)
    if record is None or record.school_id != actor.school_id or record.role != "teacher":
        raise HTTPException(404, detail={"code": "invitation_not_found"})
    if record.status != "revoked" or record.revoked_at is None or not record.email:
        raise HTTPException(409, detail={"code": "invitation_not_reissuable"})
    user = await session.get(User, record.id, with_for_update=True)
    if (
        user is None
        or user.school_id != actor.school_id
        or user.role != UserRole.TEACHER
        or user.status != UserStatus.DEACTIVATED
        or user.deactivated_at != record.revoked_at
    ):
        raise HTTPException(409, detail={"code": "reserved_teacher_state_changed"})
    other = await session.scalar(
        select(User.id)
        .where(
            User.school_id == actor.school_id,
            User.email == record.email,
            User.id != user.id,
            User.status.in_([UserStatus.ACTIVE, UserStatus.INVITED]),
        )
        .limit(1)
    )
    if other is not None:
        raise HTTPException(409, detail={"code": "teacher_email_in_use"})
    assignments = list(
        await session.scalars(
            select(TeacherClassAssignment)
            .where(
                TeacherClassAssignment.teacher_id == user.id,
                TeacherClassAssignment.removed_at == record.revoked_at,
            )
            .with_for_update()
        )
    )
    for assignment in assignments:
        conflict = await session.scalar(
            select(TeacherClassAssignment.id)
            .where(
                TeacherClassAssignment.class_id == assignment.class_id,
                TeacherClassAssignment.removed_at.is_(None),
                or_(
                    and_(
                        TeacherClassAssignment.teacher_id == user.id,
                        TeacherClassAssignment.school_subject_id.is_not_distinct_from(
                            assignment.school_subject_id
                        ),
                    ),
                    TeacherClassAssignment.role == assignment.role
                    if assignment.role.value == "primary"
                    else False,
                ),
            )
            .limit(1)
        )
        if conflict is not None:
            raise HTTPException(409, detail={"code": "teacher_assignment_conflict"})
    now = datetime.now(UTC)
    token = secrets.token_urlsafe(32)
    record.status = "pending"
    record.revoked_at = None
    record.token_digest = _digest(token)
    record.expires_at = now + timedelta(days=14)
    user.status = UserStatus.INVITED
    user.deactivated_at = None
    user.email = record.email
    for assignment in assignments:
        assignment.removed_at = None
    await session.commit()
    delivery_status = "not_requested"
    try:
        await _send_invitation(_mailer(request), record, token)
        delivery_status = "sent"
    except EmailDeliveryUnavailableError:
        delivery_status = "email_not_configured"
    return {
        "id": record.id,
        "token": token,
        "role": record.role,
        "email": record.email,
        "status": record.status,
        "classId": record.class_id,
        "createdAt": record.created_at,
        "expiresAt": record.expires_at,
        "deliveryStatus": delivery_status,
    }


def _mailer(request: Request) -> ResendEmailDelivery:
    mailer = getattr(request.app.state, "email_delivery", None)
    if not isinstance(mailer, ResendEmailDelivery):
        raise HTTPException(status_code=503, detail="Email delivery is unavailable")
    return mailer


async def _send_invitation(
    mailer: ResendEmailDelivery,
    record: SchoolInvitation,
    token: str,
) -> None:
    if record.email is None:
        return
    link = join_url(mailer.frontend_base_url, token=token)
    await mailer.send(
        to=record.email,
        subject="Your Nevo invitation",
        text=(
            "You have been invited to join your school on Nevo.\n\n"
            f"Open this secure link to finish setting up your account:\n{link}\n\n"
            "The link expires in 14 days."
        ),
        html=render_email(
            heading="You have been invited to Nevo",
            preheader="Finish setting up your account. The link expires in 14 days.",
            paragraphs=["Your school has invited you to join them on Nevo."],
            cta=("Set up my account", link),
            footnote="This link expires in 14 days and can only be used once.",
        ),
    )


@router.delete("/invites/{invitation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_invite(
    invitation_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> None:
    actor = await require_school_actor(session, principal, roles={"senco_admin", "other_admin"})
    record = await session.get(SchoolInvitation, invitation_id)
    if record is None or record.school_id != actor.school_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invitation not found")
    if record.status != "pending":
        raise HTTPException(409, detail={"code": "invitation_not_pending"})
    record.status = "revoked"
    now = datetime.now(UTC)
    record.revoked_at = now
    reserved_teacher = await session.get(User, record.id)
    if reserved_teacher is not None and reserved_teacher.status == UserStatus.INVITED:
        reserved_teacher.status = UserStatus.DEACTIVATED
        reserved_teacher.deactivated_at = now
        reserved_teacher.email = None
        await session.execute(
            update(TeacherClassAssignment)
            .where(
                TeacherClassAssignment.teacher_id == reserved_teacher.id,
                TeacherClassAssignment.removed_at.is_(None),
            )
            .values(removed_at=now)
        )
    await session.commit()


async def _join_record(token: str, session: DatabaseSession) -> SchoolInvitation:
    record = await session.scalar(
        select(SchoolInvitation).where(SchoolInvitation.token_digest == _digest(token))
    )
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "join_link_invalid", "message": "Join link is invalid."},
        )
    if record.status == "revoked" or record.revoked_at is not None:
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail={"code": "join_link_revoked", "message": "This join link was revoked."},
        )
    if record.expires_at <= datetime.now(UTC):
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail={"code": "join_link_expired", "message": "This join link has expired."},
        )
    if record.status != "pending":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "join_link_used", "message": "This join link was already used."},
        )
    return record


@router.get("/join/{token}", response_model=JoinInspectionResponse)
async def inspect_join(token: str, session: DatabaseSession) -> dict[str, object]:
    record = await _join_record(token, session)
    _refuse_student_invitation(record.role)
    if record.role == "teacher":
        reserved = await session.get(User, record.id)
        if reserved is not None and not _reserved_teacher_matches(record, reserved):
            raise HTTPException(
                409,
                detail={
                    "code": "invited_teacher_conflict",
                    "message": (
                        "This teacher invitation needs a school administrator's "
                        "review before it can be accepted."
                    ),
                    "invitationId": str(record.id),
                },
            )
    school = await session.get(School, record.school_id)
    return {
        "status": "valid",
        "role": record.role,
        "schoolName": school.name if school else None,
        "expiresAt": record.expires_at,
        # The link already knows who it was sent to, so the screen greets an
        # invited teacher by name instead of asking for one we hold.
        "firstName": record.first_name,
        "lastName": record.last_name,
    }


@router.post(
    "/join/{token}/accept",
    response_model=JoinAcceptedResponse,
    status_code=status.HTTP_201_CREATED,
)
async def accept_join(
    token: str,
    payload: JoinRequest,
    session: DatabaseSession,
    request: Request,
    response: Response,
    auth_service: AuthServiceDependency,
) -> dict[str, object]:
    record = await _join_record(token, session)
    # The child branch below is unreachable now: no student invitation can be
    # created, and the historical ones are reported in SCRUM-215 rather than
    # resurrected. Refused rather than deleted, so a stale link fails with a
    # reason instead of quietly creating a child account nobody asked for.
    _refuse_student_invitation(record.role)
    if record.role == "teacher" and not (payload.password and record.email):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Teacher password and email are required",
        )
    student_credentials_valid = payload.pin or (record.email and payload.password)
    if record.role == "student" and not student_credentials_valid:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Student PIN or email and password are required",
        )
    identifier = f"NV-{secrets.token_hex(3).upper()}"
    user = (
        await session.get(User, record.id, with_for_update=True)
        if record.role == "teacher"
        else None
    )
    if user is not None and not _reserved_teacher_matches(record, user):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "invited_teacher_conflict",
                "message": (
                    "This invitation cannot be accepted. Ask a school administrator "
                    "to review the reserved teacher account."
                ),
            },
        )
    new_user = user is None
    user = user or User(
        school_id=record.school_id,
        role=UserRole(record.role),
        auth_method=(
            AuthMethod.EMAIL_PASSWORD if record.email and payload.password else AuthMethod.PIN
        ),
        first_name=payload.first_name or record.first_name,
        last_name=payload.last_name or record.last_name,
        email=record.email,
        login_identifier=identifier if record.role == "student" else None,
        password_hash=(
            await credential_hasher().hash_password_async(payload.password)
            if payload.password
            else None
        ),
        pin_hash=await credential_hasher().hash_pin_async(payload.pin) if payload.pin else None,
        # An invite-link child had no age on their account at all: the age was
        # used once to pick a baseline band and thrown away, so anything that
        # bands by age could not see them. A date of birth would be better and
        # the roster is where that comes from, so this is only a fallback.
        age_band=band_for_age(payload.age) if record.role == "student" else None,
        status=UserStatus.ACTIVE,
    )
    if not new_user:
        user.first_name = payload.first_name or record.first_name
        user.last_name = payload.last_name or record.last_name
        user.password_hash = await credential_hasher().hash_password_async(payload.password)
        user.status = UserStatus.ACTIVE
    else:
        session.add(user)
    await session.flush()
    if record.class_id and record.role == "student":
        session.add(StudentClassEnrollment(student_id=user.id, class_id=record.class_id))
    # A teacher arrives holding the classes they were invited to. Until now
    # the invitation's class was recorded and, for a teacher, never applied -
    # so somebody invited to a class accepted and arrived attached to
    # nothing, and an administrator had to assign them by hand afterwards.
    #
    # All of them, inside the transaction that activates the account. A
    # part-applied acceptance would leave a teacher holding some of their
    # classes and not others, which looks accepted and is not. T15.
    if record.role == "teacher":
        await _attach_invited_classes(session, record=record, teacher=user)
    record.status, record.accepted_at = "joined", datetime.now(UTC)
    await session.commit()
    consent_status: ConsentStatus | None = None
    if record.role == "student":
        consent_status = ConsentStatus.NOT_SENT
        if record.parent_contact:
            service = getattr(request.app.state, "consent_service", None)
            if isinstance(service, ConsentService):
                method = ParentContactMethod.EMAIL
                try:
                    await service.request_parent_consent(
                        ConsentActor(
                            user_id=record.created_by_id,
                            school_id=record.school_id,
                        ),
                        student_id=user.id,
                        parent_name="Parent or guardian",
                        parent_contact=record.parent_contact,
                        contact_method=method,
                        consent_types=frozenset({ConsentType.DATA_PROCESSING}),
                    )
                    consent_status = ConsentStatus.PENDING
                    record.consent_request_status = ConsentStatus.PENDING.value
                    await session.commit()
                except ConsentError:
                    record.consent_request_status = ConsentStatus.NOT_SENT.value
                    await session.commit()
    # Sign them in. The class-code path already does this, and a child who
    # arrived by invite link has less to fall back on, not more: no school
    # code, so the sign-in screen cannot help them either. Sending them away
    # signed out stranded the account they had just made.
    issued = await auth_service.issue_for_provisioned_user(user.id)
    response.headers["Cache-Control"] = "no-store"
    return {
        "userId": str(user.id),
        "role": user.role.value,
        "loginIdentifier": user.login_identifier,
        "consentStatus": consent_status,
        "session": SessionResponse.from_issued(issued),
    }


class ParentCodeRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    #: The email address or phone number the school holds for this parent.
    contact: str = Field(min_length=3, max_length=255)
    #: Present while setting an account up from a consent link, absent when
    #: signing in later. With it, the contact must be the one the school
    #: entered - a link holder cannot redirect a code elsewhere.
    token: str | None = Field(default=None, max_length=512)


class ParentCodeSentResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    #: Always true. Whether we recognised the contact is deliberately not
    #: said: this surface is tied to named children, so confirming an address
    #: is known would be a way to find out which families use Nevo.
    sent: bool = True
    expires_at: datetime = Field(alias="expiresAt")


class ParentCodeVerifyRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    contact: str = Field(min_length=3, max_length=255)
    code: str = Field(min_length=4, max_length=8, pattern=r"^\d+$")


@router.post(
    "/auth/parent/request-code",
    response_model=ParentCodeSentResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def request_parent_code(
    payload: ParentCodeRequest,
    service: ConsentServiceDependency,
    codes: ParentLoginCodesDependency,
    request: Request,
    response: Response,
) -> ParentCodeSentResponse:
    """Send a sign-in code to the contact a school holds for this parent.

    Answers the same way whether or not the contact is one we know. A "we
    could not find an account" reply on a surface tied to named children is a
    way to find out which families use Nevo, one address at a time.
    """
    account = await service.parent_for_login(
        contact=payload.contact,
        token=payload.token,
    )
    issued = await codes.issue(
        contact=payload.contact,
        parent_user_id=account.user_id if account else None,
    )
    if issued.code is not None and account is not None:
        # Delivered behind the response: the caller is told a code is coming,
        # not made to wait on a mail provider to find out.
        spawn(
            lambda: _deliver_parent_code(
                request,
                account=account,
                code=issued.code or "",
            ),
            name=f"parent-code-{account.user_id}",
        )
    response.headers["Cache-Control"] = "no-store"
    return ParentCodeSentResponse(sent=True, expiresAt=issued.expires_at)


@router.post("/auth/parent/verify-code", response_model=SessionResponse)
async def verify_parent_code(
    payload: ParentCodeVerifyRequest,
    codes: ParentLoginCodesDependency,
    auth_service: AuthServiceDependency,
    response: Response,
) -> SessionResponse:
    """Exchange a code for a session, the same shape every other login returns."""
    parent_user_id = await codes.redeem(contact=payload.contact, code=payload.code)
    if parent_user_id is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={
                "code": "code_invalid",
                "message": "That code is wrong or has expired. Ask for a new one.",
            },
        )
    issued = await auth_service.issue_for_provisioned_user(parent_user_id)
    response.headers["Cache-Control"] = "no-store"
    return SessionResponse.from_issued(issued)


async def _deliver_parent_code(
    request: Request,
    *,
    account: ParentAccount,
    code: str,
) -> None:
    text = (
        f"Your Nevo sign-in code is {code}. It expires in 10 minutes.\n\n"
        "If you did not ask for this, you can ignore it."
    )
    if account.contact_method is ParentContactMethod.EMAIL:
        try:
            await _mailer(request).send(
                to=account.contact,
                subject="Your Nevo sign-in code",
                text=text,
                html=render_email(
                    heading="Your sign-in code",
                    preheader="Use this code to sign in. It expires in 10 minutes.",
                    paragraphs=[
                        "Enter this code to sign in to Nevo:",
                        code,
                        "It expires in 10 minutes and can be used once.",
                    ],
                    footnote=(
                        "If you did not ask to sign in, you can ignore this "
                        "email. Nobody can use the code without your inbox."
                    ),
                ),
            )
        except EmailDeliveryUnavailableError:
            logger.warning("Parent sign-in code not sent: email is not configured")
        return
    logger.warning("Parent sign-in code not sent: the contact is not an email address")


@router.post(
    "/parent/{token}/rights",
    response_model=ParentRightResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def exercise_parent_right(
    token: str,
    payload: ParentRightRequest,
    service: ConsentServiceDependency,
) -> ParentRightResponse:
    """Record a right the parent exercises against their own child's data.

    The token is hashed by the consent token service, not by this module's
    plain digest. Using the wrong one here meant every valid link resolved to
    "Parent link not found", so no parent could object or withdraw at all.

    Restoring a withdrawn consent is deliberately not available here. This
    token is a link in an email that may be months old and forwarded; giving
    a child's access back is not a thing to do on the strength of that. It
    lives on the parent's signed-in account instead.
    """
    if payload.request_type is ParentRightType.RESTORE_CONSENT:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "code": "restore_requires_parent_account",
                "message": (
                    "To give this permission back, sign in to your parent "
                    "account. A link from an email is not enough for this."
                ),
            },
        )
    outcome = await service.exercise_parent_right(
        token=token,
        request_type=payload.request_type,
        reason=payload.reason,
    )
    if outcome is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="This consent link is invalid, expired, or already used",
        )
    return ParentRightResponse(
        request_id=outcome.request_id,
        request_type=outcome.request_type,
        status=outcome.status,
        reason_recorded=outcome.reason_recorded,
    )
