import hashlib
import logging
import re
import statistics
from datetime import UTC, date, datetime, timedelta
from io import BytesIO
from typing import Annotated, Any, Literal, cast
from uuid import UUID, uuid4
from xml.sax.saxutils import unescape
from zipfile import ZipFile

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator
from sqlalchemy import and_, false, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from nevo.access import accessible_lessons_page, accessible_lessons_query
from nevo.ai_gateway.errors import AiGatewayError
from nevo.ai_gateway.safety import POLICY_VERSION
from nevo.api.ai_gateway import AiGatewayDependency, public_ai_error
from nevo.api.auth import AuthServiceDependency, PrincipalDependency
from nevo.api.casing import CAMEL_CONFIG
from nevo.api.consent import StudentLearningConsent
from nevo.api.content import (
    ParseAcceptedResponse,
    get_content_parsing_service,
    get_lesson_media_service,
)
from nevo.api.dependencies import DatabaseSession
from nevo.api.learning_support import require_learning_support
from nevo.api.lesson_contracts import (
    ComprehensionCheckpoint,
    calculation_for_delivery,
    checkpoint_payloads,
    depth_payloads,
    online_student_lesson,
    safety_reviewed_visual,
    student_activity,
    student_checkpoint_payloads,
    student_modalities,
)
from nevo.api.pagination import (
    DEFAULT_LIMIT,
    LimitQuery,
    OffsetQuery,
    has_more,
    paginate,
    set_narrowed_header,
    set_page_headers,
)
from nevo.api.permissions import (
    PermissionServiceDependency,
    RequireScope,
    public_permission_error,
)
from nevo.api.privacy import validate_signal_privacy
from nevo.api.product_admin import ClassRosterServiceDependency, PersonalSettingsServiceDependency
from nevo.api.product_common import (
    actor_user,
    can_access_student,
    can_be_class_teacher,
    require_approved_lessons,
    require_class_access,
    require_school_actor,
    require_student_access,
    require_teacher_console_class,
    require_teaching_access,
)
from nevo.api.response_models import (
    ActivityAvailability,
    AttentionFlagResponse,
    InterventionResponse,
    LessonDetailResponse,
    LessonSegmentResponse,
    LessonSummaryResponse,
    LibraryTotalsResponse,
    OutcomesResponse,
    ProfileAliasResponse,
    SchoolHealthResponse,
    SegmentApprovalResponse,
    StudentConsentSummaryResponse,
)
from nevo.api.response_models import (
    LessonModuleResponse as SharedLessonModuleResponse,
)
from nevo.assignments.service import AssignmentService
from nevo.attention_flags.service import AttentionFlagDetectionService
from nevo.consent.summary import empty_consent_summary, student_consent_summaries
from nevo.content_parsing.activity import activity_for_delivery
from nevo.content_parsing.chunks import reading_chunks, reading_groups
from nevo.content_parsing.service import ContentParsingService
from nevo.content_parsing.upload_reuse import find_reusable_upload, record_reused_media
from nevo.db.models.account import Class, School, StudentClassEnrollment, User
from nevo.db.models.attention_flag import (
    AttentionFlag,
    AttentionFlagRead,
    Escalation,
)
from nevo.db.models.consent import ParentLink
from nevo.db.models.content import ContentParseRun, Lesson, LessonKeyPoint, LessonSegment
from nevo.db.models.frontend_support import (
    Concept,
    LessonAssignment,
    Message,
    MessageThread,
    MessageThreadRead,
    Notification,
)
from nevo.db.models.learner_profile import LearnerProfile
from nevo.db.models.probe import ProbeItem
from nevo.db.models.product import LessonModule, NotificationPreference
from nevo.db.models.signal_event import LessonSession, SignalEvent
from nevo.db.models.subject import ClassSubject, SchoolSubject
from nevo.db.models.teacher_assignment import TeacherClassAssignment
from nevo.domain.accounts.age_bands import AgeBand
from nevo.domain.accounts.vocabulary import (
    MessageRecipientType,
    NotificationCategory,
    NotificationType,
    UserRole,
    UserStatus,
    notification_category,
)
from nevo.domain.content_parsing.entities import ContentParseRequest, SourcePage
from nevo.domain.intelligence.vocabulary import (
    LessonScope,
    LessonSourceType,
)
from nevo.domain.permissions.entities import PermissionSnapshot
from nevo.domain.permissions.vocabulary import PermissionScope
from nevo.domain.signal_events.vocabulary import (
    LearnerObservationPattern,
    LessonCompletionStatus,
    SignalEventType,
)
from nevo.intelligence.baseline import build_baseline_profile, reduce_trials
from nevo.learner_profile_summary.service import LearnerProfileSummaryService
from nevo.learning_support.grants import fallback_school_admin, holds_learning_support
from nevo.learning_support.grants import holders as _holders
from nevo.notifications.branding import render_email
from nevo.notifications.email import EmailDeliveryUnavailableError, ResendEmailDelivery
from nevo.notifications.links import password_reset_url
from nevo.permissions.errors import PermissionError as NevoPermissionError
from nevo.personal_settings.errors import LearningStyleNotStoredError
from nevo.school_analytics.service import SchoolAnalyticsService
from nevo.storage.media import LessonMediaService
from nevo.student_support_requests.errors import (
    DeactivatedStudentNotFoundError,
    NoAdminAvailableError,
)
from nevo.student_support_requests.service import StudentSupportRequestService

logger = logging.getLogger(__name__)

router = APIRouter()
TeacherScope = Annotated[PermissionSnapshot, Depends(RequireScope(PermissionScope.TEACHER))]
OversightScope = Annotated[PermissionSnapshot, Depends(RequireScope(PermissionScope.OVERSIGHT))]
ContentParsingDependency = Annotated[
    ContentParsingService,
    Depends(get_content_parsing_service),
]


def get_school_analytics_service(request: Request) -> SchoolAnalyticsService:
    service = getattr(request.app.state, "school_analytics_service", None)
    if not isinstance(service, SchoolAnalyticsService):
        raise HTTPException(status_code=503, detail="Analytics are temporarily unavailable")
    return service


SchoolAnalyticsServiceDependency = Annotated[
    SchoolAnalyticsService, Depends(get_school_analytics_service)
]


def get_student_support_request_service(request: Request) -> StudentSupportRequestService:
    service = getattr(request.app.state, "student_support_request_service", None)
    if not isinstance(service, StudentSupportRequestService):
        raise HTTPException(status_code=503, detail="Support requests are temporarily unavailable")
    return service


StudentSupportRequestServiceDependency = Annotated[
    StudentSupportRequestService, Depends(get_student_support_request_service)
]


def get_attention_flag_detection_service(request: Request) -> AttentionFlagDetectionService:
    service = getattr(request.app.state, "attention_flag_detection_service", None)
    if not isinstance(service, AttentionFlagDetectionService):
        raise HTTPException(
            status_code=503, detail="Intelligence alerts are temporarily unavailable"
        )
    return service


AttentionFlagDetectionServiceDependency = Annotated[
    AttentionFlagDetectionService, Depends(get_attention_flag_detection_service)
]


def get_learner_profile_summary_service(request: Request) -> LearnerProfileSummaryService:
    service = getattr(request.app.state, "learner_profile_summary_service", None)
    if not isinstance(service, LearnerProfileSummaryService):
        raise HTTPException(status_code=503, detail="Learner profiles are temporarily unavailable")
    return service


LearnerProfileSummaryServiceDependency = Annotated[
    LearnerProfileSummaryService, Depends(get_learner_profile_summary_service)
]


def get_assignment_service(request: Request) -> AssignmentService:
    service = getattr(request.app.state, "assignment_service", None)
    if not isinstance(service, AssignmentService):
        raise HTTPException(
            status_code=503,
            detail={
                "code": "service_unavailable",
                "message": "Assignments are temporarily unavailable.",
            },
        )
    return service


AssignmentServiceDependency = Annotated[AssignmentService, Depends(get_assignment_service)]
UploadedLessonFile = Annotated[UploadFile, File()]
#: The one size limit for a lesson document, shared by every route that takes
#: one. /api/content/upload had none at all and read whatever arrived straight
#: into memory, while the staged route capped the same kind of file at 50 MB -
#: two doors to the same pipeline disagreeing about what fits through.
MAX_LESSON_UPLOAD_BYTES = 50 * 1024 * 1024
SchoolIdQuery = Annotated[UUID | None, Query(alias="schoolId")]
StudentIdQuery = Annotated[UUID | None, Query(alias="studentId")]
ClassIdQuery = Annotated[UUID | None, Query(alias="classId")]
ArchivedFilter = Annotated[bool, Query(alias="archived")]
NotificationSearch = Annotated[str | None, Query(alias="q", max_length=100)]


class SchoolSummary(BaseModel):
    id: UUID
    name: str
    slug: str | None
    code: str | None


class CurrentUserResponse(BaseModel):
    model_config = CAMEL_CONFIG

    user_id: UUID
    role: UserRole
    first_name: str | None
    last_name: str | None
    #: What to call this person on screen. The chosen name where they set one,
    #: otherwise their roster name. Still read-only - set preferredName.
    display_name: str
    #: What the child asked to be called, exactly as they typed it, so a
    #: client can show the field's current value rather than reverse it out of
    #: displayName. Null where they have never been asked. Ask B35.
    preferred_name: str | None = Field(default=None, alias="preferredName")
    email: str | None
    school: SchoolSummary | None
    subjects: list[str] = Field(default_factory=list)
    profile_image_url: str | None = Field(default=None, alias="profileImageUrl")
    avatar_tone: str | None = Field(default=None, alias="avatarTone")
    #: What this person calls their job, as they wrote it ("Head of Maths").
    #: Null until they set one. S32.
    role_title: str | None = Field(default=None, alias="roleTitle")
    #: When they last saved their own profile (PATCH /users/me). Null if they
    #: never have. S32.
    profile_saved_at: datetime | None = Field(default=None, alias="profileSavedAt")


def _camel(value: str) -> str:
    head, *tail = value.split("_")
    return head + "".join(part.title() for part in tail)


class LearnerObservationResponse(BaseModel):
    """One roster observation, as a code the client renders.

    Previously an untyped string the backend had already phrased. A client
    could not tell from the contract that the contents were closed rather than
    free text, which is a fair reason to refuse to render it. The wording is
    now the client's and the guarantee is in the schema.
    """

    model_config = ConfigDict(populate_by_name=True)

    pattern: LearnerObservationPattern
    #: Only set where the pattern counts something, e.g. lessons completed.
    count: int | None = None


#: The roster's observations read this far back. Declared on each row (S22)
#: so the screen can say "in the last 30 days" from the server's number.
OBSERVATION_WINDOW_DAYS = 30


class ClassStudentResponse(BaseModel):
    model_config = ConfigDict(alias_generator=lambda value: _camel(value), populate_by_name=True)

    student_id: UUID
    first_name: str | None
    last_name: str | None
    display_name: str
    login_identifier: str | None
    admission_number: str | None = Field(default=None, alias="admissionNumber")
    pin_reset_requested: bool = Field(default=False, alias="pinResetRequested")
    pin_cleared: bool = Field(default=False, alias="pinCleared")
    pin_cleared_at: datetime | None = Field(default=None, alias="pinClearedAt")
    status: UserStatus
    profile_status: str = Field(alias="profileStatus")
    latest_session_at: datetime | None = Field(alias="latestSessionAt")
    observations: list["LearnerObservationResponse"] = Field(default_factory=list)
    #: How far back observations and seatContext look, in days (S22). On
    #: every row because the route answers a list.
    observation_window_days: int = Field(
        default=OBSERVATION_WINDOW_DAYS, alias="observationWindowDays"
    )
    seat_context: str = Field(alias="seatContext")
    consent: StudentConsentSummaryResponse
    admin_support_request_open: bool = False
    admin_support_requested_at: datetime | None = None
    #: What the teacher's screen draws instead of initials. Initials collide,
    #: and in a class of forty they will collide more than once, so a name is
    #: not enough to pick a child out of a list. SCRUM-314 moved the shape
    #: and colourway onto the child, so they can be shown here.
    avatar_tone: str | None = Field(default=None, alias="avatarTone")
    avatar_shape: str | None = Field(default=None, alias="avatarShape")
    avatar_colourway: str | None = Field(default=None, alias="avatarColourway")
    profile_image_url: str | None = Field(default=None, alias="profileImageUrl")


class UnfinishedClassCheckResponse(BaseModel):
    model_config = CAMEL_CONFIG

    student_id: UUID
    student_name: str
    lesson_id: UUID
    lesson_title: str
    check_position: int
    resumable_until: datetime


class ConceptResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: UUID
    name: str
    subject: str | None = None
    lesson_id: UUID | None = Field(default=None, alias="lessonId")


# LessonSegmentResponse, LessonSummaryResponse and LessonDetailResponse used
# to be declared again here, field for field. Two identical models with one
# name gave the schema nevo__api__frontend_unblockers__LessonDetailResponse
# and nevo__api__response_models__LessonDetailResponse, which is what a
# generated client had to call them. The shared ones are imported instead.


class LessonAssignmentRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    lesson_id: UUID = Field(alias="lessonId")
    class_id: UUID | None = Field(default=None, alias="classId")
    # Bounded to match POST /api/v1/assignments. Unbounded, one request could
    # ask for an arbitrarily large bulk insert.
    student_ids: list[UUID] = Field(default_factory=list, alias="studentIds", max_length=500)
    due_at: datetime | None = Field(default=None, alias="dueAt")
    available_from: datetime | None = Field(default=None, alias="availableFrom")
    note: str | None = Field(default=None, max_length=2_000)


class LessonAssignmentResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    assignment_ids: list[UUID] = Field(alias="assignmentIds")
    created_count: int = Field(alias="createdCount")


class ProfilePatch(BaseModel):
    """Editable fields on the caller's own profile.

    Every field is optional and only applied when present, so a client can send
    just the field the user touched without clearing the others.
    """

    model_config = ConfigDict(populate_by_name=True)

    first_name: str | None = Field(default=None, alias="firstName", max_length=100)
    last_name: str | None = Field(default=None, alias="lastName", max_length=100)
    subjects: list[str] | None = Field(default=None, max_length=50)
    profile_image_url: str | None = Field(default=None, alias="profileImageUrl", max_length=2_048)
    avatar_tone: str | None = Field(default=None, alias="avatarTone", max_length=40)
    #: The name a child chooses for themselves. Send "" to clear it and fall
    #: back to the roster name. Ask B35.
    preferred_name: str | None = Field(default=None, alias="preferredName", max_length=60)
    #: Their job as they describe it. Send "" to clear. S32.
    role_title: str | None = Field(default=None, alias="roleTitle", max_length=100)


class ProfilePhotoResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    profile_image_url: str = Field(alias="profileImageUrl")


class EscalationCreateRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    student_id: UUID = Field(alias="studentId")
    note: str = Field(min_length=1, max_length=5_000)
    attention_flag_id: UUID | None = Field(default=None, alias="attentionFlagId")


class EscalationResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: UUID
    student_id: UUID = Field(alias="studentId")
    student_first_name: str | None = Field(alias="studentFirstName")
    student_name: str | None = Field(default=None, alias="studentName")
    class_id: UUID | None = Field(default=None, alias="classId")
    class_name: str | None = Field(default=None, alias="className")
    teacher_id: UUID = Field(alias="teacherId")
    teacher_name: str | None = Field(default=None, alias="teacherName")
    note: str
    recent_picture: str = Field(alias="recentPicture")
    generated_at: datetime = Field(alias="generatedAt")
    acknowledged: bool
    #: When somebody marked it seen, and who. A teacher asking "has anyone
    #: looked at this" is better answered by a name and a time than by a
    #: boolean that cannot say either.
    acknowledged_at: datetime | None = Field(default=None, alias="acknowledgedAt")
    acknowledged_by: UUID | None = Field(default=None, alias="acknowledgedBy")
    acknowledged_by_name: str | None = Field(default=None, alias="acknowledgedByName")
    routed_to: Literal["learning_support", "school_admin"] = Field(alias="routedTo")
    recipient_id: UUID | None = Field(default=None, alias="recipientId")
    recipient_name: str | None = Field(default=None, alias="recipientName")
    received_at: datetime | None = Field(default=None, alias="receivedAt")
    receipt_line: str | None = Field(default=None, alias="receiptLine")
    notified_count: int | None = Field(default=None, alias="notifiedCount")


class NotificationResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    notification_id: UUID = Field(alias="notificationId")
    recipient_id: UUID = Field(alias="recipientId")
    recipient_role: UserRole = Field(alias="recipientRole")
    type: NotificationType
    #: Which switch on the notification-preferences screen governs this one.
    #: Derived from the type rather than stored beside it, so the two cannot
    #: disagree. Null means no switch governs it, which is a real answer: a
    #: client should not offer to mute something no preference can silence.
    category: NotificationCategory | None = None
    title: str
    description: str
    read: bool
    created_at: datetime = Field(alias="createdAt")
    navigates_to: str | None = Field(alias="navigatesTo")
    archived: bool = False
    archived_at: datetime | None = Field(default=None, alias="archivedAt")


class NotificationListResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    notifications: list[NotificationResponse]
    unread_count: int = Field(alias="unreadCount")
    #: Matching notifications regardless of the page size, so a client can see
    #: that it is looking at a truncated list rather than the whole inbox.
    total: int = 0
    has_more: bool = Field(default=False, alias="hasMore")


class UnreadCountResponse(BaseModel):
    count: int


class MessageThreadResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    thread_id: UUID = Field(alias="threadId")
    recipient_type: MessageRecipientType = Field(alias="recipientType")
    recipient_id: UUID | None = Field(alias="recipientId")
    teacher_id: UUID | None = Field(
        default=None,
        alias="teacherId",
        description=(
            "The active teacher this student conversation routes to. Null only when "
            "the school has not assigned a teacher to the student's class."
        ),
    )
    title: str
    latest_preview: str | None = Field(alias="latestPreview")
    last_message_at: datetime = Field(alias="lastMessageAt")
    class_name: str | None = Field(default=None, alias="className")
    unread: bool
    unread_count: int = Field(alias="unreadCount")


class MessageResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    message_id: UUID = Field(alias="messageId")
    thread_id: UUID = Field(alias="threadId")
    sender_id: UUID | None = Field(alias="senderId")
    sender_name: str | None = Field(alias="senderName")
    content: str
    created_at: datetime = Field(alias="createdAt")


class MessageThreadListResponse(BaseModel):
    threads: list[MessageThreadResponse]
    total: int


class MessageListResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    thread_id: UUID = Field(alias="threadId")
    messages: list[MessageResponse]


class SendMessageRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    recipient_id: UUID = Field(alias="recipientId")
    recipient_type: MessageRecipientType = Field(alias="recipientType")
    content: str = Field(min_length=1, max_length=5_000)


class ReplyMessageRequest(BaseModel):
    content: str = Field(min_length=1, max_length=5_000)


class BaselineSubmitRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    session_id: str = Field(alias="sessionId", min_length=1, max_length=120)
    features: list[dict[str, object]] = Field(default_factory=list, max_length=500)


BaselineDimension = Literal[
    "wmc",
    "ps",
    "reading",
    "ans",
    "attention",
    "domain",
    "motor_speed",
    "interference_control",
    "inhibition",
]
BaselineFormFactor = Literal["tablet_touch", "desktop_cursor", "phone_touch", "mobile_touch"]


class BaselineTrial(BaseModel):
    """One trial, as it happened. Not marked, not averaged. Ask B9."""

    model_config = ConfigDict(populate_by_name=True)

    dimension: BaselineDimension

    @model_validator(mode="after")
    def interference_conditions(self):
        if self.dimension in {"inhibition", "interference_control"} and self.condition not in {
            "congruent",
            "incongruent",
        }:
            raise ValueError("inhibition requires congruent or incongruent")
        return self

    #: congruent, incongruent, a dot ratio, a reading mode - whatever this
    #: trial varied. The breakdown by condition is derived from these rather
    #: than computed on the device.
    condition: str | None = Field(
        default=None,
        max_length=60,
        description=(
            "What this trial varied. A reading trial the child heard is `audio` "
            "(Primary 1 to 3's picture task), `sentence_heard`, or `passage_heard` "
            "(the passage, its question, or both). Those three are scored as "
            "listening, never as reading."
        ),
    )
    #: What the child picked. Marked on this side.
    response: str | None = Field(default=None, max_length=200)
    target: Literal["LEFT", "RIGHT"] | None = None
    #: Whether it was right, as the device saw it. Read only for a trial that
    #: carries nothing the server can mark from (no target, counts, sequences
    #: or probe item). Send the stimulus instead (S83).
    correct: bool | None = None
    sequence_length: int | None = Field(default=None, alias="sequenceLength", ge=1, le=30)
    dot_ratio: float | None = Field(default=None, alias="dotRatio", gt=1, le=100)
    response_time_ms: int | None = Field(default=None, alias="responseTimeMs", ge=0, le=600_000)
    probe_item_id: UUID | None = Field(default=None, alias="probeItemId")
    #: S83: what was shown, so the server marks the trial itself. Dot
    #: comparison sends both counts (the response is LEFT or RIGHT); sequence
    #: recall sends what was shown and what the child gave back, in order.
    #: When a trial carries these (or a target, or a probe item), `correct`
    #: is not read.
    left_count: int | None = Field(default=None, alias="leftCount", ge=0, le=500)
    right_count: int | None = Field(default=None, alias="rightCount", ge=0, le=500)
    presented_sequence: list[str] | None = Field(
        default=None, alias="presentedSequence", max_length=30
    )
    recalled_sequence: list[str] | None = Field(
        default=None, alias="recalledSequence", max_length=30
    )
    #: S140: which way the recall runs. A backward task (Grid Span, the
    #: warm-up's tiles) is marked against the presented sequence reversed.
    recall_direction: Literal["forward", "backward"] = Field(
        default="forward", alias="recallDirection"
    )
    #: S141: the right response for a keyed task that carries no target,
    #: counts, sequence or bank item (pattern same/different, sentence
    #: true/false, the passage choice, the dual-task check, the warm-up's
    #: keyed tasks). Compared on the server as target is; case ignored.
    expected_response: str | None = Field(default=None, alias="expectedResponse", max_length=200)
    #: One tile-memory trial is one completed recall, not one tap. ``skipped``
    #: means the activity could not be presented or a motor target was left
    #: untapped. Choosing "not sure" is a response, not a skip.
    skipped: bool = False
    practice: bool = Field(
        default=False, description="Practice feedback only; excluded from baseline scoring."
    )
    reading_word_count: int | None = Field(
        default=None,
        alias="readingWordCount",
        ge=1,
        le=10000,
        description=(
            "Words in the displayed reading passage; paired with observed responseTimeMs "
            "to derive WPM server-side. Omit when the activity is not timed reading, "
            "including any trial the child heard; it is ignored there."
        ),
    )


def _trial_correct(trial: BaselineTrial) -> bool | None:
    """The server's mark from the stimulus (S83), else the device's verdict
    for a trial that carries nothing to mark from."""

    from nevo.intelligence.baseline import mark_from_stimulus

    mark = mark_from_stimulus(
        response=trial.response,
        target=trial.target,
        left_count=trial.left_count,
        right_count=trial.right_count,
        presented_sequence=trial.presented_sequence,
        recalled_sequence=trial.recalled_sequence,
        recall_direction=trial.recall_direction,
        expected_response=trial.expected_response,
    )
    return mark if mark is not None else trial.correct


class BaselineTrialsRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    session_id: str = Field(alias="sessionId", min_length=1, max_length=120)
    age_band: AgeBand | None = Field(
        default=None,
        alias="ageBand",
        description=(
            "The band the task was actually sized for. Omit it when the roster band "
            "was unavailable; a client fallback must not be recorded as the child's band."
        ),
    )
    form_factor: BaselineFormFactor | None = Field(default=None, alias="formFactor")
    motor_step_skipped: bool = Field(
        default=False,
        alias="motorStepSkipped",
        description=(
            "True only when a presented motor step was skipped. False does not prove "
            "that the step ran; motorSamplesMs is the evidence that it ran."
        ),
    )
    #: Eight reach-and-tap timings in order. The first two are practice; the
    #: median of the remaining scored samples is stored server-side.
    motor_samples_ms: list[Annotated[int, Field(ge=0, strict=True)]] = Field(
        default_factory=list,
        alias="motorSamplesMs",
        max_length=8,
    )
    motor_miss_count: int = Field(default=0, alias="motorMissCount", ge=0, le=8)
    read_aloud: Literal["used", "shown", "not_shown"] | None = Field(
        default=None,
        alias="readAloud",
        description=(
            "The read-aloud control on the onboarding sentence or passage. `used`: the "
            "learner played it. `shown`: it was on screen and they did not. `not_shown`: "
            "it was never on screen, which is not a sign they do not want audio. Required "
            "with any scored reading trial the child did not hear; a run without it is "
            "refused with 422. Omit it for Primary 1 to 3, whose `audio` trials say it, "
            "and for a run without the reading activity. A trial with condition "
            "`sentence_heard` or `passage_heard` counts as `used` whatever is sent here."
        ),
    )
    trials: list[BaselineTrial] = Field(min_length=1, max_length=600)

    @model_validator(mode="after")
    def read_aloud_is_said(self) -> "BaselineTrialsRequest":
        """Lydia, 21 Dec: every reading band must say whether the read-aloud was used.

        A run that leaves it out would quietly open every first lesson on
        reading, with nothing reporting it, so it is refused instead. A trial the
        child heard already says it (Primary 1 to 3's picture task always is).
        """
        from nevo.intelligence.baseline import HEARD_CONDITIONS

        reading = [row for row in self.trials if row.dimension == "reading" and not row.practice]
        heard = any(str(row.condition or "").casefold() in HEARD_CONDITIONS for row in reading)
        if reading and not heard and self.read_aloud is None:
            raise ValueError(
                "read_aloud_required: a reading run must send readAloud (used, shown or not_shown)"
            )
        return self

    @model_validator(mode="after")
    def word_conflict_sequence(self):
        rows = [
            row for row in self.trials if row.dimension in {"inhibition", "interference_control"}
        ]
        if not rows:
            return self
        practice = [row for row in rows if row.practice]
        scored = [row for row in rows if not row.practice]
        if not practice and len(scored) == 32 and all(row.target is None for row in scored):
            # Compatibility with the deployed SS player until its 40-trial
            # payload ships. Do not silently accept a partially upgraded run.
            return self
        if len(practice) != 8 or len(scored) != 32:
            raise ValueError("Word Conflict requires eight practice and 32 scored trials")
        if any(row.target is None for row in rows):
            raise ValueError("The 40-trial Word Conflict run requires LEFT or RIGHT targets")
        for condition in ("congruent", "incongruent"):
            for target in ("LEFT", "RIGHT"):
                if sum(row.condition == condition and row.target == target for row in scored) != 8:
                    raise ValueError(
                        "Word Conflict requires eight scored trials per condition and target"
                    )
        run = 0
        previous = None
        for row in scored:
            run = run + 1 if row.target == previous else 1
            if run > 3:
                raise ValueError("Word Conflict cannot repeat a target more than three times")
            previous = row.target
        return self

    @field_validator("form_factor")
    @classmethod
    def canonical_form_factor(cls, value):
        return "phone_touch" if value == "mobile_touch" else value


class BaselineSubmitResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    status: str
    feature_count: int = Field(alias="featureCount")
    baseline_profile: dict[str, object] = Field(alias="baselineProfile")
    engine_config: dict[str, object] = Field(alias="engineConfig")

    @field_validator("baseline_profile", mode="before")
    @classmethod
    def withhold_measurements(cls, value):
        """Compatibility field, not a way to send an estimate to a learner."""
        return {}


class BaselinePromptResponse(BaseModel):
    duration_seconds: Literal[45] = Field(default=45, alias="durationSeconds")
    model_config = ConfigDict(populate_by_name=True)

    dimension: BaselineDimension
    item_id: str = Field(alias="itemId")
    subject_id: UUID | None = Field(
        default=None,
        alias="subjectId",
        description="School subject for a served domain probe; null for device tasks.",
    )
    #: Empty on the five days the warm-up runs a task on the device rather
    #: than asking anything. Only the domain task has a question, and
    #: requiring these of every dimension made the other five look like
    #: served questions with nothing in them. Ask B65.
    question: str = ""
    options: list["BaselinePromptOption"] = Field(default_factory=list)
    #: Whether this day's warm-up is answered here or run on the device. The
    #: client no longer has to infer it from an empty question.
    served: bool = True
    #: Whether this child has already answered today's warm-up, on any device.
    #:
    #: It was remembered on one tablet only, so a child who started on one and
    #: finished on another was offered the warm-up twice and submitted twice.
    #: Held against the account instead. Ask B10.
    done_today: bool = Field(default=False, alias="doneToday")
    answered_at: datetime | None = Field(default=None, alias="answeredAt")
    motor_task: dict[str, int] | None = Field(
        default=None,
        alias="motorTask",
        description="Present only on motor-speed days: sampleCount 8, practiceCount 2.",
    )


class BaselinePromptAnswer(BaseModel):
    """The child's pick, or word that a device task finished.

    On five days of six the warm-up runs a task on the device and answers no
    served question, so there was nothing to send and ``doneToday`` stayed
    false on those days - which meant a second tablet offered the child a
    second run and took a second measurement. A completion with no item is
    accepted for exactly that reason. Ask B54.
    """

    model_config = ConfigDict(populate_by_name=True)

    #: Omitted on a device-task day. Sent with ``value`` when the child
    #: answered the served question.
    item_id: str | None = Field(default=None, alias="itemId", max_length=80)
    value: str | None = Field(default=None, max_length=200)
    trials: list[BaselineTrial] = Field(default_factory=list, max_length=100)
    form_factor: BaselineFormFactor | None = Field(default=None, alias="formFactor")
    motor_samples_ms: list[Annotated[int, Field(ge=0, strict=True)]] | None = Field(
        default=None,
        alias="motorSamplesMs",
        min_length=8,
        max_length=8,
        description="Eight reach-and-tap timings; first two are practice, six are scored.",
    )
    motor_miss_count: int = Field(default=0, alias="motorMissCount", ge=0, le=8)
    motor_step_skipped: bool = Field(default=False, alias="motorStepSkipped")

    @model_validator(mode="after")
    def _an_answer_or_a_completion(self) -> "BaselinePromptAnswer":
        if self.item_id is not None and self.value is None:
            raise ValueError("Send value with itemId.")
        return self


class BaselinePromptResult(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    #: Deliberately not here. It is scored on this side, against the key this
    #: file holds, and the client has no use for the verdict - it is a
    #: judgement about a child that the device has no reason to hold, and the
    #: warm-up shows the same encouragement either way. Asks B8 and B55.
    dimension: BaselineDimension
    done_today: bool = Field(default=True, alias="doneToday")
    answered_at: datetime = Field(alias="answeredAt")
    measurement_status: Literal["recalibrated", "unavailable", "receipt_only"] = Field(
        default="receipt_only", alias="measurementStatus"
    )


class BaselinePromptOption(BaseModel):
    value: str
    label: str


BASELINE_DIMENSIONS: tuple[BaselineDimension, ...] = (
    "wmc",
    "ps",
    "reading",
    "ans",
    "attention",
    "domain",
    "motor_speed",
)


class ForgotPasswordRequest(BaseModel):
    email: EmailStr


class ResetReceipt(BaseModel):
    status: str
    message: str
    expires_in_minutes: Literal[60] = Field(default=60, alias="expiresInMinutes")


class AdminSupportRequestBody(BaseModel):
    note: str | None = Field(default=None, max_length=2000)


class AdminSupportRequestResponse(BaseModel):
    model_config = CAMEL_CONFIG

    student_id: UUID
    status: Literal["notified", "already_notified"]
    notified_admin_count: int


class UpdateSettingsRequest(BaseModel):
    model_config = ConfigDict(extra="allow")


class SettingsResponse(BaseModel):
    settings: dict[str, object]


@router.get(
    "/api/v1/users/me",
    response_model=CurrentUserResponse,
    tags=["authentication"],
)
async def current_user_profile(
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> CurrentUserResponse:
    user = await session.get(User, principal.user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    return await _current_user(session, user)


def _text_or_none(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


async def _current_user(session: AsyncSession, user: User) -> CurrentUserResponse:
    school = await session.get(School, user.school_id) if user.school_id else None
    saved = (user.preferences or {}).get("profileSavedAt")
    return CurrentUserResponse(
        user_id=user.id,
        role=user.role.value,
        first_name=user.first_name,
        last_name=user.last_name,
        display_name=_display_name(user),
        email=user.email,
        school=(
            SchoolSummary(
                id=school.id,
                name=school.name,
                slug=school.school_url_slug,
                code=school.school_code,
            )
            if school
            else None
        ),
        subjects=await _subjects_for_user(session, user),
        profileImageUrl=user.preferences.get("profileImageUrl"),
        avatarTone=user.avatar_tone,
        preferredName=user.preferred_name,
        roleTitle=_text_or_none(user.preferences.get("roleTitle")),
        profileSavedAt=datetime.fromisoformat(saved) if isinstance(saved, str) else None,
    )


@router.patch(
    "/api/v1/users/me",
    response_model=CurrentUserResponse,
    tags=["authentication"],
)
async def update_current_user_profile(
    payload: ProfilePatch,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> CurrentUserResponse:
    """Update the caller's own editable profile fields.

    Names, the name they choose to be called, subjects, a profile picture and
    an avatar tone. Email is an authentication identifier, so changing it needs
    a verification flow rather than a silent write, and role and school are set
    by an administrator rather than by the account holder.

    ``subjects`` replaces the user's explicitly chosen list. Subjects inferred
    from their lessons are still merged into the response, so the value read
    back can legitimately be a superset of what was written.
    """
    user = await session.get(User, principal.user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    changes = payload.model_dump(exclude_unset=True)
    if "first_name" in changes:
        user.first_name = payload.first_name
    if "last_name" in changes:
        user.last_name = payload.last_name
    if "subjects" in changes:
        deduped = list(
            dict.fromkeys(
                subject.strip() for subject in (payload.subjects or []) if subject.strip()
            )
        )
        user.preferences = {**user.preferences, "subjects": deduped}
    if "profile_image_url" in changes:
        value = (payload.profile_image_url or "").strip()
        if value and not value.startswith("https://"):
            raise HTTPException(status_code=422, detail="profileImageUrl must use HTTPS")
        user.preferences = {**user.preferences, "profileImageUrl": value or None}
    if "avatar_tone" in changes:
        user.avatar_tone = (payload.avatar_tone or "").strip() or None
    if "preferred_name" in changes:
        user.preferred_name = (payload.preferred_name or "").strip() or None
    if "role_title" in changes:
        user.preferences = {
            **user.preferences,
            "roleTitle": " ".join((payload.role_title or "").split()) or None,
        }
    # Every save, whatever it touched: "last saved" is about the save. S32.
    user.preferences = {**user.preferences, "profileSavedAt": datetime.now(UTC).isoformat()}
    await session.commit()
    return await _current_user(session, user)


@router.post(
    "/api/v1/users/me/profile-photo",
    response_model=ProfilePhotoResponse,
    status_code=status.HTTP_201_CREATED,
    tags=["authentication"],
)
async def upload_profile_photo(
    file: UploadedLessonFile,
    principal: PrincipalDependency,
    session: DatabaseSession,
    media: Annotated[LessonMediaService, Depends(get_lesson_media_service)],
) -> ProfilePhotoResponse:
    content_type = (file.content_type or "").casefold()
    extensions = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}
    if content_type not in extensions:
        raise HTTPException(status_code=422, detail="Upload a JPEG, PNG, or WebP image")
    content = await file.read()
    if not content:
        raise HTTPException(status_code=422, detail="Profile photo is empty")
    if len(content) > 5 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Profile photo must not exceed 5 MB")
    user = await session.get(User, principal.user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    path = f"images/profiles/{user.id}/{uuid4()}.{extensions[content_type]}"
    image_url = await media.upload(path, content, content_type)
    user.preferences = {
        **user.preferences,
        "profileImagePath": path,
        "profileImageUrl": image_url,
    }
    await session.commit()
    return ProfilePhotoResponse(profileImageUrl=image_url)


@router.get(
    "/api/v1/classes/{class_id}/unfinished-checks",
    response_model=list[UnfinishedClassCheckResponse],
    tags=["learning product"],
)
async def class_unfinished_checks(
    class_id: UUID,
    actor: TeacherScope,
    session: DatabaseSession,
    class_roster: ClassRosterServiceDependency,
) -> list[UnfinishedClassCheckResponse]:
    school_class = await session.get(Class, class_id)
    if school_class is None or school_class.school_id != actor.school_id:
        raise HTTPException(404, detail={"code": "class_not_found"})
    teacher = await session.get(User, actor.user_id)
    if teacher is None:
        raise HTTPException(404, detail={"code": "class_not_found"})
    await require_teacher_console_class(session, teacher, class_id)
    checks = await class_roster.unfinished_checks(class_id)
    return [
        UnfinishedClassCheckResponse(
            student_id=item.student_id,
            student_name=item.student_name,
            lesson_id=item.lesson_id,
            lesson_title=item.lesson_title,
            check_position=item.check_position,
            resumable_until=item.resumable_until,
        )
        for item in checks
    ]


async def _require_class_students_access(
    session: DatabaseSession, snapshot, actor: User, class_id: UUID
) -> None:
    """Who may read a class's students and what Nevo has noticed about them.

    A teacher: their own class, as before (since 6b5d4968), or any class if
    they hold Learning Support. An administrator: with roster or SENCO access,
    or a Learning Support grant, without needing to teach the class. S14: this
    used to demand the teacher scope and a teaching assignment from everyone,
    so no administrator could open any class, and Learning Support pages that
    read observations from here stayed blank for them.
    """

    scopes = snapshot.assigned_scopes
    if actor.role is UserRole.TEACHER:
        if await holds_learning_support(session, actor):
            return
        await require_teacher_console_class(session, actor, class_id)
        return
    if actor.role in {UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN} and (
        PermissionScope.ROSTER in scopes
        or PermissionScope.SENCO in scopes
        or await holds_learning_support(session, actor)
    ):
        return
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail={"code": "class_students_forbidden"},
    )


@router.get(
    "/api/v1/classes/{class_id}/students",
    response_model=list[ClassStudentResponse],
    tags=["school administration"],
    responses={
        403: {
            "description": (
                "class_students_forbidden: a teacher who neither teaches the class nor "
                "holds Learning Support, or an administrator with no roster or SENCO "
                "scope and no Learning Support grant. A class in another school "
                "answers 403 with a plain detail."
            )
        },
        404: {"description": "Class not found"},
    },
)
async def class_students(
    class_id: UUID,
    principal: PrincipalDependency,
    permissions: PermissionServiceDependency,
    session: DatabaseSession,
) -> list[ClassStudentResponse]:
    try:
        actor = await permissions.permissions_for(principal)
    except NevoPermissionError as error:
        raise public_permission_error(error) from error
    school_class = await session.get(Class, class_id)
    if school_class is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Class not found")
    if actor.school_id != school_class.school_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Class is outside your school",
        )
    scoped_actor = await session.get(User, actor.user_id)
    if scoped_actor is None:
        raise HTTPException(404, detail="Class not found")
    await _require_class_students_access(session, actor, scoped_actor, class_id)
    rows = (
        await session.execute(
            select(User, LearnerProfile.id, func.max(LessonSession.started_at))
            .join(StudentClassEnrollment, StudentClassEnrollment.student_id == User.id)
            .outerjoin(LearnerProfile, LearnerProfile.learner_id == User.id)
            .outerjoin(LessonSession, LessonSession.student_id == User.id)
            .where(
                StudentClassEnrollment.class_id == class_id,
                User.role == UserRole.STUDENT,
            )
            .group_by(User.id, LearnerProfile.id)
            .order_by(User.first_name, User.last_name, User.login_identifier)
        )
    ).all()
    observations = await _student_observations(
        session,
        student_ids=[user.id for user, _, _ in rows],
        school_class=school_class,
    )
    consent = await student_consent_summaries(session, (user.id for user, _, _ in rows))
    reset_targets = {f"/admin/students/{user.id}" for user, _, _ in rows}
    teacher_reset_targets = {
        f"/teacher/students/{user.id}/clear-pin?class={class_id}" for user, _, _ in rows
    }
    requested_targets = (
        set(
            await session.scalars(
                select(Notification.navigates_to).where(
                    Notification.type == NotificationType.PIN_RESET_REQUESTED.value,
                    Notification.navigates_to.in_(reset_targets | teacher_reset_targets),
                    Notification.archived_at.is_(None),
                )
            )
        )
        if reset_targets
        else set()
    )
    support_rows = (
        (
            await session.execute(
                select(Notification.navigates_to, func.min(Notification.created_at))
                .where(
                    Notification.type
                    == NotificationType.DEACTIVATED_STUDENT_SUPPORT_REQUESTED.value,
                    Notification.navigates_to.in_(reset_targets),
                    Notification.read.is_(False),
                    Notification.archived_at.is_(None),
                )
                .group_by(Notification.navigates_to)
            )
        ).all()
        if reset_targets
        else []
    )
    support_requested = dict(support_rows)
    return [
        ClassStudentResponse(
            student_id=user.id,
            first_name=user.first_name,
            last_name=user.last_name,
            display_name=_display_name(user),
            login_identifier=user.login_identifier,
            admission_number=user.admission_number,
            pinResetRequested=(
                user.pin_cleared_at is None
                and (
                    f"/admin/students/{user.id}" in requested_targets
                    or (
                        f"/teacher/students/{user.id}/clear-pin?class={class_id}"
                        in requested_targets
                    )
                )
            ),
            pinCleared=user.pin_hash is None and user.pin_cleared_at is not None,
            pinClearedAt=user.pin_cleared_at,
            status=user.status.value,
            profileStatus="observed" if profile_id else "not_observed_yet",
            latestSessionAt=latest_session_at,
            observations=observations[user.id]["observations"],
            seatContext=observations[user.id]["seatContext"],
            consent=consent.get(user.id, empty_consent_summary()),
            admin_support_request_open=f"/admin/students/{user.id}" in support_requested,
            admin_support_requested_at=support_requested.get(f"/admin/students/{user.id}"),
            avatarTone=user.avatar_tone,
            avatarShape=user.avatar_shape,
            avatarColourway=user.avatar_colourway,
            # In preferences, not a column: the profile patch writes it
            # there, so there is no user.profile_image_url to read.
            profileImageUrl=(user.preferences or {}).get("profileImageUrl"),
        )
        for user, profile_id, latest_session_at in rows
    ]


@router.post(
    "/api/v1/students/{student_id}/admin-support-request",
    response_model=AdminSupportRequestResponse,
    tags=["school administration"],
)
async def request_admin_support_for_student(
    student_id: UUID,
    actor: TeacherScope,
    support_requests: StudentSupportRequestServiceDependency,
    payload: AdminSupportRequestBody | None = None,
) -> AdminSupportRequestResponse:
    """Notify school administrators about a deactivated learner account."""
    try:
        result = await support_requests.request_admin_support(
            student_id=student_id,
            teacher_id=actor.user_id,
            school_id=actor.school_id,
            note=payload.note if payload else None,
        )
    except DeactivatedStudentNotFoundError as exc:
        raise HTTPException(status_code=404, detail=exc.public_message) from exc
    except NoAdminAvailableError as exc:
        raise HTTPException(status_code=409, detail=exc.public_message) from exc
    return AdminSupportRequestResponse(
        student_id=student_id,
        status=result.status,
        notified_admin_count=result.notified_admin_count,
    )


async def _student_observations(
    session: AsyncSession,
    *,
    student_ids: list[UUID],
    school_class: Class,
) -> dict[UUID, dict[str, object]]:
    if not student_ids:
        return {}
    since = datetime.now(UTC) - timedelta(days=OBSERVATION_WINDOW_DAYS)
    lesson_sessions = (
        await session.scalars(
            select(LessonSession)
            .where(
                LessonSession.student_id.in_(student_ids),
                LessonSession.started_at >= since,
            )
            .order_by(LessonSession.started_at.desc())
        )
    ).all()
    events = (
        await session.scalars(
            select(SignalEvent).where(
                SignalEvent.student_id.in_(student_ids),
                SignalEvent.timestamp >= since,
                SignalEvent.event_type.in_(
                    (
                        SignalEventType.REPLAY,
                        SignalEventType.SLOWER_TRIGGER,
                        SignalEventType.SIMPLIFY_TRIGGER,
                        SignalEventType.MODALITY_SUGGESTION_ACCEPTED,
                    )
                ),
            )
        )
    ).all()
    sessions_by_student: dict[UUID, list[LessonSession]] = {item: [] for item in student_ids}
    events_by_student: dict[UUID, list[SignalEvent]] = {item: [] for item in student_ids}
    for item in lesson_sessions:
        sessions_by_student[item.student_id].append(item)
    for item in events:
        events_by_student[item.student_id].append(item)
    result: dict[UUID, dict[str, object]] = {}
    class_context = school_class.name
    if school_class.year_group:
        class_context = f"{class_context}, {school_class.year_group}"
    for student_id in student_ids:
        recent_sessions = sessions_by_student[student_id]
        recent_events = events_by_student[student_id]
        completed = sum(
            item.completion_status is LessonCompletionStatus.COMPLETED for item in recent_sessions
        )
        replay_count = sum(item.event_type is SignalEventType.REPLAY for item in recent_events)
        pace_changes = sum(
            item.event_type in {SignalEventType.SLOWER_TRIGGER, SignalEventType.SIMPLIFY_TRIGGER}
            for item in recent_events
        )
        modality_changes = sum(
            item.event_type is SignalEventType.MODALITY_SUGGESTION_ACCEPTED
            for item in recent_events
        )
        chips: list[dict[str, object]] = []
        if completed:
            chips.append(
                {
                    "pattern": LearnerObservationPattern.COMPLETED_LESSONS,
                    "count": completed,
                }
            )
        if replay_count >= 3:
            chips.append({"pattern": LearnerObservationPattern.REVISITED_CONTENT, "count": None})
        if pace_changes:
            chips.append({"pattern": LearnerObservationPattern.STEADIER_PACE, "count": None})
        if modality_changes:
            chips.append({"pattern": LearnerObservationPattern.TRIED_ANOTHER_FORMAT, "count": None})
        if not chips:
            chips.append({"pattern": LearnerObservationPattern.NO_RECENT_PATTERN, "count": None})
        latest_position = next(
            (item.exit_position for item in recent_sessions if item.exit_position),
            None,
        )
        result[student_id] = {
            "observations": chips[:3],
            "seatContext": (
                f"{class_context}, last position {latest_position}"
                if latest_position
                else class_context
            ),
        }
    return result


@router.get("/api/concepts", response_model=list[ConceptResponse], tags=["content"])
async def concepts(
    session: DatabaseSession,
    response: Response,
    ids: str | None = Query(default=None),
    search: str | None = Query(default=None, min_length=1, max_length=120),
    limit: LimitQuery = DEFAULT_LIMIT,
    offset: OffsetQuery = 0,
) -> list[ConceptResponse]:
    """List or look up concepts.

    Totals are in the X-Total-Count and X-Has-More headers. An explicit `ids`
    lookup is not paged — the caller already knows how many it asked for.
    """
    if ids:
        concept_ids = [_uuid(item) for item in ids.split(",") if item.strip()]
        records = (
            await session.scalars(
                select(Concept).where(Concept.id.in_(concept_ids)).order_by(Concept.name)
            )
        ).all()
        set_page_headers(response, total=len(records), limit=len(records) or 1, offset=0)
        return [
            ConceptResponse(
                id=item.id, name=item.name, subject=item.subject, lessonId=item.lesson_id
            )
            for item in records
        ]
    query = select(Concept).order_by(Concept.name)
    if search:
        query = query.where(Concept.name.ilike(f"%{search}%"))
    records, total = await paginate(session, query, limit=limit, offset=offset)
    set_page_headers(response, total=total, limit=limit, offset=offset)
    return [
        ConceptResponse(id=item.id, name=item.name, subject=item.subject, lessonId=item.lesson_id)
        for item in records
    ]


@router.get(
    "/api/concepts/{concept_id}",
    response_model=ConceptResponse,
    tags=["content"],
)
async def concept(concept_id: UUID, session: DatabaseSession) -> ConceptResponse:
    record = await session.get(Concept, concept_id)
    if record is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Concept not found")
    return ConceptResponse(
        id=record.id, name=record.name, subject=record.subject, lessonId=record.lesson_id
    )


@router.get("/api/content/lessons/totals", response_model=LibraryTotalsResponse, tags=["content"])
async def library_totals(
    principal: PrincipalDependency,
    session: DatabaseSession,
    scope: LessonScope | None = None,
) -> dict[str, int]:
    """Counts across the caller's full library, independent of page size."""
    actor = await require_school_actor(
        session,
        principal,
        roles={UserRole.TEACHER, UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN},
    )
    visible = accessible_lessons_query(actor, scope=scope)
    if visible is None:
        return {"lessonsUploaded": 0, "liveToClasses": 0, "inReview": 0}
    live = (
        select(LessonAssignment.id)
        .where(
            LessonAssignment.lesson_id == Lesson.id,
            LessonAssignment.class_id.is_not(None),
            LessonAssignment.status != "cancelled",
            or_(
                LessonAssignment.available_from.is_(None),
                LessonAssignment.available_from <= datetime.now(UTC),
            ),
        )
        .exists()
    )
    review = or_(
        select(LessonSegment.id)
        .where(
            LessonSegment.lesson_id == Lesson.id,
            LessonSegment.needs_review.is_(True),
            LessonSegment.approved_at.is_(None),
        )
        .exists(),
        select(LessonKeyPoint.id)
        .where(
            LessonKeyPoint.lesson_id == Lesson.id,
            LessonKeyPoint.review_state == "unsure",
        )
        .exists(),
    )
    row = (
        await session.execute(
            select(
                func.count(Lesson.id),
                func.count(Lesson.id).filter(live),
                func.count(Lesson.id).filter(review),
            ).where(Lesson.id.in_(visible.with_only_columns(Lesson.id).order_by(None)))
        )
    ).one()
    return {"lessonsUploaded": row[0], "liveToClasses": row[1], "inReview": row[2]}


@router.get(
    "/api/content/lessons",
    response_model=list[LessonSummaryResponse],
    operation_id="content_list_lessons_compatibility",
    tags=["content"],
)
async def list_lessons(
    response: Response,
    principal: PrincipalDependency,
    session: DatabaseSession,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    scope: LessonScope | None = None,
) -> list[LessonSummaryResponse]:
    """The same lessons GET /api/v1/lessons returns.

    These two used to disagree - this one also returned school-less lessons -
    so the same teacher saw a different library depending on which endpoint
    the client happened to call.
    """
    user = await session.get(User, principal.user_id)
    if user is None:
        return []
    lessons, total = await accessible_lessons_page(
        session, user, scope=scope, limit=limit, offset=offset
    )
    set_page_headers(response, total=total, limit=limit, offset=offset)
    counts = dict(
        (
            await session.execute(
                select(LessonAssignment.lesson_id, func.count(LessonAssignment.id))
                .where(
                    LessonAssignment.lesson_id.in_([item.id for item in lessons]),
                    LessonAssignment.status != "cancelled",
                )
                .group_by(LessonAssignment.lesson_id)
            )
        ).all()
    )
    authors = await _author_names(session, list(lessons))
    from nevo.api.lesson_review import review_complete_map
    from nevo.api.product_learning import _unapproved_counts

    ids = [lesson.id for lesson in lessons]
    # Not asked twice with checks excluded any more: a lesson offered as
    # assignable while its questions were unreviewed is the half-delivered
    # lesson Lydia ruled against on 7 November.
    complete = await review_complete_map(session, ids)
    assignable = complete
    outstanding = await _unapproved_counts(session, ids)
    return [
        _lesson_summary(
            item,
            assignment_count=int(counts.get(item.id, 0)),
            author_names=authors,
            review_complete=complete.get(item.id, False),
            can_assign=assignable.get(item.id, False) and outstanding.get(item.id, 0) == 0,
        )
        for item in lessons
    ]


async def _author_names(session: DatabaseSession, lessons: list[Lesson]) -> dict[UUID, str]:
    ids = {lesson.created_by_user_id for lesson in lessons if lesson.created_by_user_id}
    if not ids:
        return {}
    rows = (
        await session.execute(
            select(User.id, User.first_name, User.last_name).where(User.id.in_(ids))
        )
    ).all()
    return {
        user_id: " ".join(part for part in (first, last) if part).strip() or "Unknown"
        for user_id, first, last in rows
    }


@router.get(
    "/api/content/lessons/{lesson_id}",
    response_model=LessonDetailResponse,
    operation_id="content_lesson_detail_compatibility",
    tags=["content"],
    responses={
        403: {"description": "Student: consent_pending, consent_required or consent_withdrawn"},
        503: {"description": "consent_service_unavailable: processing fails closed"},
    },
)
async def lesson_detail(
    lesson_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    consent: StudentLearningConsent = None,
) -> LessonDetailResponse:
    from nevo.intelligence.delivery_preferences import opening_format, segment_choice

    actor = await require_school_actor(session, principal)
    lesson = await session.get(Lesson, lesson_id)
    if lesson is None or (lesson.school_id is not None and lesson.school_id != actor.school_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Lesson not found")
    segments = (
        await session.scalars(
            select(LessonSegment)
            .where(LessonSegment.lesson_id == lesson_id)
            .order_by(LessonSegment.sequence_order)
        )
    ).all()
    modules = (
        await session.scalars(
            select(LessonModule)
            .where(LessonModule.lesson_id == lesson_id)
            .order_by(LessonModule.sequence_order)
        )
    ).all()
    assignment_count = await session.scalar(
        select(func.count(LessonAssignment.id)).where(
            LessonAssignment.lesson_id == lesson_id,
            LessonAssignment.status != "cancelled",
        )
    )
    from nevo.content_parsing.modules import delivery_modules
    from nevo.intelligence.learning_runtime import ensure_onboarding

    if actor.role == UserRole.STUDENT:
        from nevo.api.product_learning import _lesson_for_actor

        await _lesson_for_actor(lesson_id, principal, session)
        await ensure_onboarding(session, actor)
        segments = [item for item in segments if "safety_hold" not in (item.review_reasons or ())]
    modules = delivery_modules(lesson.id, segments, modules)
    from nevo.api.lesson_contracts import depth_reviewer_names

    reviewer_names = (
        await depth_reviewer_names(session, segments, lesson.school_id)
        if actor.role != UserRole.STUDENT
        else {}
    )
    from nevo.intelligence.session_delivery import lesson_delivery_config

    reading_config = (
        await lesson_delivery_config(session, actor, lesson_id)
        if actor.role == UserRole.STUDENT
        else {}
    )
    from nevo.db.models.signal_event import LessonSession

    sitting = (
        await session.scalar(
            select(LessonSession)
            .where(
                LessonSession.student_id == actor.id,
                LessonSession.lesson_id == lesson_id,
                LessonSession.completion_status == "in_progress",
                LessonSession.ended_at.is_(None),
            )
            .order_by(LessonSession.started_at.desc())
            .limit(1)
        )
        if actor.role == UserRole.STUDENT
        else None
    )
    recommendations = (sitting.delivery_state or {}).get("recommendations", {}) if sitting else {}
    from nevo.intelligence.format_memory import opening_source

    opening = (
        await opening_source(session, actor, sitting) if actor.role == UserRole.STUDENT else None
    )
    from nevo.api.lesson_review import _review_result, approved_check_ids, approved_level_ids
    from nevo.api.product_learning import _unapproved_counts, assessment_with_concepts

    end_check = await assessment_with_concepts(session, lesson)  # S131
    review = await _review_result(session, lesson) if actor.role != UserRole.STUDENT else None
    reviewed_checks = await approved_check_ids(session, lesson.id)
    reviewed_levels = (
        await approved_level_ids(session, lesson.id) if actor.role == UserRole.STUDENT else set()
    )
    outstanding = (
        (await _unapproved_counts(session, [lesson.id])).get(lesson.id, 0) if review else 0
    )
    response = LessonDetailResponse(
        **_lesson_summary(
            lesson,
            assignment_count=int(assignment_count or 0),
            review_complete=review.review_complete if review else False,
            can_assign=bool(review and review.ready_to_assign and outstanding == 0),
        ).model_dump(by_alias=True),
        confirmationSummary=lesson.confirmation_summary,
        recap=lesson.recap,
        assessment=[
            ComprehensionCheckpoint.model_validate(item)
            for item in (
                student_checkpoint_payloads(
                    end_check,
                    segment_key="lesson-assessment",
                    presentation_seed=str(actor.id),
                    reviewed_question_ids={
                        qid for sid, qid in reviewed_checks if sid == str(lesson.id)
                    },
                    reviewed_level_ids={
                        qid for sid, qid in reviewed_levels if sid == str(lesson.id)
                    },
                )
                if actor.role == UserRole.STUDENT
                else checkpoint_payloads(
                    end_check,
                    segment_key="lesson-assessment",
                    presentation_seed=str(actor.id),
                )
            )
            if actor.role != UserRole.STUDENT or item["teacherReviewed"]
        ],
        segments=[
            LessonSegmentResponse(
                id=item.id,
                segmentKey=item.segment_key,
                contentType=item.content_type.value,
                sequenceOrder=item.sequence_order,
                title=item.title,
                body=item.body,
                readingChunks=item.reading_chunks or reading_chunks(item.segment_key, item.body),
                readingGroups=reading_groups(
                    item.reading_chunks or reading_chunks(item.segment_key, item.body),
                    reading_config,
                ),
                availableModalities=(
                    student_modalities(item)
                    if actor.role == UserRole.STUDENT
                    else list(item.available_modalities)
                ),
                availableFormats=student_modalities(item),
                primaryModality=segment_choice(sitting, item).get("modality")
                or opening_format(opening, item),
                deliveryPreference=segment_choice(sitting, item) or None,
                recommendedFormat=recommendations.get(str(item.id))
                if recommendations.get(str(item.id)) in student_modalities(item)
                else None,
                comprehensionCheckpoints=(
                    student_checkpoint_payloads(
                        item.comprehension_checkpoints,
                        segment_key=item.segment_key,
                        presentation_seed=str(actor.id),
                        question_offset=item.sequence_order - 1,
                        reviewed_question_ids={
                            qid for sid, qid in reviewed_checks if sid == str(item.id)
                        },
                        reviewed_level_ids={
                            qid for sid, qid in reviewed_levels if sid == str(item.id)
                        },
                    )
                    if actor.role == UserRole.STUDENT
                    else checkpoint_payloads(
                        item.comprehension_checkpoints,
                        segment_key=item.segment_key,
                        presentation_seed=str(actor.id),
                        question_offset=item.sequence_order - 1,
                        include_pending_guidance=True,
                        reviewed_question_ids={
                            qid for sid, qid in reviewed_checks if sid == str(item.id)
                        },
                    )
                ),
                textVariant=item.text_variant,
                visualVariant=(
                    safety_reviewed_visual(item.visual_variant)
                    if actor.role == UserRole.STUDENT
                    else item.visual_variant
                ),
                audioVariant=item.audio_variant,
                interactiveVariant=student_activity(item)
                if actor.role == UserRole.STUDENT
                else activity_for_delivery(item.interactive_variant, item.body),
                classPractical=(item.interactive_variant or {}).get("classPractical")
                if actor.role != UserRole.STUDENT
                else None,
                activityAvailability=(
                    ActivityAvailability(
                        reachableByStudents=False,
                        reason="safety_instruction_not_rendered",
                    )
                    if actor.role != UserRole.STUDENT
                    and isinstance(item.interactive_variant, dict)
                    and item.interactive_variant.get("steps")
                    and activity_for_delivery(item.interactive_variant, item.body).get("safety")
                    and student_activity(item) is None
                    else None
                ),
                calculationVariant=calculation_for_delivery(
                    item.calculation_variant,
                    for_teacher=actor.role != UserRole.STUDENT,
                    segment_id=item.id,
                ),
                depthVariants=depth_payloads(
                    item.depth_variants,
                    item.text_variant,
                    for_student=actor.role == UserRole.STUDENT,
                    reviewer_names=reviewer_names,
                ),
                needsReview=item.needs_review,
                reviewReasons=list(item.review_reasons),
                approved=item.approved_at is not None,
                approvedAt=item.approved_at,
                estimatedMinutes=item.estimated_minutes,
            )
            for item in segments
        ],
        modules=[
            SharedLessonModuleResponse(
                id=item.id,
                title=item.title,
                recap=item.recap,
                preview=item.preview,
                sequenceOrder=item.sequence_order,
                segmentIds=item.segment_ids,
                segmentRecordIds=[
                    segment.id
                    for key in item.segment_ids
                    for segment in segments
                    if key in {segment.segment_key, str(segment.id)}
                ],
            )
            for item in modules
        ],
    )
    if actor.role == UserRole.STUDENT:
        return JSONResponse(online_student_lesson(response.model_dump(mode="json", by_alias=True)))
    return response


@router.post(
    "/api/content/upload",
    response_model=ParseAcceptedResponse,
    status_code=status.HTTP_202_ACCEPTED,
    tags=["content"],
    responses={
        400: {"description": "No readable lesson text was found in the file"},
        403: {"description": "Role is not permitted to upload content"},
    },
)
async def upload_content(
    principal: PrincipalDependency,
    session: DatabaseSession,
    service: ContentParsingDependency,
    file: UploadedLessonFile,
    subject: Annotated[str | None, Form(max_length=120)] = None,
) -> ParseAcceptedResponse:
    """Take the file, then parse it behind the response.

    Reading the document is fast and its failures are worth answering
    immediately - an unreadable file should say so rather than be discovered
    minutes later. Everything after that is model calls and media generation,
    which is why it is not something to hold a request open for. Poll
    ``pollUrl`` until it reports finished.
    """
    if service is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE)
    content = await file.read()
    if len(content) > MAX_LESSON_UPLOAD_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=(f"Lesson file exceeds {MAX_LESSON_UPLOAD_BYTES // (1024 * 1024)} MB"),
        )
    source_text = _extract_text(file.filename or "lesson.txt", content)
    if not source_text.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Nevo could not extract readable lesson text from this file.",
        )
    actor = await require_school_actor(
        session, principal, roles={"teacher", "senco_admin", "other_admin"}
    )
    reused = await find_reusable_upload(
        session,
        actor_id=actor.id,
        school_id=actor.school_id,
        scope="lesson",
        content=content,
        subject=subject,
    )
    if reused is not None:
        reused_lesson = UUID(str(reused.structure["lessonId"]))
        run = await session.scalar(
            select(ContentParseRun)
            .where(
                ContentParseRun.lesson_id == reused_lesson,
                ContentParseRun.status.in_(["completed", "completed_with_review"]),
            )
            .order_by(ContentParseRun.created_at.desc())
        )
        if run is not None:
            await record_reused_media(session, reused)
            return ParseAcceptedResponse.started(lesson_id=reused_lesson, parse_run_id=run.id)
    lesson_id, parse_run_id = await service.start(
        request=ContentParseRequest(
            title=_title_from_filename(file.filename),
            source_type=_source_type(file.filename),
            source_text=source_text,
            pages=(SourcePage(page_number=1, text=source_text),),
            source_metadata={
                "fileName": file.filename,
                "contentType": file.content_type,
                "byteLength": len(content),
                **({"subject": subject.strip()} if subject and subject.strip() else {}),
            },
        ),
        requested_by_user_id=principal.user_id,
    )
    return ParseAcceptedResponse.started(lesson_id=lesson_id, parse_run_id=parse_run_id)


@router.post(
    "/api/v1/lesson-assignments",
    response_model=LessonAssignmentResponse,
    status_code=201,
    tags=["learning product"],
    deprecated=True,
    description=(
        "Superseded by POST /api/v1/assignments, which takes several lessons, "
        "reports duplicates rather than erroring on a retry, and refuses a "
        "lesson a teacher has not approved. Nothing calls this one. Kept only "
        "so a client written against it does not break on the day it is "
        "removed; do not build anything new on it."
    ),
)
async def create_lesson_assignments(
    payload: LessonAssignmentRequest,
    principal: PrincipalDependency,
    session: DatabaseSession,
    assignment_service: AssignmentServiceDependency,
) -> LessonAssignmentResponse:
    user = await require_school_actor(
        session,
        principal,
        roles={"teacher", "senco_admin", "other_admin"},
    )
    lesson = await session.get(Lesson, payload.lesson_id)
    if lesson is None or lesson.school_id != user.school_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Lesson not found")
    await require_approved_lessons(session, [lesson.id])
    student_ids = list(payload.student_ids)
    if payload.class_id is not None:
        await require_class_access(session, user, payload.class_id)
        rows = await session.scalars(
            select(StudentClassEnrollment.student_id).where(
                StudentClassEnrollment.class_id == payload.class_id
            )
        )
        student_ids.extend(rows.all())
    unique_student_ids = sorted(set(student_ids), key=str)
    for student_id in unique_student_ids:
        await require_student_access(session, principal, student_id)
    if not unique_student_ids:
        return LessonAssignmentResponse(assignmentIds=[], createdCount=0)
    created = await assignment_service.create_legacy(
        lesson_id=payload.lesson_id,
        student_ids=unique_student_ids,
        teacher_id=principal.user_id,
        class_id=payload.class_id,
        due_at=payload.due_at,
        available_from=payload.available_from,
        note=payload.note,
    )
    return LessonAssignmentResponse(assignmentIds=created, createdCount=len(created))


async def _escalation_class(session: DatabaseSession, student: User | None) -> Class | None:
    if student is None:
        return None
    return await session.scalar(
        select(Class)
        .join(StudentClassEnrollment, StudentClassEnrollment.class_id == Class.id)
        .where(
            StudentClassEnrollment.student_id == student.id,
            Class.school_id == student.school_id,
            Class.archived_at.is_(None),
        )
        .order_by(Class.name)
        .limit(1)
    )


async def _escalation_response(
    session: DatabaseSession,
    record: Escalation,
    student: User,
    *,
    notified_count: int | None = None,
) -> EscalationResponse:
    teacher = await session.get(User, record.teacher_id)
    viewer = await session.get(User, record.acknowledged_by) if record.acknowledged_by else None
    recipient = (
        await session.get(User, record.recipient_user_id) if record.recipient_user_id else None
    )
    school_class = await _escalation_class(session, student)
    recipient_name = _display_name(recipient) if recipient else None
    return EscalationResponse(
        id=record.id,
        studentId=record.student_id,
        studentFirstName=student.first_name,
        studentName=_display_name(student),
        classId=school_class.id if school_class else None,
        className=school_class.name if school_class else None,
        teacherId=record.teacher_id,
        teacherName=_display_name(teacher) if teacher else None,
        note=record.teacher_note,
        recentPicture=await _recent_picture(session, record.student_id),
        generatedAt=record.generated_at,
        acknowledged=record.acknowledged_at is not None,
        acknowledgedAt=record.acknowledged_at,
        acknowledgedBy=record.acknowledged_by,
        acknowledgedByName=_display_name(viewer) if viewer else None,
        routedTo=record.routed_to,
        recipientId=record.recipient_user_id,
        recipientName=recipient_name,
        receivedAt=record.received_at,
        receiptLine=(
            f"Sent to {recipient_name} on {record.received_at:%d %B %Y at %H:%M UTC}"
            if recipient_name and record.received_at
            else None
        ),
        notifiedCount=notified_count,
    )


@router.post(
    "/api/v1/escalations",
    response_model=EscalationResponse,
    status_code=status.HTTP_201_CREATED,
    tags=["messaging"],
)
async def create_escalation(
    payload: EscalationCreateRequest,
    principal: PrincipalDependency,
    actor: TeacherScope,
    session: DatabaseSession,
) -> EscalationResponse:
    await require_student_access(session, principal, payload.student_id)
    student = await session.get(User, payload.student_id)
    if payload.attention_flag_id is not None:
        flag = await session.get(AttentionFlag, payload.attention_flag_id)
        if flag is None or flag.student_id != payload.student_id:
            raise HTTPException(status_code=404, detail="Attention flag not found")
    await session.scalar(select(School.id).where(School.id == actor.school_id).with_for_update())
    holders = await _holders(session, actor.school_id)
    fallback = None
    if not holders:
        fallback = await fallback_school_admin(session, actor.school_id)
        if fallback is None:
            raise HTTPException(status_code=409, detail={"code": "concern_recipient_unavailable"})
    record = Escalation(
        attention_flag_id=payload.attention_flag_id,
        student_id=payload.student_id,
        teacher_id=actor.user_id,
        teacher_note=payload.note.strip(),
        routed_to="school_admin" if fallback else "learning_support",
        recipient_user_id=fallback.id if fallback else None,
        received_at=datetime.now(UTC) if fallback else None,
    )
    session.add(record)
    await session.flush()
    if fallback:
        session.add(
            Notification(
                recipient_id=fallback.id,
                recipient_role=fallback.role.value,
                type=NotificationType.CONCEPT_SUPPORT_NEEDED.value,
                title="A teacher raised a concern",
                description=f"A concern about {_display_name(student)} needs your attention.",
                # This admin cannot open the Learning Support list, so they
                # are sent to where they can give it to someone, as a
                # safeguarding notice does (S202).
                navigates_to="/admin/team",
                category=NotificationCategory.ATTENTION.value,
            )
        )
    else:
        for grant in holders:
            holder = await session.get(User, grant.holder_user_id)
            if holder is None:
                continue
            session.add(
                Notification(
                    recipient_id=holder.id,
                    recipient_role=holder.role.value,
                    type=NotificationType.CONCEPT_SUPPORT_NEEDED.value,
                    title="A teacher raised a concern",
                    description=f"A concern about {_display_name(student)} needs your attention.",
                    navigates_to=(
                        f"/teacher/students/{student.id}"
                        if holder.role == UserRole.TEACHER
                        else "/admin/senco"
                    ),
                    category=NotificationCategory.ATTENTION.value,
                )
            )
    result = await _escalation_response(
        session, record, student, notified_count=1 if fallback else len(holders)
    )
    await session.commit()
    return result


@router.get(
    "/api/v1/escalations",
    response_model=list[EscalationResponse],
    responses={
        200: {
            "description": "Paged concerns; total and remaining pages are reported in headers. "
            "X-Narrowed is true unless the viewer holds Learning Support, because "
            "everyone else sees only concerns addressed to them or their own classes.",
            "headers": {
                "X-Total-Count": {"schema": {"type": "integer"}},
                "X-Has-More": {"schema": {"type": "boolean"}},
                "X-Narrowed": {"schema": {"type": "boolean"}},
            },
        }
    },
    tags=["messaging"],
)
async def list_escalations(
    principal: PrincipalDependency,
    session: DatabaseSession,
    response: Response,
    open_only: Annotated[bool, Query(alias="openOnly")] = False,
    student_id: Annotated[UUID | None, Query(alias="studentId")] = None,
    class_id: Annotated[UUID | None, Query(alias="classId")] = None,
    limit: LimitQuery = DEFAULT_LIMIT,
    offset: OffsetQuery = 0,
) -> list[EscalationResponse]:
    actor = await require_school_actor(
        session,
        principal,
        roles={UserRole.TEACHER, UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN},
    )
    query = (
        select(Escalation, User)
        .join(User, User.id == Escalation.student_id)
        .where(User.school_id == actor.school_id)
        .order_by(Escalation.generated_at.desc())
    )
    is_holder = await holds_learning_support(session, actor)
    own_class = Escalation.student_id.in_(
        select(StudentClassEnrollment.student_id)
        .join(
            TeacherClassAssignment,
            TeacherClassAssignment.class_id == StudentClassEnrollment.class_id,
        )
        .where(
            TeacherClassAssignment.teacher_id == actor.id,
            TeacherClassAssignment.removed_at.is_(None),
        )
    )
    if not await can_be_class_teacher(session, actor):
        own_class = false()
    if is_holder:
        query = query.where(
            or_(
                Escalation.routed_to == "learning_support",
                Escalation.recipient_user_id == actor.id,
                own_class,
            )
        )
    else:
        query = query.where(or_(Escalation.recipient_user_id == actor.id, own_class))
    # S27. Only a Learning Support holder reads the school's concerns; anyone
    # else reads the ones addressed to them and their own classes'.
    set_narrowed_header(response, not is_holder)
    if open_only:
        query = query.where(Escalation.acknowledged_at.is_(None))
    if student_id is not None:
        query = query.where(Escalation.student_id == student_id)
    if class_id is not None:
        query = query.where(
            Escalation.student_id.in_(
                select(StudentClassEnrollment.student_id).where(
                    StudentClassEnrollment.class_id == class_id
                )
            )
        )
    total = int(
        await session.scalar(select(func.count()).select_from(query.order_by(None).subquery())) or 0
    )
    set_page_headers(response, total=total, limit=limit, offset=offset)
    rows = (await session.execute(query.limit(limit).offset(offset))).all()
    result: list[EscalationResponse] = []
    for record, student in rows:
        result.append(await _escalation_response(session, record, student))
    return result


@router.post(
    "/api/v1/escalations/{escalation_id}/acknowledge",
    response_model=EscalationResponse,
    tags=["messaging"],
    responses={404: {"description": "No such escalation in this school"}},
)
async def acknowledge_escalation(
    escalation_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> EscalationResponse:
    """Mark a raised concern as seen, and say who saw it.

    The read has always carried `acknowledged` and nothing could set it, so a
    SENCo could read a teacher's concern about a child and had no way to close
    it - and the teacher who raised it was never told anybody had looked.

    Acknowledging twice is not an error. The first acknowledgement stands,
    because the question a teacher is asking is "has somebody seen this", and
    the answer does not change when a second person opens it.
    """
    actor = await require_school_actor(
        session,
        principal,
        roles={UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN},
    )
    record = await session.get(Escalation, escalation_id)
    student = await session.get(User, record.student_id) if record else None
    if record is None or student is None or student.school_id != actor.school_id:
        raise HTTPException(status_code=404, detail="Escalation not found")
    if record.routed_to == "school_admin":
        if record.recipient_user_id != actor.id:
            raise HTTPException(status_code=403, detail={"code": "concern_recipient_required"})
    else:
        await require_learning_support(session, actor)
    if record.acknowledged_at is None:
        record.acknowledged_at = datetime.now(UTC)
        record.acknowledged_by = actor.id
    result = await _escalation_response(session, record, student)
    await session.commit()
    return result


@router.post(
    "/api/v1/lessons/{lesson_id}/segments/{segment_id}/approve",
    response_model=SegmentApprovalResponse,
    tags=["learning product"],
    responses={404: {"description": "No such segment in this school's lesson"}},
)
async def approve_segment(
    lesson_id: UUID,
    segment_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    gateway: AiGatewayDependency,
) -> SegmentApprovalResponse:
    """Approve one segment's variants for children to see.

    Per segment, because that is how the screen works: a teacher walks the
    lesson one segment at a time and approves each. Per lesson rather than per
    class - approving once is approving, and a teacher who has read a segment
    has read it whichever class they hand it to next.

    Approving twice is not an error. The first approval stands, so a teacher
    revisiting a lesson does not overwrite the record of who cleared it.
    """
    user = await require_school_actor(
        session,
        principal,
        roles={"teacher", "senco_admin", "other_admin"},
    )
    lesson = await session.get(Lesson, lesson_id)
    segment = await session.get(LessonSegment, segment_id)
    if (
        lesson is None
        or segment is None
        or lesson.school_id != user.school_id
        or segment.lesson_id != lesson.id
    ):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Segment not found")
    if segment.approved_at is None:
        segment.approved_at = datetime.now(UTC)
        segment.approved_by = user.id
    variants = dict(segment.depth_variants or {})
    from nevo.lesson_review.service import _lesson_safety_context

    for key in ("simplified", "expanded"):
        if isinstance(variants.get(key), dict) and variants[key].get("body"):
            try:
                await gateway.check_content(
                    variants[key]["body"],
                    requester_user_id=user.id,
                    phase="rewrite_approval",
                    lesson_context=_lesson_safety_context(
                        lesson, segment, review_status="teacher_approval_pending"
                    ),
                )
            except AiGatewayError as error:
                raise public_ai_error(error, audience="teacher") from error
            variants[key] = {**variants[key], "safetyPolicyVersion": POLICY_VERSION}
        if isinstance(variants.get(key), dict) and not (
            variants[key].get("reviewStatus") == "approved"
            and variants[key].get("reviewedBy")
            and variants[key].get("reviewedAt")
        ):
            variants[key] = {
                **variants[key],
                "reviewStatus": "approved",
                "reviewedBy": str(user.id),
                "reviewedAt": datetime.now(UTC).isoformat(),
            }
    segment.depth_variants = variants
    await session.flush()
    total, approved = await _approval_counts(session, lesson.id)
    await session.commit()
    return SegmentApprovalResponse(
        lessonId=lesson.id,
        segmentId=segment.id,
        approvedAt=segment.approved_at,
        approvedBy=segment.approved_by,
        approvedSegmentCount=approved,
        segmentCount=total,
        lessonApproved=approved == total,
    )


async def _approval_counts(session: AsyncSession, lesson_id: UUID) -> tuple[int, int]:
    """How many segments there are, and how many are approved."""
    total = int(
        await session.scalar(
            select(func.count(LessonSegment.id)).where(LessonSegment.lesson_id == lesson_id)
        )
        or 0
    )
    approved = int(
        await session.scalar(
            select(func.count(LessonSegment.id)).where(
                LessonSegment.lesson_id == lesson_id,
                LessonSegment.approved_at.is_not(None),
            )
        )
        or 0
    )
    return total, approved


@router.get(
    "/api/notifications",
    response_model=NotificationListResponse,
    tags=["notifications"],
)
async def list_notifications(
    principal: PrincipalDependency,
    session: DatabaseSession,
    archived: ArchivedFilter = False,
    q: NotificationSearch = None,
    limit: LimitQuery = DEFAULT_LIMIT,
    offset: OffsetQuery = 0,
    category: Annotated[
        list[NotificationCategory] | None,
        Query(
            description=(
                "S99: only these categories. Repeat for several "
                "(?category=billing&category=consent). The same categories the "
                "preferences use; total and hasMore count the filtered set."
            )
        ),
    ] = None,
) -> NotificationListResponse:
    """List the caller's notifications.

    Defaults to the active inbox. Pass ``archived=true`` for the archive view;
    without it, archiving was a one-way action with nowhere to look afterwards.

    ``total`` and ``hasMore`` describe the whole matching set, so a busy inbox
    is visibly paged rather than silently cut off at the page size.
    """
    archived_clause = (
        Notification.archived_at.is_not(None) if archived else Notification.archived_at.is_(None)
    )
    preference, not_muted = _not_muted_in_app(principal.user_id)
    query = (
        select(Notification)
        .outerjoin(
            preference,
            and_(
                preference.user_id == Notification.recipient_id,
                preference.category == Notification.category,
            ),
        )
        .where(
            Notification.recipient_id == principal.user_id,
            archived_clause,
            not_muted,
        )
        .order_by(Notification.created_at.desc())
    )
    if q:
        pattern = f"%{q.strip()}%"
        query = query.where(
            or_(Notification.title.ilike(pattern), Notification.description.ilike(pattern))
        )
    if category:
        query = query.where(Notification.category.in_([item.value for item in category]))
    records, total = await paginate(session, query, limit=limit, offset=offset)
    # The badge counts every unread notification in the active inbox, not just
    # the ones on this page — a count that changed as you paged would be wrong.
    unread_total = await session.scalar(
        select(func.count(Notification.id)).where(
            Notification.recipient_id == principal.user_id,
            Notification.archived_at.is_(None),
            Notification.read.is_(False),
        )
    )
    return NotificationListResponse(
        notifications=[_notification(item) for item in records],
        unreadCount=int(unread_total or 0),
        total=total,
        hasMore=has_more(total=total, limit=limit, offset=offset),
    )


@router.get(
    "/api/notifications/unread-count",
    response_model=UnreadCountResponse,
    tags=["notifications"],
)
async def unread_count(
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> UnreadCountResponse:
    # The same clause the list uses. A badge counting notifications the
    # inbox will not show is a number nobody can clear.
    preference, not_muted = _not_muted_in_app(principal.user_id)
    count = await session.scalar(
        select(func.count())
        .select_from(Notification)
        .outerjoin(
            preference,
            and_(
                preference.user_id == Notification.recipient_id,
                preference.category == Notification.category,
            ),
        )
        .where(Notification.recipient_id == principal.user_id, Notification.read.is_(False))
        .where(Notification.archived_at.is_(None))
        .where(not_muted)
    )
    return UnreadCountResponse(count=int(count or 0))


@router.post(
    "/api/notifications/{notification_id}/read",
    status_code=204,
    tags=["notifications"],
)
async def mark_notification_read(
    notification_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> None:
    result = await session.execute(
        update(Notification)
        .where(Notification.id == notification_id, Notification.recipient_id == principal.user_id)
        .values(read=True, updated_at=datetime.now(UTC))
    )
    if result.rowcount == 0:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Notification not found")
    await session.commit()


@router.get(
    "/api/messages/threads",
    response_model=MessageThreadListResponse,
    tags=["messaging"],
)
async def message_threads(
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> MessageThreadListResponse:
    user = await session.get(User, principal.user_id)
    if user is None or user.school_id is None:
        return MessageThreadListResponse(threads=[], total=0)
    if user.role is UserRole.STUDENT:
        # A child's first message needs a thread id but, before this, the list
        # was empty and creating one required the child to know their own user
        # id as the recipient. Materialise the one empty teacher conversation
        # once an active class teacher exists.
        teacher_id = await _routing_teacher_id(session, user.id)
        if teacher_id is not None:
            await _find_or_create_thread(
                session,
                user,
                SendMessageRequest(
                    recipientId=user.id,
                    recipientType=MessageRecipientType.STUDENT,
                    content="thread setup",
                ),
            )
            await session.commit()
    query = select(MessageThread).where(MessageThread.school_id == user.school_id)
    query = query.where(
        _thread_access_clause(
            user,
            teacher_scope=await can_be_class_teacher(session, user)
            and not await holds_learning_support(session, user),
        )
    )
    records = (await session.scalars(query.order_by(MessageThread.last_message_at.desc()))).all()
    threads = [await _thread_response(session, item, user.id) for item in records]
    return MessageThreadListResponse(threads=threads, total=len(threads))


@router.get(
    "/api/messages/threads/{thread_id}",
    response_model=MessageListResponse,
    tags=["messaging"],
)
async def thread_messages(
    thread_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> MessageListResponse:
    thread = await _require_thread_access(session, principal.user_id, thread_id)
    rows = (
        await session.execute(
            select(Message, User)
            .outerjoin(User, User.id == Message.sender_id)
            .where(Message.thread_id == thread.id)
            .order_by(Message.created_at)
        )
    ).all()
    await _mark_thread_read(session, thread.id, principal.user_id)
    await session.commit()
    return MessageListResponse(
        threadId=thread.id,
        messages=[
            MessageResponse(
                messageId=message.id,
                threadId=message.thread_id,
                senderId=message.sender_id,
                senderName=_display_name(sender) if sender else None,
                content=message.content,
                createdAt=message.created_at,
            )
            for message, sender in rows
        ],
    )


@router.post(
    "/api/messages/threads/{thread_id}/read",
    response_model=MessageThreadResponse,
    tags=["messaging"],
)
async def mark_thread_read(
    thread_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> MessageThreadResponse:
    """Clear a thread's unread badge without opening it.

    Fetching the thread also marks it read, but that makes clearing the badge
    a side effect of a GET — a prefetch or a retry would clear it. This is the
    explicit way to do it, and returns the updated thread so the badge can be
    reconciled without a second request.
    """
    thread = await _require_thread_access(session, principal.user_id, thread_id)
    await _mark_thread_read(session, thread.id, principal.user_id)
    await session.commit()
    return await _thread_response(session, thread, principal.user_id)


@router.post(
    "/api/messages/threads/{thread_id}/reply",
    response_model=MessageResponse,
    status_code=201,
    tags=["messaging"],
)
async def reply_to_thread(
    thread_id: UUID,
    payload: ReplyMessageRequest,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> MessageResponse:
    """Reply inside an existing accessible thread, including as a student."""
    thread = await _require_thread_access(session, principal.user_id, thread_id)
    user = await actor_user(session, principal)
    content = payload.content.strip()
    message = Message(thread_id=thread.id, sender_id=user.id, content=content)
    thread.latest_preview = content[:255]
    thread.last_message_at = datetime.now(UTC)
    session.add(message)
    await session.flush()
    await _mark_thread_read(session, thread.id, user.id)
    await _notify_thread_message(session, thread, user)
    await session.commit()
    return MessageResponse(
        messageId=message.id,
        threadId=thread.id,
        senderId=user.id,
        senderName=_display_name(user),
        content=message.content,
        createdAt=message.created_at,
    )


@router.post(
    "/api/messages",
    response_model=MessageResponse,
    status_code=201,
    responses={409: {"description": "student_has_no_assigned_teacher"}},
    tags=["messaging"],
)
async def send_message(
    payload: SendMessageRequest,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> MessageResponse:
    user = await session.get(User, principal.user_id)
    if user is None or user.school_id is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="School context required")
    if user.role is UserRole.STUDENT and await _routing_teacher_id(session, user.id) is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "student_has_no_assigned_teacher",
                "message": "Your school has not assigned a teacher to this class yet.",
            },
        )
    thread = await _find_or_create_thread(session, user, payload)
    message = Message(thread_id=thread.id, sender_id=user.id, content=payload.content.strip())
    thread.latest_preview = payload.content.strip()[:255]
    thread.last_message_at = datetime.now(UTC)
    session.add(message)
    await session.flush()
    await _mark_thread_read(session, thread.id, user.id)
    await _notify_thread_message(session, thread, user)
    await session.commit()
    return MessageResponse(
        messageId=message.id,
        threadId=thread.id,
        senderId=user.id,
        senderName=_display_name(user),
        content=message.content,
        createdAt=message.created_at,
    )


@router.post(
    "/api/baseline/trials",
    response_model=BaselineSubmitResponse,
    tags=["intelligence"],
)
async def submit_baseline_trials(
    payload: BaselineTrialsRequest,
    principal: PrincipalDependency,
    session: DatabaseSession,
    consent: StudentLearningConsent = None,
) -> BaselineSubmitResponse:
    """Take the baseline as it happened and reduce it here. Ask B9.

    ``/api/baseline/submit`` takes a vector the device has already computed:
    accuracy, mean response time, spans, each marked against an answer key the
    device held. That is a measure of a child decided on the child's own
    tablet, and the architecture forbids it.

    This takes the trials instead. Where a trial names an item from the probe
    bank, it is marked here against the stored answer and whatever the client
    said about correctness is ignored. The arithmetic - accuracy, mean and
    median response time, and the per-condition breakdown - is done on this
    side, which is also the only way a congruency or dot-ratio split can be
    trusted.

    The trials themselves are not kept. The reduction is what the engine
    reads, and holding six hundred raw trials per child earns nothing.
    """

    if principal.role != "student":
        raise HTTPException(403, detail="Student account required")
    marked: list[dict[str, object]] = []
    user = await session.get(User, principal.user_id, with_for_update=True)
    if user is None:
        raise HTTPException(404, detail="Student not found")
    item_ids = [
        trial.probe_item_id
        for trial in payload.trials
        if trial.probe_item_id and not trial.practice
    ]
    answers: dict[UUID, str] = {}
    if item_ids:
        rows = await session.execute(
            select(ProbeItem.id, ProbeItem.correct_option).where(
                ProbeItem.id.in_(item_ids),
                ProbeItem.school_id == user.school_id,
                ProbeItem.retired.is_(False),
            )
        )
        answers = {row[0]: str(row[1]) for row in rows.all()}
        if set(item_ids) != set(answers):
            raise HTTPException(404, detail="Probe item not found")
    for trial in payload.trials:
        if trial.practice:
            continue
        if trial.skipped or (trial.response or "").strip().casefold() == "not_sure":
            # A skipped step and an explicit "not sure" are declines. Neither
            # is evidence that the child answered incorrectly.
            continue
        # S83: marked from the stimulus wherever the trial carries it; the
        # device's own verdict only for a trial that carries nothing to mark.
        from nevo.intelligence.baseline import mark_from_stimulus

        server_mark = mark_from_stimulus(
            response=trial.response,
            target=trial.target,
            left_count=trial.left_count,
            right_count=trial.right_count,
            presented_sequence=trial.presented_sequence,
            recalled_sequence=trial.recalled_sequence,
            recall_direction=trial.recall_direction,
            expected_response=trial.expected_response,
        )
        correct = server_mark if server_mark is not None else trial.correct
        if (
            trial.left_count is not None
            and trial.right_count is not None
            and trial.left_count == trial.right_count
        ):
            continue
        expected = answers.get(trial.probe_item_id) if trial.probe_item_id else None
        if expected is not None:
            if not (trial.response or "").strip():
                continue
            # We hold the answer, so the client's verdict is not consulted.
            correct = (trial.response or "").strip().casefold() == expected.strip().casefold()
        if correct is None:
            continue
        marked.append(
            {
                "dimension": trial.dimension,
                "condition": trial.condition,
                "correct": bool(correct),
                "responseTimeMs": trial.response_time_ms,
                "readingWordCount": trial.reading_word_count,
                "sequenceLength": trial.sequence_length
                or (len(trial.presented_sequence) if trial.presented_sequence else None),
                "dotRatio": trial.dot_ratio
                or (
                    max(trial.left_count, trial.right_count)
                    / min(trial.left_count, trial.right_count)
                    if trial.left_count and trial.right_count
                    else None
                ),
            }
        )
    user = await session.get(User, principal.user_id)
    held_baselines = (
        dict((user.baseline_profile or {}).get("motor_baselines") or {}) if user else {}
    )
    if "mobile_touch" in held_baselines and "phone_touch" not in held_baselines:
        held_baselines["phone_touch"] = held_baselines.pop("mobile_touch")
    measurement = None
    if payload.motor_samples_ms:
        if payload.form_factor is None:
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "motor_form_factor_required",
                    "message": "Send the form factor with motor timings.",
                },
            )
        scored = payload.motor_samples_ms[2:]
        if scored:
            measurement = {
                "motorBaselineMs": statistics.median(scored),
                "scoredSampleCount": len(scored),
                "missCount": payload.motor_miss_count,
                "measurement": "reach_and_tap",
                "latencyStatus": "corrected",
            }
            held_baselines[payload.form_factor] = measurement
    selected_motor = held_baselines.get(payload.form_factor) if payload.form_factor else None
    if selected_motor:
        for trial in marked:
            if trial["responseTimeMs"] is not None and trial["dimension"] in {"ps", "attention"}:
                trial["responseTimeMs"] = max(
                    0, trial["responseTimeMs"] - selected_motor["motorBaselineMs"]
                )
    features = reduce_trials(marked)
    interference_trials = [
        trial for trial in marked if trial["dimension"] in {"inhibition", "interference_control"}
    ]
    if interference_trials:
        from nevo.intelligence.interference import reduce_interference

        features = [
            row
            for row in features
            if row.get("dimension") not in {"inhibition", "interference_control"}
        ]
        features.append(
            {
                "dimension": "inhibition",
                "measurement": reduce_interference(interference_trials),
            }
        )
    baseline_profile, engine_config = build_baseline_profile(
        session_id=payload.session_id,
        features=features,
        previous_profile=user.baseline_profile if user else None,
        previous_engine_config=user.engine_config if user else None,
    )
    baseline_profile["motor_step_skipped"] = payload.motor_step_skipped
    baseline_profile["motor_baselines"] = held_baselines
    baseline_profile["motor_latency_status"] = (
        "corrected" if selected_motor else "uncorrected_no_baseline"
    )
    if selected_motor:
        baseline_profile["motor_baseline_ms"] = selected_motor["motorBaselineMs"]
        baseline_profile["motor_scored_sample_count"] = selected_motor["scoredSampleCount"]
        baseline_profile["motor_miss_count"] = selected_motor["missCount"]
    engine_config["pacing"]["latencyStatus"] = baseline_profile["motor_latency_status"]
    engine_config["pacing"]["motorFormFactor"] = payload.form_factor
    if payload.age_band is not None:
        baseline_profile["age_band"] = payload.age_band.value
    if payload.form_factor is not None:
        baseline_profile["form_factor"] = payload.form_factor
    from nevo.intelligence.learning_runtime import merge_baseline

    baseline_profile = merge_baseline(
        user.baseline_profile or {} if user else {},
        baseline_profile,
        {trial.dimension for trial in payload.trials if not trial.skipped},
    )
    from nevo.intelligence.baseline import read_aloud_signal

    read_aloud = read_aloud_signal(
        (user.baseline_profile or {}).get("read_aloud") if user else None,
        conditions=[
            trial.condition
            for trial in payload.trials
            if trial.dimension == "reading" and not trial.skipped
        ],
        reported=payload.read_aloud,
        now=datetime.now(UTC),
    )
    if read_aloud is not None:
        baseline_profile["read_aloud"] = read_aloud
    await session.execute(
        update(User)
        .where(User.id == principal.user_id)
        .values(baseline_profile=baseline_profile, engine_config=engine_config)
    )
    await session.commit()
    return BaselineSubmitResponse(
        status="stored",
        # The number of reduced features, not the number of trials sent: the
        # trials are the input and this is what the engine actually reads.
        featureCount=len(features),
        baselineProfile={},
        engineConfig=engine_config,
    )


@router.post(
    "/api/baseline/submit",
    response_model=BaselineSubmitResponse,
    tags=["intelligence"],
)
async def submit_baseline(
    payload: BaselineSubmitRequest,
    principal: PrincipalDependency,
    session: DatabaseSession,
    consent: StudentLearningConsent = None,
) -> BaselineSubmitResponse:
    if principal.role != "student":
        raise HTTPException(403, detail="Student account required")
    features = payload.features
    try:
        validate_signal_privacy(features)
    except ValueError as error:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "Raw interaction fields are device-only. Submit reduced "
                "aggregate baseline features."
            ),
        ) from error
    user = await session.get(User, principal.user_id, with_for_update=True)
    baseline_profile, engine_config = build_baseline_profile(
        session_id=payload.session_id,
        features=features,
        previous_profile=user.baseline_profile if user else None,
        previous_engine_config=user.engine_config if user else None,
    )
    from nevo.intelligence.learning_runtime import merge_baseline

    user = await session.get(User, principal.user_id)
    dimensions = set()
    for feature in features:
        module = feature.get("module")
        if module == "grid_span" and int(feature.get("roundsCompleted") or 0) > 0:
            dimensions.add("wmc")
        acts = feature.get("acts") or {}
        if isinstance(acts, dict) and any(
            isinstance(value, dict) and int(value.get("trials") or 0) > 0 for value in acts.values()
        ):
            if module == "pattern_flanker":
                dimensions.update({"ps", "attention"})
            elif module == "sentence_dot":
                dimensions.update({"reading", "ans"})
    baseline_profile = merge_baseline(
        user.baseline_profile or {} if user else {}, baseline_profile, dimensions
    )
    await session.execute(
        update(User)
        .where(User.id == principal.user_id)
        .values(
            baseline_profile=baseline_profile,
            engine_config=engine_config,
        )
    )
    await session.commit()
    return BaselineSubmitResponse(
        status="accepted",
        featureCount=len(features),
        baselineProfile={},
        engineConfig=engine_config,
    )


@router.get(
    "/api/baseline/recalibrate-prompt/{student_id}",
    response_model=BaselinePromptResponse,
    tags=["intelligence"],
)
async def recalibrate_prompt(
    student_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    consent: StudentLearningConsent = None,
    form_factor: Annotated[
        BaselineFormFactor | None,
        Query(
            alias="formFactor",
            description=(
                "The device in use. On a touch screen with no motor timing held for it, "
                "today's warm-up is the motor task (S84). Send the same formFactor with "
                "the answer."
            ),
        ),
    ] = None,
) -> BaselinePromptResponse:
    del consent
    await require_student_access(session, principal, student_id)
    if principal.role == "student" and principal.user_id != student_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Students can view only their own warm-up prompt",
        )
    dimension, item, served = await _todays_prompt(session, student_id, form_factor)
    done, answered_at = await _warm_up_state(session, student_id)
    return BaselinePromptResponse(
        dimension=dimension,
        itemId=str(item["id"]),
        subjectId=item.get("subjectId"),
        question=str(item.get("question", "")),
        options=[
            BaselinePromptOption(value=value, label=label)
            for value, label in cast(list[tuple[str, str]], item.get("options", []))
        ],
        served=served,
        doneToday=done,
        answeredAt=answered_at,
        motorTask={"sampleCount": 8, "practiceCount": 2} if dimension == "motor_speed" else None,
    )


@router.post(
    "/api/baseline/recalibrate-prompt/{student_id}/response",
    response_model=BaselinePromptResult,
    tags=["intelligence"],
)
async def record_recalibrate_answer(
    student_id: UUID,
    payload: BaselinePromptAnswer,
    principal: PrincipalDependency,
    session: DatabaseSession,
    consent: StudentLearningConsent = None,
) -> BaselinePromptResult:
    """Take the child's warm-up pick and mark it here.

    The prompt used to come with its own answer key, so the device marked the
    child's pick and sent a verdict. The architecture forbids that, and it
    means a measure of a child is decided by something a child is holding.
    The key stays on this side; the client sends the pick.

    Answering twice on the same day is accepted and does not overwrite the
    first answer - a second tablet offering the warm-up again is the bug in
    ask B10, and punishing the child for it would be a worse one.
    """

    del consent
    await require_student_access(session, principal, student_id)
    if principal.role == "student" and principal.user_id != student_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Students can answer only their own warm-up",
        )
    dimension, item, served = await _todays_prompt(session, student_id, payload.form_factor)
    if served and payload.item_id is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"code": "warm_up_answer_required", "message": "Choose an answer."},
        )
    if not served and payload.item_id is not None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"code": "warm_up_device_task", "message": "This warm-up runs on the device."},
        )
    if payload.item_id is not None and payload.item_id != str(item["id"]):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "warm_up_item_stale",
                "message": "That is not today's warm-up. Read the prompt again.",
            },
        )
    user = await session.get(User, student_id, with_for_update=True)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Student not found")
    done, answered_at = await _warm_up_state(session, student_id)
    if not done:
        if dimension == "motor_speed":
            if payload.trials:
                raise HTTPException(
                    422,
                    detail={
                        "code": "motor_samples_required",
                        "message": (
                            "Send motorSamplesMs, not scored trials, for a motor-speed warm-up."
                        ),
                    },
                )
            if not payload.motor_step_skipped and (
                payload.motor_samples_ms is None or payload.form_factor is None
            ):
                raise HTTPException(
                    422,
                    detail={
                        "code": "motor_samples_required",
                        "message": (
                            "Send eight motorSamplesMs and formFactor, or mark the task skipped."
                        ),
                    },
                )
            if payload.motor_step_skipped and payload.motor_samples_ms is not None:
                raise HTTPException(
                    422,
                    detail={
                        "code": "motor_samples_conflict",
                        "message": "A skipped task cannot carry motor samples.",
                    },
                )
        elif payload.motor_samples_ms is not None or payload.motor_step_skipped:
            raise HTTPException(
                422,
                detail={
                    "code": "motor_task_not_due",
                    "message": "Motor samples are accepted only on a motor-speed day.",
                },
            )
    # A device task carries no answer to mark. It is still a completed
    # warm-up, and the point of recording it is that the next tablet knows.
    correct = (
        payload.value.strip().casefold() == str(item["answer"]).strip().casefold()
        if served
        and payload.item_id is not None
        and payload.value is not None
        and payload.value.strip().casefold() != "not_sure"
        else None
    )
    measurement_status = (
        ((user.preferences or {}).get(_WARM_UP_KEY) or {}).get("measurementStatus", "receipt_only")
        if done
        else "receipt_only"
    )
    if not done:
        if any(trial.dimension != dimension for trial in payload.trials):
            raise HTTPException(
                422,
                detail={
                    "code": "warm_up_dimension_mismatch",
                    "message": "Send results for today's activity only.",
                },
            )
        features = []
        if dimension == "motor_speed" and payload.motor_samples_ms is not None:
            form_factor = (
                "phone_touch" if payload.form_factor == "mobile_touch" else payload.form_factor
            )
            baselines = dict((user.baseline_profile or {}).get("motor_baselines") or {})
            measurement = {
                "motorBaselineMs": statistics.median(payload.motor_samples_ms[2:]),
                "scoredSampleCount": 6,
                "missCount": payload.motor_miss_count,
                "measurement": "reach_and_tap",
                "latencyStatus": "corrected",
            }
            baselines[form_factor] = measurement
            user.baseline_profile = {
                **dict(user.baseline_profile or {}),
                "motor_baselines": baselines,
                "motor_latency_status": "corrected",
                "motor_baseline_ms": measurement["motorBaselineMs"],
            }
            config = dict(user.engine_config or {})
            config["pacing"] = {**dict(config.get("pacing") or {}), "latencyStatus": "corrected"}
            user.engine_config = config
            measurement_status = "recalibrated"
        if served and correct is not None:
            features = reduce_trials([{"dimension": "domain", "correct": correct}])
        elif payload.trials:
            motor = (
                ((user.baseline_profile or {}).get("motor_baselines") or {})
                .get(
                    "phone_touch" if payload.form_factor == "mobile_touch" else payload.form_factor,
                    {},
                )
                .get("motorBaselineMs", 0)
            )
            features = reduce_trials(
                [
                    {
                        "dimension": trial.dimension,
                        "condition": trial.condition,
                        "correct": _trial_correct(trial),
                        "responseTimeMs": max(
                            0,
                            trial.response_time_ms
                            - (motor if trial.dimension in {"ps", "attention"} else 0),
                        )
                        if trial.response_time_ms is not None
                        else None,
                        "readingWordCount": trial.reading_word_count,
                        "sequenceLength": trial.sequence_length,
                        "dotRatio": trial.dot_ratio,
                    }
                    for trial in payload.trials
                    if not trial.skipped
                    and _trial_correct(trial) is not None
                    and (trial.response or "").strip().casefold() != "not_sure"
                ]
            )
        if features:
            baseline, config = build_baseline_profile(
                session_id=f"warmup:{student_id}:{datetime.now(UTC).date().isoformat()}",
                features=features,
                previous_profile=user.baseline_profile,
                previous_engine_config=user.engine_config,
            )
            if served and item.get("subjectId"):
                from nevo.mastery.engine import bkt_update

                subject = await session.get(SchoolSubject, UUID(str(item["subjectId"])))
                placements = dict(baseline.get("subject_placements") or {})
                key = subject.name.casefold()
                placements[key] = bkt_update(
                    float(placements.get(key, 0.5)),
                    correct=correct,
                    guess=1 / max(2, len(item.get("options") or [])),
                    slip=0.1,
                    transition=0,
                )
                placements[str(subject.id)] = placements[key]
                baseline["subject_placements"] = placements
            user.baseline_profile, user.engine_config = baseline, config
            measurement_status = "recalibrated"
        elif served or payload.trials or dimension == "domain":
            measurement_status = "unavailable"
        answered_at = datetime.now(UTC)
        user.preferences = {
            **dict(user.preferences or {}),
            _WARM_UP_KEY: {
                "date": answered_at.date().isoformat(),
                "itemId": payload.item_id,
                "dimension": dimension,
                "served": served,
                "measurementStatus": measurement_status,
                "answeredAt": answered_at.isoformat(),
            },
        }
        await session.commit()
    return BaselinePromptResult(
        dimension=dimension,
        answeredAt=answered_at or datetime.now(UTC),
        measurementStatus=measurement_status,
    )


#: Where today's warm-up is remembered. On the account, not the device.
_WARM_UP_KEY = "warmUp"


def _today_dimension(student_id: UUID) -> BaselineDimension:
    """Today's canonical dimension for this child. Stable for the UTC day."""

    day_number = datetime.now(UTC).date().toordinal()
    student_seed = int.from_bytes(hashlib.sha256(str(student_id).encode()).digest()[:8], "big")
    return BASELINE_DIMENSIONS[(day_number + student_seed) % len(BASELINE_DIMENSIONS)]


TOUCH_FORM_FACTORS = {"tablet_touch", "phone_touch", "mobile_touch"}


async def _todays_prompt(
    session: DatabaseSession, student_id: UUID, form_factor: str | None = None
) -> tuple[BaselineDimension, dict[str, object], bool]:
    """Return a server-owned domain probe or an explicit device task.

    S84: on a touch screen Nevo holds no motor timing for, today's warm-up is
    the motor task, whatever the rotation says. Motor timing is per form
    factor, and response times on a touch screen are read against it, so
    without one every timed measure that day is uncorrected.
    """

    dimension = _today_dimension(student_id)
    if form_factor in TOUCH_FORM_FACTORS:
        canonical = "phone_touch" if form_factor == "mobile_touch" else form_factor
        learner = await session.get(User, student_id)
        profile = cast(dict[str, Any], (learner.baseline_profile or {}) if learner else {})
        held = dict(cast(dict[str, Any], profile.get("motor_baselines") or {}))
        if "mobile_touch" in held:
            held.setdefault("phone_touch", held["mobile_touch"])
        if canonical not in held:
            dimension = "motor_speed"
    if dimension != "domain":
        return dimension, {"id": f"device:{dimension}", "options": []}, False

    student = await session.get(User, student_id)
    if student is None or student.school_id is None:
        return dimension, {"id": "device:domain-unavailable", "options": []}, False
    probes = list(
        await session.scalars(
            select(ProbeItem)
            .join(ClassSubject, ClassSubject.school_subject_id == ProbeItem.school_subject_id)
            .join(StudentClassEnrollment, StudentClassEnrollment.class_id == ClassSubject.class_id)
            .where(
                StudentClassEnrollment.student_id == student_id,
                ProbeItem.school_id == student.school_id,
                ProbeItem.retired.is_(False),
            )
            .distinct()
            .order_by(ProbeItem.id)
        )
    )
    if not probes:
        return dimension, {"id": "device:domain-unavailable", "options": []}, False
    from nevo.probe.presentation import ordered_options, standalone_question

    probes = [probe for probe in probes if standalone_question(probe.question)]
    if not probes:
        return dimension, {"id": "device:domain-unavailable", "options": []}, False
    day_number = datetime.now(UTC).date().toordinal()
    student_seed = int.from_bytes(hashlib.sha256(str(student_id).encode()).digest()[:8], "big")
    probe = probes[(day_number + student_seed) % len(probes)]
    options = [
        (str(option.get("value", "")), str(option.get("label", "")))
        for option in ordered_options(
            probe.options,
            seed=f"{student_id}:{probe.school_subject_id}",
            answer_key=probe.correct_option,
            question_index=day_number,
            position_seed=f"{student_id}:{probe.school_subject_id}",
        )
    ]
    return (
        dimension,
        {
            "id": str(probe.id),
            "subjectId": str(probe.school_subject_id),
            "question": probe.question,
            "options": options,
            "answer": probe.correct_option,
        },
        True,
    )


async def _warm_up_state(
    session: DatabaseSession, student_id: UUID
) -> tuple[bool, datetime | None]:
    """Whether this child has done today's warm-up, and when."""

    user = await session.get(User, student_id)
    held = (user.preferences or {}).get(_WARM_UP_KEY) if user else None
    if not isinstance(held, dict):
        return False, None
    if str(held.get("date")) != datetime.now(UTC).date().isoformat():
        return False, None
    stamp = held.get("answeredAt")
    try:
        answered_at = datetime.fromisoformat(str(stamp)) if stamp else None
    except ValueError:
        answered_at = None
    return True, answered_at


@router.get("/api/analytics/schools", response_model=SchoolHealthResponse, tags=["admin"])
async def school_health(
    actor: OversightScope, analytics_service: SchoolAnalyticsServiceDependency
) -> dict[str, object]:
    school_id = actor.school_id
    if school_id is None:
        raise HTTPException(status_code=403, detail="School context required")
    snapshot = await analytics_service.health(school_id)
    return {
        "schoolId": str(snapshot.school_id),
        "studentCount": snapshot.student_count,
        "activeStudentsLast30Days": snapshot.active_students_last_30_days,
        "completedLessonSessions": snapshot.completed_lesson_sessions,
        "participationRate": round(
            snapshot.active_students_last_30_days / snapshot.student_count, 4
        )
        if snapshot.student_count
        else 0.0,
    }


@router.get("/api/analytics/outcomes", response_model=OutcomesResponse, tags=["admin"])
async def outcomes(
    actor: OversightScope,
    session: DatabaseSession,
    analytics_service: SchoolAnalyticsServiceDependency,
    school_id: SchoolIdQuery = None,
    year_group: str | None = Query(default=None, alias="yearGroup"),
    interval: Literal["month", "week"] = "month",
    first: Annotated[date | None, Query(alias="from")] = None,
    last: Annotated[date | None, Query(alias="to")] = None,
) -> dict[str, object]:
    """Lessons over time, for the school or one year group (S94, L148).

    A year group is given as rates, without counts: taking the others' counts
    from the school's would give those of a group too small to report. One
    with too few learners in a month or week carries withheldLabel alone.
    """

    from nevo.api.reports import checked_period, cohort_of, day_start
    from nevo.transformation_metrics.service import REPORTING_FLOOR, WITHHELD_LABEL

    target_school_id = school_id or actor.school_id
    if target_school_id is None or target_school_id != actor.school_id:
        raise HTTPException(status_code=404, detail="School not found")
    checked_period(first, last)
    label: str | None = None
    learners: list[UUID] | None = None
    if year_group is not None:
        label, learners = await cohort_of(session, target_school_id, year_group)
    rows = await analytics_service.outcomes(
        target_school_id,
        interval=interval,
        learners=learners,
        since=day_start(first) if first else None,
        until=day_start(last + timedelta(days=1)) if last else None,
    )
    return {
        "schoolId": str(target_school_id),
        "yearGroup": label,
        "interval": interval,
        "outcomes": [
            {"period": row.period.isoformat(), "withheldLabel": WITHHELD_LABEL}
            if label is not None and row.learners < REPORTING_FLOOR
            else {
                "period": row.period.isoformat(),
                "sessions": row.sessions if label is None else None,
                "completedSessions": row.completed_sessions if label is None else None,
                "completionRate": round(
                    row.completed_sessions / row.sessions, 4 if label is None else 2
                )
                if row.sessions
                else 0.0,
                "averageAdaptations": round(row.average_adaptations, 3 if label is None else 1),
            }
            for row in rows
        ],
    }


@router.get(
    "/api/intelligence/profile/{student_id}",
    response_model=ProfileAliasResponse,
    tags=["intelligence"],
)
async def learner_profile_alias(
    student_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    learner_profile_summary: LearnerProfileSummaryServiceDependency,
) -> dict[str, object]:
    await require_student_access(session, principal, student_id)
    summary = await learner_profile_summary.summary_for(student_id)
    if not summary.observed:
        return {"studentId": str(student_id), "status": "not_observed_yet"}
    return {
        "studentId": str(student_id),
        "status": "observed",
        "observedEventCount": summary.observed_event_count,
    }


@router.get(
    "/api/intelligence/flags",
    response_model=list[AttentionFlagResponse],
    tags=["intelligence"],
    responses={
        200: {
            "description": "X-Narrowed is true when the list is a teacher's own classes "
            "only (a teacher without Learning Support).",
            "headers": {
                "X-Total-Count": {"schema": {"type": "integer"}},
                "X-Has-More": {"schema": {"type": "boolean"}},
                "X-Narrowed": {"schema": {"type": "boolean"}},
                "X-Window-Start": {"schema": {"type": "string", "format": "date-time"}},
                "X-Window-End": {"schema": {"type": "string", "format": "date-time"}},
            },
        }
    },
)
async def flags_alias(
    principal: PrincipalDependency,
    session: DatabaseSession,
    response: Response,
    student_id: StudentIdQuery = None,
    class_id: ClassIdQuery = None,
    limit: LimitQuery = DEFAULT_LIMIT,
    offset: OffsetQuery = 0,
    unseen_only: bool = Query(default=False, alias="unseenOnly"),
    open_only: bool = Query(default=False, alias="openOnly"),
    window_days: int | None = Query(default=None, alias="windowDays", ge=1, le=365),
) -> list[dict[str, object]]:
    """List attention flags.

    windowDays limits the list to flags raised in that many days up to now,
    and the period applied comes back in X-Window-Start and X-Window-End
    (S105), so "This week:" can be drawn from windowDays=7. Without it the
    list is not windowed and those headers are absent.

    This returns a bare array, so the unpaged total and whether more remains
    are reported in the X-Total-Count and X-Has-More headers rather than the
    body. Previously the list was capped at 50 with no way to tell.
    """
    actor = await actor_user(session, principal)
    query = select(AttentionFlag).order_by(AttentionFlag.generated_at.desc())
    if window_days is not None:
        window_end = datetime.now(UTC)
        window_start = window_end - timedelta(days=window_days)
        query = query.where(AttentionFlag.generated_at >= window_start)
        response.headers["X-Window-Start"] = window_start.isoformat()
        response.headers["X-Window-End"] = window_end.isoformat()
    if open_only:
        query = query.where(AttentionFlag.resolved_at.is_(None))
    narrowed = await can_be_class_teacher(session, actor) and not await holds_learning_support(
        session, actor
    )
    set_narrowed_header(response, narrowed)
    if narrowed:
        query = query.where(
            AttentionFlag.student_id.in_(
                select(StudentClassEnrollment.student_id)
                .join(
                    TeacherClassAssignment,
                    TeacherClassAssignment.class_id == StudentClassEnrollment.class_id,
                )
                .where(
                    TeacherClassAssignment.teacher_id == actor.id,
                    TeacherClassAssignment.removed_at.is_(None),
                )
            )
        )
    if unseen_only:
        query = query.where(
            ~select(AttentionFlagRead.flag_id)
            .where(
                AttentionFlagRead.flag_id == AttentionFlag.id,
                AttentionFlagRead.user_id == actor.id,
            )
            .exists()
        )
    if class_id is not None:
        await require_class_access(session, actor, class_id)
        query = query.join(
            StudentClassEnrollment,
            StudentClassEnrollment.student_id == AttentionFlag.student_id,
        ).where(StudentClassEnrollment.class_id == class_id)
    if student_id is not None:
        await require_student_access(session, principal, student_id)
        query = query.where(AttentionFlag.student_id == student_id)
    elif principal.role == "student":
        query = query.where(AttentionFlag.student_id == principal.user_id)
    else:
        query = query.join(User, User.id == AttentionFlag.student_id).where(
            User.school_id == actor.school_id
        )
    rows, total = await paginate(session, query, limit=limit, offset=offset)
    set_page_headers(response, total=total, limit=limit, offset=offset)
    reads = {
        read.flag_id: read
        for read in await session.scalars(
            select(AttentionFlagRead).where(
                AttentionFlagRead.user_id == actor.id,
                AttentionFlagRead.flag_id.in_([item.id for item in rows]),
            )
        )
    }
    flagged = {item.student_id for item in rows}
    children = {
        child.id: child for child in await session.scalars(select(User).where(User.id.in_(flagged)))
    }
    # S104: each child's current class, the earliest-joined if there are two.
    classes: dict[UUID, tuple[UUID, str]] = {}
    for child_id, klass_id, klass_name in await session.execute(
        select(StudentClassEnrollment.student_id, Class.id, Class.name)
        .join(Class, Class.id == StudentClassEnrollment.class_id)
        .where(
            StudentClassEnrollment.student_id.in_(flagged),
            Class.archived_at.is_(None),
        )
        .order_by(StudentClassEnrollment.created_at)
    ):
        classes.setdefault(child_id, (klass_id, klass_name))
    result: list[dict[str, object]] = []
    for item in rows:
        viewer = await session.get(User, item.acknowledged_by) if item.acknowledged_by else None
        child = children.get(item.student_id)
        klass = classes.get(item.student_id)
        result.append(
            {
                "id": str(item.id),
                "studentId": str(item.student_id),
                "studentFirstName": child.first_name if child else None,
                "studentLastName": child.last_name if child else None,
                "classId": klass[0] if klass else None,
                "className": klass[1] if klass else None,
                "flagType": item.flag_type.value,
                "description": item.description,
                "generatedAt": item.generated_at.isoformat(),
                "acknowledged": item.acknowledged_at is not None,
                "acknowledgedAt": item.acknowledged_at,
                "acknowledgedBy": item.acknowledged_by,
                "acknowledgedByName": _display_name(viewer) if viewer else None,
                "resolvedAt": item.resolved_at,
                "evidenceSeries": item.evidence_series,
                "actionTargets": item.action_targets,
                "seenByMe": item.id in reads,
                "seenAt": reads[item.id].seen_at if item.id in reads else None,
            }
        )
    return result


@router.post(
    "/api/intelligence/flags/{flag_id}/acknowledge",
    response_model=AttentionFlagResponse,
    tags=["intelligence"],
)
async def acknowledge_flag(
    flag_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> dict[str, object]:
    """Record that a staff member has seen and actioned a flag.

    Idempotent: acknowledging an already-acknowledged flag keeps the original
    acknowledgement rather than reassigning it to whoever clicked last.
    """
    actor = await actor_user(session, principal)
    if principal.role == "student":
        raise HTTPException(status_code=403, detail="Students cannot acknowledge flags")
    flag = await session.get(AttentionFlag, flag_id, with_for_update=True)
    if flag is None:
        raise HTTPException(status_code=404, detail="Flag not found")
    await require_student_access(session, principal, flag.student_id)
    await require_learning_support(session, actor)
    if flag.acknowledged_at is None:
        flag.acknowledged_at = datetime.now(UTC)
        flag.acknowledged_by = actor.id
        await session.commit()
    viewer = await session.get(User, flag.acknowledged_by) if flag.acknowledged_by else None
    return {
        "id": str(flag.id),
        "studentId": str(flag.student_id),
        "flagType": flag.flag_type.value,
        "description": flag.description,
        "generatedAt": flag.generated_at.isoformat(),
        "acknowledged": True,
        "acknowledgedAt": flag.acknowledged_at,
        "acknowledgedBy": flag.acknowledged_by,
        "acknowledgedByName": _display_name(viewer) if viewer else None,
        "resolvedAt": flag.resolved_at,
        "evidenceSeries": flag.evidence_series,
        "actionTargets": flag.action_targets,
    }


@router.post(
    "/api/intelligence/flags/{flag_id}/seen",
    response_model=AttentionFlagResponse,
    tags=["intelligence"],
)
async def mark_flag_seen(flag_id: UUID, principal: PrincipalDependency, session: DatabaseSession):
    """Personal dismissal only; never a Learning Support acknowledgement."""
    actor = await actor_user(session, principal)
    if actor.role.value not in {"teacher", "senco_admin", "other_admin"}:
        raise HTTPException(403, detail="Staff account required")
    flag = await session.get(AttentionFlag, flag_id)
    if flag is None:
        raise HTTPException(404, detail="Flag not found")
    await require_student_access(session, principal, flag.student_id)
    await session.execute(
        insert(AttentionFlagRead)
        .values(flag_id=flag.id, user_id=actor.id)
        .on_conflict_do_nothing(index_elements=["flag_id", "user_id"])
    )
    await session.commit()
    read = await session.get(AttentionFlagRead, (flag.id, actor.id))
    viewer = await session.get(User, flag.acknowledged_by) if flag.acknowledged_by else None
    return {
        "id": str(flag.id),
        "studentId": str(flag.student_id),
        "flagType": flag.flag_type.value,
        "description": flag.description,
        "generatedAt": flag.generated_at,
        "acknowledged": flag.acknowledged_at is not None,
        "acknowledgedAt": flag.acknowledged_at,
        "acknowledgedBy": flag.acknowledged_by,
        "acknowledgedByName": _display_name(viewer) if viewer else None,
        "resolvedAt": flag.resolved_at,
        "evidenceSeries": flag.evidence_series,
        "actionTargets": flag.action_targets,
        "seenByMe": True,
        "seenAt": read.seen_at,
    }


@router.get(
    "/api/intelligence/recommendations/{student_id}",
    response_model=list[InterventionResponse],
    tags=["intelligence"],
)
async def recommendations_alias(
    student_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    attention_flags: AttentionFlagDetectionServiceDependency,
) -> list[dict[str, object]]:
    await require_teaching_access(session, principal, student_id)
    rows = await attention_flags.recent_recommendations(student_id=student_id, limit=20)
    learner = await session.get(User, student_id)
    return [
        _recommendation(
            item,
            learner.first_name if learner else None,
            learner.last_name if learner else None,
        )
        for item in rows
    ]


def _recommendation(
    item: Any, first_name: str | None, last_name: str | None = None
) -> dict[str, object]:
    """One recommendation, with the action it leads to (S108)."""

    action = (
        {
            "kind": "open_lesson",
            "label": "Open the lesson",
            "target": f"/teacher/lessons/{item.lesson_id}",
        }
        if item.lesson_id
        else {
            "kind": "open_profile",
            "label": f"Open {first_name or 'this child'}'s profile",
            "target": f"/teacher/students/{item.student_id}",
        }
    )
    return {
        "id": str(item.id),
        "studentId": str(item.student_id),
        "studentFirstName": first_name,
        # S150: two children in a class can share a first name.
        "studentLastName": last_name,
        "lessonId": str(item.lesson_id) if item.lesson_id else None,
        "recommendationText": item.recommendation_text,
        "generatedAt": item.generated_at.isoformat(),
        "action": action,
    }


@router.get(
    "/api/v1/classes/{class_id}/recommendations",
    response_model=list[InterventionResponse],
    tags=["intelligence"],
)
async def class_recommendations(
    class_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    attention_flags: AttentionFlagDetectionServiceDependency,
) -> list[dict[str, object]]:
    """S108: the recent recommendations for every child in a class, newest
    first, at most five per child."""

    await require_class_access(session, principal, class_id)
    children = list(
        await session.scalars(
            select(User)
            .join(StudentClassEnrollment, StudentClassEnrollment.student_id == User.id)
            .where(StudentClassEnrollment.class_id == class_id)
        )
    )
    rows: list[dict[str, object]] = []
    for child in children:
        for item in await attention_flags.recent_recommendations(student_id=child.id, limit=5):
            rows.append(_recommendation(item, child.first_name, child.last_name))
    rows.sort(key=lambda row: str(row["generatedAt"]), reverse=True)
    return rows


@router.post(
    "/api/v1/auth/forgot-password",
    response_model=ResetReceipt,
    operation_id="authentication_forgot_password_compatibility",
    tags=["authentication"],
)
@router.post(
    "/api/v1/auth/password-reset/request",
    response_model=ResetReceipt,
    operation_id="authentication_password_reset_request_compatibility",
    tags=["authentication"],
)
async def request_password_reset(
    payload: ForgotPasswordRequest,
    auth_service: AuthServiceDependency,
    request: Request,
    session: DatabaseSession,
) -> ResetReceipt:
    mailer = getattr(request.app.state, "email_delivery", None)
    if not isinstance(mailer, ResendEmailDelivery) or not mailer.configured:
        raise HTTPException(status_code=503, detail="Password reset email is unavailable")
    token = await auth_service.create_password_reset_token(email=payload.email.lower())
    if token is not None:
        try:
            from nevo.auth.individual import sign_in_for

            account = await session.scalar(
                select(User).where(func.lower(User.email) == payload.email.lower())
            )
            reset_url = password_reset_url(
                mailer.frontend_base_url,
                token=token,
                sign_in_for=sign_in_for(account) if account else None,
            )
            await mailer.send(
                to=str(payload.email),
                subject="Reset your Nevo password",
                text=(
                    "A password reset was requested for your Nevo account.\n\n"
                    f"Reset it here: {reset_url}\n\n"
                    "This link expires in one hour. If you did not request it, "
                    "you can ignore this email."
                ),
                html=render_email(
                    heading="Reset your password",
                    preheader="The link expires in one hour.",
                    paragraphs=[
                        "A password reset was requested for your Nevo account.",
                    ],
                    cta=("Reset my password", reset_url),
                    footnote=(
                        "This link expires in one hour. If you did not request "
                        "it, you can ignore this email and nothing will change."
                    ),
                ),
            )
        except EmailDeliveryUnavailableError as error:
            raise HTTPException(
                status_code=503, detail="Password reset email is unavailable"
            ) from error
    return ResetReceipt(
        status="accepted",
        message="If the account exists, Nevo will send password reset instructions.",
    )


@router.get(
    "/api/settings/me",
    response_model=SettingsResponse,
    tags=["school administration"],
    deprecated=True,
    description=(
        "Superseded by GET /api/v1/settings/me, which returns the same "
        "preferences without the outer wrapper. Same data, same column."
    ),
)
async def get_settings(
    principal: PrincipalDependency,
    session: DatabaseSession,
    settings_service: PersonalSettingsServiceDependency,
) -> SettingsResponse:
    user = await actor_user(session, principal)
    snapshot = await settings_service.settings_for(user.id)
    preferences = {**snapshot.preferences, "avatarTone": snapshot.avatar_tone}
    return SettingsResponse(settings={"userId": str(snapshot.user_id), "preferences": preferences})


@router.put(
    "/api/settings/me",
    response_model=SettingsResponse,
    tags=["school administration"],
    deprecated=True,
    description=(
        "Superseded by PUT /api/v1/settings/me. Both merge into the same "
        "preferences now; this one takes loose top-level keys where the v1 "
        "pair takes them under `preferences`."
    ),
)
async def update_settings(
    payload: UpdateSettingsRequest,
    principal: PrincipalDependency,
    session: DatabaseSession,
    settings_service: PersonalSettingsServiceDependency,
) -> SettingsResponse:
    user = await actor_user(session, principal)
    incoming = payload.model_extra or {}
    try:
        snapshot = await settings_service.update_settings(user.id, incoming)
    except LearningStyleNotStoredError:
        raise HTTPException(
            422,
            detail={
                "code": "learning_style_not_stored",
                "message": "Learning-format preferences are not stored on an account.",
            },
        ) from None
    return SettingsResponse(
        settings={"userId": str(snapshot.user_id), "preferences": snapshot.preferences}
    )


def _display_name(user: User) -> str:
    """What to call this person, their own choice winning.

    A child who answered "What should we call you?" is called that, and the
    roster name stays as the school's record of them rather than being
    overwritten by a nickname.
    """

    chosen = (user.preferred_name or "").strip()
    if chosen:
        return chosen
    name = " ".join(part for part in (user.first_name, user.last_name) if part)
    return name or user.email or user.login_identifier or "Nevo user"


async def _recent_picture(session: AsyncSession, student_id: UUID) -> str:
    since = datetime.now(UTC) - timedelta(days=14)
    sessions = (
        await session.scalars(
            select(LessonSession).where(
                LessonSession.student_id == student_id,
                LessonSession.started_at >= since,
            )
        )
    ).all()
    completed = sum(item.completion_status is LessonCompletionStatus.COMPLETED for item in sessions)
    if not sessions:
        return "No lesson activity has been recorded in the past two weeks."
    if completed == len(sessions):
        return f"Completed {completed} recent lesson{'s' if completed != 1 else ''}."
    return (
        f"Completed {completed} of {len(sessions)} recent lesson sessions; "
        "the linked student record contains the current detail."
    )


async def _subjects_for_user(session: AsyncSession, user: User) -> list[str]:
    subjects = {
        str(item).strip() for item in user.preferences.get("subjects", []) if str(item).strip()
    }
    query = select(Lesson.subject).where(Lesson.subject.is_not(None))
    if user.role is UserRole.STUDENT:
        query = query.join(
            LessonAssignment,
            LessonAssignment.lesson_id == Lesson.id,
        ).where(
            LessonAssignment.student_id == user.id,
            LessonAssignment.status != "cancelled",
        )
    elif user.role is UserRole.TEACHER:
        query = query.where(Lesson.created_by_user_id == user.id)
    elif user.school_id is not None:
        query = query.where(Lesson.school_id == user.school_id)
    else:
        return sorted(subjects, key=str.casefold)
    subjects.update(
        str(item).strip()
        for item in (await session.scalars(query.distinct())).all()
        if item and str(item).strip()
    )
    return sorted(subjects, key=str.casefold)


def _uuid(value: str) -> UUID:
    try:
        return UUID(value.strip())
    except ValueError as error:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Invalid concept id",
        ) from error


def _lesson_summary(
    lesson: Lesson,
    *,
    assignment_count: int = 0,
    author_names: dict[UUID, str] | None = None,
    review_complete: bool = False,
    can_assign: bool = False,
) -> LessonSummaryResponse:
    return LessonSummaryResponse(
        id=lesson.id,
        title=lesson.title,
        description=lesson.description,
        sourceType=lesson.source_type.value,
        status=lesson.status.value,
        segmentCount=lesson.segment_count,
        reviewSegmentCount=lesson.review_segment_count,
        subject=lesson.subject,
        assignmentCount=assignment_count,
        reviewComplete=review_complete,
        canAssign=can_assign,
        estimatedMinutes=lesson.estimated_minutes,
        createdById=lesson.created_by_user_id,
        createdByName=(author_names or {}).get(lesson.created_by_user_id),
        createdAt=lesson.created_at,
    )


def _not_muted_in_app(user_id: UUID):
    """The clause that honours a muted category on the in-app side.

    T19. The seven switches on the settings screen store an in_app flag and
    an email flag per category. The email worker has always joined the email
    one; nothing ever read in_app, so muting a category in the app silenced
    nothing - every notification in it still arrived in the inbox and still
    counted towards the unread badge. The switch was there and did nothing,
    which is worse than not offering it.

    Shaped exactly like the email worker's rule so the two cannot disagree:
    show it when no preference row exists, because the default is on, and
    show it when the row says in_app.

    Consent is the exception, and the same exception the email side makes. A
    parent or an administrator who mutes a category must not thereby hide a
    consent action waiting on them - that is a notification about a child's
    permission to learn, and a muted switch is not consent to stop being
    asked.
    """
    preference = aliased(NotificationPreference)
    return (
        preference,
        or_(
            Notification.type == NotificationType.CONSENT_ACTION_REQUIRED.value,
            preference.id.is_(None),
            preference.in_app.is_(True),
        ),
    )


def _notification(item: Notification) -> NotificationResponse:
    return NotificationResponse(
        notificationId=item.id,
        recipientId=item.recipient_id,
        recipientRole=item.recipient_role,
        type=item.type,
        category=notification_category(item.type),
        title=item.title,
        description=item.description,
        read=item.read,
        createdAt=item.created_at,
        navigatesTo=item.navigates_to,
        archived=item.archived_at is not None,
        archivedAt=item.archived_at,
    )


def _title_from_filename(filename: str | None) -> str:
    """A lesson's name until the parser gives it a better one.

    This is what sits in a teacher's library, so `simple-interest-jss3.docx`
    becoming `simple interest jss3` is not good enough. Words are capitalised
    and a year group keeps the shape a Nigerian teacher writes it in: JSS3,
    not Jss3.
    """

    if not filename:
        return "Uploaded lesson"
    stem = re.sub(r"\.[A-Za-z0-9]+$", "", filename).replace("_", " ").replace("-", " ")
    words = []
    for word in stem.split():
        if re.fullmatch(r"[A-Za-z]{2,4}\d{1,2}", word):
            # jss3, ss2, p6: a class, and classes are written in capitals.
            words.append(word.upper())
        elif word.isupper():
            # Already an acronym the teacher typed that way.
            words.append(word)
        else:
            words.append(word[:1].upper() + word[1:])
    return " ".join(words).strip() or "Uploaded lesson"


def _source_type(filename: str | None):

    suffix = (filename or "").lower().rsplit(".", 1)[-1]
    return {
        "pdf": LessonSourceType.PDF,
        "docx": LessonSourceType.WORD,
        "pptx": LessonSourceType.POWERPOINT,
        "txt": LessonSourceType.TEXT,
        "md": LessonSourceType.TEXT,
    }.get(suffix, LessonSourceType.TEXT)


def _extract_text(filename: str, content: bytes) -> str:
    suffix = filename.lower().rsplit(".", 1)[-1]
    if suffix in {"txt", "md"}:
        return content.decode("utf-8", errors="ignore")
    if suffix == "pdf":
        try:
            from pypdf import PdfReader

            reader = PdfReader(BytesIO(content))
            return "\n".join(
                f"[Page {index}]\n{page.extract_text() or ''}"
                for index, page in enumerate(reader.pages, start=1)
            )
        except Exception as error:
            raise HTTPException(status_code=400, detail="Could not read PDF text") from error
    if suffix in {"docx", "pptx"}:
        return _extract_office_text(content)
    raise HTTPException(status_code=400, detail="Upload a TXT, PDF, DOCX, or PPTX file")


def _office_parts(archive: ZipFile) -> list[str]:
    """The parts that hold what the author wrote, in reading order.

    Everything else in the package is styles, fonts and theme colours, which
    contribute nothing but noise.
    """

    names = set(archive.namelist())
    if "word/document.xml" in names:
        return ["word/document.xml"]
    slides = [name for name in names if re.fullmatch(r"ppt/slides/slide\d+\.xml", name) is not None]
    # slide10 sorts before slide2 as a string, and a lesson read out of order
    # is worse than one read badly.
    return sorted(slides, key=lambda name: int(re.findall(r"\d+", name)[-1]))


#: Stands in for a line break the author typed, so it survives the whitespace
#: tidying that follows without being confused for XML indentation.
BREAK = "\x00"


def _paragraph_text(raw: str) -> list[str]:
    # A soft break inside a paragraph is still a line to the person who typed
    # it, and a tab is a column in a table of values.
    raw = re.sub(r"<(w|a):br\b[^>]*/?>", BREAK, raw)
    raw = re.sub(r"<(w|a):tab\b[^>]*/?>", "\t", raw)
    lines = []
    for block in re.split(r"</(?:w|a):p>", raw):
        text = unescape(re.sub(r"<[^>]+>", "", block))
        for line in text.split(BREAK):
            # Drop the newlines and runs of spaces the XML itself carries,
            # while leaving tabs alone.
            line = re.sub(r"[^\S\t]+", " ", line).strip()
            if line:
                lines.append(line)
    return lines


def _extract_office_text(content: bytes) -> str:
    """Read a DOCX or PPTX as lines, not as one long smear of words.

    The parse leans on line and paragraph boundaries to tell a heading from a
    sentence and one working step from the next. Flattening the document to a
    single line costs it all of that, so paragraphs come back as paragraphs.
    """

    try:
        with ZipFile(BytesIO(content)) as archive:
            parts = _office_parts(archive)
            if not parts:
                raise ValueError("no document part in the package")
            lines: list[str] = []
            for name in parts:
                raw = archive.read(name).decode("utf-8", errors="ignore")
                lines.extend(_paragraph_text(raw))
    except Exception as error:
        raise HTTPException(
            status_code=400,
            detail="Could not read Office document text",
        ) from error
    return "\n".join(lines).strip()


async def _thread_response(
    session: AsyncSession, thread: MessageThread, viewer_id: UUID
) -> MessageThreadResponse:
    title = "Conversation"
    recipient_id = None
    class_name = None
    teacher_id = None
    if thread.recipient_type == "student" and thread.student_id:
        student = await session.get(User, thread.student_id)
        title = _display_name(student) if student else "Student conversation"
        recipient_id = thread.student_id
        teacher_id = await _routing_teacher_id(session, thread.student_id)
        viewer = await session.get(User, viewer_id)
        if viewer is not None and viewer.role is UserRole.STUDENT and teacher_id is not None:
            teacher = await session.get(User, teacher_id)
            title = _display_name(teacher) if teacher else "Your teacher"
    elif thread.recipient_type == "class" and thread.class_id:
        school_class = await session.get(Class, thread.class_id)
        title = school_class.name if school_class else "Class conversation"
        class_name = school_class.name if school_class else None
        recipient_id = thread.class_id
        teacher_id = await session.scalar(
            select(TeacherClassAssignment.teacher_id)
            .join(User, User.id == TeacherClassAssignment.teacher_id)
            .where(
                TeacherClassAssignment.class_id == thread.class_id,
                TeacherClassAssignment.removed_at.is_(None),
                User.status == UserStatus.ACTIVE,
            )
            .order_by(TeacherClassAssignment.assigned_at, TeacherClassAssignment.id)
            .limit(1)
        )
    last_read_at = await session.scalar(
        select(MessageThreadRead.last_read_at).where(
            MessageThreadRead.thread_id == thread.id,
            MessageThreadRead.user_id == viewer_id,
        )
    )
    unread_count = await session.scalar(
        select(func.count(Message.id)).where(
            Message.thread_id == thread.id,
            Message.sender_id != viewer_id,
            Message.created_at > (last_read_at or datetime.min.replace(tzinfo=UTC)),
        )
    )
    return MessageThreadResponse(
        threadId=thread.id,
        recipientType=thread.recipient_type,
        recipientId=recipient_id,
        teacherId=teacher_id,
        title=title,
        latestPreview=thread.latest_preview,
        lastMessageAt=thread.last_message_at,
        className=class_name,
        unread=bool(unread_count),
        unreadCount=int(unread_count or 0),
    )


async def _routing_teacher_id(session: AsyncSession, student_id: UUID) -> UUID | None:
    return await session.scalar(
        select(TeacherClassAssignment.teacher_id)
        .join(
            StudentClassEnrollment,
            StudentClassEnrollment.class_id == TeacherClassAssignment.class_id,
        )
        .join(User, User.id == TeacherClassAssignment.teacher_id)
        .where(
            StudentClassEnrollment.student_id == student_id,
            TeacherClassAssignment.removed_at.is_(None),
            User.status == UserStatus.ACTIVE,
        )
        .order_by(TeacherClassAssignment.assigned_at, TeacherClassAssignment.id)
        .limit(1)
    )


async def _mark_thread_read(session: AsyncSession, thread_id: UUID, user_id: UUID) -> None:
    record = await session.scalar(
        select(MessageThreadRead).where(
            MessageThreadRead.thread_id == thread_id,
            MessageThreadRead.user_id == user_id,
        )
    )
    if record is None:
        session.add(
            MessageThreadRead(
                thread_id=thread_id,
                user_id=user_id,
                last_read_at=datetime.now(UTC),
            )
        )
    else:
        record.last_read_at = datetime.now(UTC)


async def _require_thread_access(
    session: AsyncSession, user_id: UUID, thread_id: UUID
) -> MessageThread:
    user = await session.get(User, user_id)
    thread = await session.get(MessageThread, thread_id)
    if thread is None:
        raise HTTPException(status_code=404, detail="Thread not found")
    if user is None or user.school_id != thread.school_id:
        raise HTTPException(status_code=403, detail="Thread is outside your school")
    allowed = await session.scalar(
        select(MessageThread.id).where(
            MessageThread.id == thread.id,
            _thread_access_clause(
                user,
                teacher_scope=await can_be_class_teacher(session, user)
                and not await holds_learning_support(session, user),
            ),
        )
    )
    if allowed is None:
        raise HTTPException(status_code=403, detail="Thread is not available to this account")
    return thread


async def _notify_thread_message(
    session: AsyncSession, thread: MessageThread, sender: User
) -> None:
    teachers = list(
        await session.scalars(
            select(User).where(
                User.school_id == thread.school_id,
                User.role == UserRole.TEACHER,
                User.status == UserStatus.ACTIVE,
                User.id != sender.id,
            )
        )
    )
    for teacher in teachers:
        if await session.scalar(
            select(MessageThread.id).where(
                MessageThread.id == thread.id, _thread_access_clause(teacher)
            )
        ):
            session.add(
                Notification(
                    recipient_id=teacher.id,
                    recipient_role=teacher.role.value,
                    type=NotificationType.TEACHER_REPLIED.value,
                    category=NotificationCategory.MESSAGES.value,
                    title="A new message",
                    description="You have a new message in Connect.",
                    navigates_to=f"/teacher/connect?thread={thread.id}",
                )
            )
    if thread.student_id and sender.role is UserRole.TEACHER:
        session.add(
            Notification(
                recipient_id=thread.student_id,
                recipient_role=UserRole.STUDENT.value,
                type=NotificationType.TEACHER_REPLIED.value,
                category=NotificationCategory.MESSAGES.value,
                title="Your teacher replied",
                description="Your teacher sent you a message.",
                navigates_to=f"/student/connect?thread={thread.id}",
            )
        )


async def _find_or_create_thread(
    session: AsyncSession,
    user: User,
    payload: SendMessageRequest,
) -> MessageThread:
    if user.role == UserRole.STUDENT:
        if payload.recipient_type != "student" or payload.recipient_id != user.id:
            raise HTTPException(status_code=403, detail="Students can message only in their thread")
    elif user.role == UserRole.PARENT_GUARDIAN:
        linked = await session.scalar(
            select(ParentLink.id).where(
                ParentLink.parent_id == user.id,
                ParentLink.student_id == payload.recipient_id,
            )
        )
        if payload.recipient_type != "student" or linked is None:
            raise HTTPException(status_code=403, detail="Student is not linked to this account")
    elif user.role == UserRole.TEACHER:
        if payload.recipient_type == "student":
            if not await can_access_student(session, user, payload.recipient_id):
                raise HTTPException(status_code=404, detail="Student not found")
        else:
            await require_class_access(session, user, payload.recipient_id)
    elif user.role not in {UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN}:
        raise HTTPException(status_code=403, detail="Messaging is not available to this account")
    query = select(MessageThread).where(
        MessageThread.school_id == user.school_id,
        MessageThread.recipient_type == payload.recipient_type,
    )
    if payload.recipient_type == "student":
        student = await session.get(User, payload.recipient_id)
        if (
            student is None
            or student.school_id != user.school_id
            or student.role != UserRole.STUDENT
        ):
            raise HTTPException(status_code=404, detail="Student not found")
        query = query.where(MessageThread.student_id == payload.recipient_id)
    else:
        school_class = await session.get(Class, payload.recipient_id)
        if school_class is None or school_class.school_id != user.school_id:
            raise HTTPException(status_code=404, detail="Class not found")
        query = query.where(MessageThread.class_id == payload.recipient_id)
    thread = await session.scalar(query)
    if thread is not None:
        return thread
    thread = MessageThread(
        school_id=user.school_id,
        recipient_type=payload.recipient_type,
        student_id=payload.recipient_id if payload.recipient_type == "student" else None,
        class_id=payload.recipient_id if payload.recipient_type == "class" else None,
        created_by_id=user.id,
        latest_preview=None,
        last_message_at=datetime.now(UTC),
    )
    session.add(thread)
    await session.flush()
    return thread


def _thread_access_clause(user: User, *, teacher_scope: bool = False):
    if user.role == UserRole.STUDENT:
        enrolled_classes = select(StudentClassEnrollment.class_id).where(
            StudentClassEnrollment.student_id == user.id
        )
        return or_(
            MessageThread.student_id == user.id,
            MessageThread.class_id.in_(enrolled_classes),
        )
    if user.role == UserRole.TEACHER or teacher_scope:
        assigned_classes = select(TeacherClassAssignment.class_id).where(
            TeacherClassAssignment.teacher_id == user.id,
            TeacherClassAssignment.removed_at.is_(None),
        )
        assigned_students = select(StudentClassEnrollment.student_id).where(
            StudentClassEnrollment.class_id.in_(assigned_classes)
        )
        allowed = [
            MessageThread.class_id.in_(assigned_classes),
            MessageThread.student_id.in_(assigned_students),
        ]
        if user.role == UserRole.TEACHER:
            allowed.append(MessageThread.created_by_id == user.id)
        return or_(*allowed)
    if user.role in {UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN}:
        return MessageThread.school_id == user.school_id
    if user.role == UserRole.PARENT_GUARDIAN:
        linked_students = select(ParentLink.student_id).where(ParentLink.parent_id == user.id)
        return MessageThread.student_id.in_(linked_students)
    return MessageThread.id.is_(None)
