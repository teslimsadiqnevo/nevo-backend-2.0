import hashlib
import json
import logging
import re
import secrets
from collections.abc import Sequence
from datetime import UTC, datetime, time, timedelta
from io import BytesIO
from time import perf_counter
from typing import Annotated, Literal, cast
from uuid import UUID, uuid4
from zipfile import ZIP_DEFLATED, ZipFile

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
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, JsonValue, model_validator
from sqlalchemy import delete, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.access import accessible_lessons
from nevo.api import me_responses
from nevo.api.ai_gateway import AiGatewayDependency
from nevo.api.auth import OptionalPrincipalDependency, PrincipalDependency
from nevo.api.casing import CAMEL_CONFIG
from nevo.api.consent import StudentLearningConsent
from nevo.api.dependencies import DatabaseSession
from nevo.api.frontend_unblockers import (
    MAX_LESSON_UPLOAD_BYTES,
    _extract_text,
    _source_type,
    _title_from_filename,
)
from nevo.api.learning_support import require_learning_support_if_admin
from nevo.api.lesson_contracts import (
    approved_calculation_support,
    calculation_for_delivery,
    checkpoint_payloads,
    depth_payloads,
    depth_reviewer_names,
    marking_key_version,
    mini_step_question_id,
    online_student_lesson,
    online_student_question,
    safety_reviewed_visual,
    student_activity,
    student_checkpoint_payloads,
    student_modalities,
    without_held_answers,
)
from nevo.api.product_common import (
    actor_user,
    require_approved_lessons,
    require_class_access,
    require_school_actor,
    require_student_access,
    require_teacher_console_actor,
)
from nevo.api.response_models import (
    AssignmentCreatedResponse,
    AssignmentResponse,
    AssignmentUpdatedResponse,
    BatchUploadResponse,
    CamelResponse,
    ConnectionResponse,
    LessonDetailResponse,
    LessonProgressResponse,
    LessonQuestionAttemptResponse,
    LessonSessionResponse,
    LessonSummaryResponse,
    OfflineDownloadResponse,
    OfflineManifestResponse,
    OfflinePackage,
    StudentDashboardResponse,
    StudentProfileResponse,
    TeacherDashboardResponse,
    UploadCancelledResponse,
    UploadConfirmedResponse,
    UploadCreatedResponse,
    UploadReasonCatalogueResponse,
    UploadRetryResponse,
    UploadStatusResponse,
    UploadStructureDocument,
    UploadStructureResponse,
)
from nevo.assignments.errors import AssignmentNotFoundError
from nevo.assignments.service import AssignmentService
from nevo.content_parsing import upload_eta
from nevo.content_parsing.activity import activity_for_delivery
from nevo.content_parsing.chunks import reading_chunks, reading_groups
from nevo.content_parsing.concept_names import readable_concept_name
from nevo.content_parsing.failures import (
    UploadReasonCode,
    failure_code,
    for_reply,
)
from nevo.content_parsing.modules import delivery_modules, no_modules_reason
from nevo.content_parsing.upload_cancel import NotCancellable, cancel_upload
from nevo.content_parsing.upload_reuse import (
    find_reusable_upload,
    record_reused_media,
    reuse_response,
    source_key,
)
from nevo.core.config import get_settings
from nevo.db.models.account import Class, School, StudentClassEnrollment, User
from nevo.db.models.attention_flag import AttentionFlag
from nevo.db.models.content import Lesson, LessonSegment
from nevo.db.models.frontend_support import Concept, LessonAssignment
from nevo.db.models.learner_profile import LearnerProfile
from nevo.db.models.product import (
    LessonModule,
    LessonProgress,
    LessonQuestionAttempt,
    OfflineDownload,
    PostLessonProcessing,
    StudentOnboardingGrant,
    UploadJob,
    UploadSourceBlob,
)
from nevo.db.models.signal_event import LessonSession, SignalEvent
from nevo.domain.accounts.age_bands import band_for_year_group, coerce_band
from nevo.domain.accounts.vocabulary import SsoProvider, UserRole
from nevo.domain.assignments.entities import AssignmentCreateRequest
from nevo.domain.content_parsing.entities import SourcePage
from nevo.domain.intelligence.vocabulary import (
    AssignmentStatus,
    LessonScope,
    LessonSourceType,
    UploadStage,
)
from nevo.domain.signal_events.vocabulary import LessonCompletionStatus, SignalEventType
from nevo.e2e_fixtures.errors import (
    E2eFixturesNoClassError,
    E2eFixturesNotAvailableError,
    E2eFixturesSeedMissingError,
)
from nevo.e2e_fixtures.service import E2eFixturesService
from nevo.intelligence.comprehension import (
    BreakControlRequest,
    BreakControlResponse,
    ComprehensionGate,
)
from nevo.intelligence.delivery_preferences import (
    LessonChoice,
    SegmentChoice,
    SegmentChoiceWrite,
    delivery_for_read,
    lesson_choices,
    opening_format,
    save_choice,
    segment_choice,
)
from nevo.intelligence.learner_scope import (
    is_individual,
    owned_lessons,
    owns_lesson,
)
from nevo.intelligence.learning_runtime import (
    apply_marked_attempt,
    ensure_onboarding,
    ensure_prerequisites,
)
from nevo.intelligence.session_delivery import delivery_snapshot
from nevo.learner_profiles.post_lesson_worker import enqueue_post_lesson
from nevo.learning_support.grants import holds_learning_support
from nevo.me.usage import UploadRefused, require_upload_allowed
from nevo.notifications.me_copy import COULD_NOT_PREPARE, with_contact_clause
from nevo.sso.service import SsoService

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1", tags=["learning product"])


def get_assignment_service(request: Request) -> AssignmentService:
    service = getattr(request.app.state, "assignment_service", None)
    if not isinstance(service, AssignmentService):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "service_unavailable",
                "message": "Assignments are temporarily unavailable.",
            },
        )
    return service


AssignmentServiceDependency = Annotated[AssignmentService, Depends(get_assignment_service)]


def get_e2e_fixtures_service(request: Request) -> E2eFixturesService:
    service = getattr(request.app.state, "e2e_fixtures_service", None)
    if not isinstance(service, E2eFixturesService):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "service_unavailable",
                "message": "E2E fixtures are temporarily unavailable.",
            },
        )
    return service


E2eFixturesServiceDependency = Annotated[E2eFixturesService, Depends(get_e2e_fixtures_service)]
CONSENT_WITHDRAWN_RESPONSE = {
    403: {
        "description": (
            "consent_pending or consent_required unless processing consent is confirmed; "
            "consent_withdrawn for explicit withdrawal. No learning write is accepted."
        )
    },
    503: {"description": "consent_service_unavailable: processing fails closed"},
}
#: S52. A lesson withdrawn from the child while open: the next open, save or
#: answer is refused with this instead of a bare 404.
LESSON_WITHDRAWN_RESPONSE = {
    410: {
        "description": (
            "lesson_withdrawn: the teacher cancelled this lesson for the child. "
            "detail.reason is the cancellation reason; detail.message is for the child."
        )
    },
}
LessonUpload = Annotated[UploadFile, File()]
BatchLessonUpload = Annotated[list[UploadFile], File()]
UploadScope = Annotated[str, Form(pattern="^(lesson|unit|term)$")]
#: Imported rather than restated, so the two upload routes cannot drift
#: apart on what a teacher is allowed to send.
MAX_UPLOAD_BYTES = MAX_LESSON_UPLOAD_BYTES
MAX_BATCH_UPLOAD_FILES = 20
UploadSubject = Annotated[str | None, Form(max_length=120)]
StudentFilter = Annotated[UUID | None, Query(alias="studentId")]
#: Defaults to mine for a teacher and school for an administrator.
LessonScopeFilter = Annotated[LessonScope | None, Query()]
ClassFilter = Annotated[UUID | None, Query(alias="classId")]


class AssignmentPatch(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    due_at: datetime | None = Field(default=None, alias="dueAt")
    available_from: datetime | None = Field(default=None, alias="availableFrom")
    status: AssignmentStatus | None = Field(default=None)


class AssignmentCreate(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    lesson_ids: list[UUID] = Field(alias="lessonIds", min_length=1, max_length=50)
    student_ids: list[UUID] = Field(
        default_factory=list,
        alias="studentIds",
        max_length=500,
    )
    class_id: UUID | None = Field(default=None, alias="classId")
    due_at: datetime | None = Field(default=None, alias="dueAt")
    available_from: datetime | None = Field(default=None, alias="availableFrom")
    note: str | None = Field(default=None, max_length=2_000)


class AssignmentCancelRequest(BaseModel):
    reason: Literal[
        "finished_with",
        "superseded",
        "duplicate",
        "housekeeping",
        "wrong_content",
        "wrong_class",
        "assigned_in_error",
    ]


class ProgressWrite(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    session_id: UUID = Field(alias="sessionId")
    assignment_id: UUID | None = Field(default=None, alias="assignmentId")
    #: Module ordinal is zero-based. segmentPosition is the zero-based index
    #: across the entire lesson, not within the module.
    module_position: int = Field(default=0, alias="modulePosition", ge=0)
    segment_position: int = Field(default=0, alias="segmentPosition", ge=0)
    #: How far into the after-lesson check the child got, when they left part
    #: way through one. A cursor like the two above, zero-based.
    #:
    #: Sent so a resumed check starts where it stopped. The attempts for the
    #: session are the record of what was answered; this is only the place in
    #: the list, which attempts cannot tell you because a skipped question
    #: leaves no attempt behind. Null when the child is not in a check.
    #: Ask B49.
    check_position: int | None = Field(default=None, alias="checkPosition", ge=0)
    status: LessonCompletionStatus
    #: Deprecated compatibility input. The server derives the actual state
    #: from the latest marked attempt for every problem.
    result_state: Literal["landed", "partly_landed", "nothing_landed", "not_attempted"] | None = (
        Field(default=None, alias="resultState")
    )


class LessonQuestionAttemptWrite(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    session_id: UUID = Field(alias="sessionId")
    question_id: str = Field(
        validation_alias=AliasChoices("problemId", "questionId", "question_id"),
        serialization_alias="problemId",
        min_length=1,
        max_length=160,
        description="The server-issued question/problem id. The server marks the answer.",
    )
    segment_id: UUID | None = Field(default=None, alias="segmentId")
    source: Literal["checkpoint", "assessment", "calculation"] = "checkpoint"
    answer: JsonValue
    client_attempt_id: UUID | None = Field(default=None, alias="clientAttemptId")
    response_time_ms: int | None = Field(
        default=None,
        alias="responseTimeMs",
        ge=0,
        le=3_600_000,
        description=(
            "Observed answer time in milliseconds. Missing or implausibly short "
            "timing cannot raise mastery."
        ),
    )
    hint_count: int = Field(default=0, alias="hintCount", ge=0, le=100)
    offline_marked: bool = Field(default=False, alias="offlineMarked")
    marking_key_version: str | None = Field(
        default=None, alias="markingKeyVersion", min_length=64, max_length=64
    )

    @model_validator(mode="after")
    def offline_sync_has_provenance(self):
        if self.offline_marked and (
            self.client_attempt_id is None or self.marking_key_version is None
        ):
            raise ValueError("Offline sync requires clientAttemptId and markingKeyVersion")
        return self


class ClassCodeConnectionRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    class_code: str | None = Field(default=None, alias="classCode", min_length=4, max_length=20)
    class_id: UUID | None = Field(default=None, alias="classId")
    school_code: str | None = Field(default=None, alias="schoolCode", min_length=2, max_length=50)

    @model_validator(mode="after")
    def identify_class(self) -> "ClassCodeConnectionRequest":
        if self.class_code or (self.class_id and self.school_code):
            return self
        raise ValueError("classCode or classId with schoolCode is required")


class UploadRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    #: The parser gives the lesson a better name than this.
    title: str = Field(default="Pasted text", min_length=1, max_length=255)
    filename: str = Field(default="pasted-text.txt", min_length=1, max_length=255)
    scope: str = Field(default="lesson", pattern="^(lesson|unit|term)$")
    source_type: LessonSourceType = Field(default=LessonSourceType.TEXT, alias="sourceType")
    source_text: str = Field(alias="sourceText", min_length=1)
    subject: str | None = Field(default=None, max_length=120)


class UploadStructureWrite(BaseModel):
    structure: UploadStructureDocument


class CommittedSegmentEdit(CamelResponse):
    id: UUID
    title: str | None = Field(default=None, max_length=255)


class CommittedModuleEdit(CamelResponse):
    id: UUID | None = None
    title: str = Field(min_length=1, max_length=255)
    segment_record_ids: list[UUID] = Field(min_length=1)
    recap: str | None = None
    preview: str | None = None


class CommittedLessonStructureWrite(CamelResponse):
    title: str = Field(min_length=1, max_length=255)
    segments: list[CommittedSegmentEdit] = Field(min_length=1)
    modules: list[CommittedModuleEdit] = Field(default_factory=list)


class CommittedLessonStructureResponse(CamelResponse):
    lesson_id: UUID
    title: str
    segments: list[CommittedSegmentEdit]
    modules: list[CommittedModuleEdit]


class CloudImportRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    source_type: Literal["google_drive", "onedrive"] = Field(alias="sourceType")
    file_id: str = Field(alias="fileId", min_length=1, max_length=500)
    drive_id: str | None = Field(default=None, alias="driveId", max_length=500)
    title: str | None = Field(default=None, max_length=255)
    scope: str = Field(default="lesson", pattern="^(lesson|unit|term)$")
    subject: str | None = Field(default=None, max_length=120)


class CloudImportProviderConfig(BaseModel):
    model_config = CAMEL_CONFIG

    source_type: Literal["google_drive", "onedrive"]
    configured: bool
    picker_ready: bool
    client_id: str | None = None
    reason: str | None = None


class CloudImportConfigResponse(BaseModel):
    model_config = CAMEL_CONFIG

    providers: list[CloudImportProviderConfig]


class CloudFileItemResponse(BaseModel):
    model_config = CAMEL_CONFIG

    file_id: str
    name: str
    content_type: str
    drive_id: str | None = None
    size_bytes: int | None = None
    modified_at: datetime | None = None


class CloudFileListResponse(BaseModel):
    model_config = CAMEL_CONFIG

    source_type: Literal["google_drive", "onedrive"]
    files: list[CloudFileItemResponse]
    #: S118: true when these are the teacher's own files, false for the
    #: school's connection.
    own_account: bool = False


class E2eWriteFixturesResponse(BaseModel):
    model_config = CAMEL_CONFIG

    student_id: UUID
    class_id: UUID
    assignment_id: UUID
    assignable_lesson_id: UUID
    review_lesson_id: UUID
    review_segment_id: UUID
    thread_id: UUID
    flag_id: UUID
    recommendation_id: UUID
    reset: bool = False


class RetryPagesRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    page_numbers: list[int] = Field(alias="pageNumbers", min_length=1, max_length=100)


async def _e2e_write_fixtures(
    *,
    principal: PrincipalDependency,
    session: DatabaseSession,
    e2e_fixtures: E2eFixturesServiceDependency,
    reset: bool,
) -> E2eWriteFixturesResponse:
    actor = await require_school_actor(
        session,
        principal,
        roles={UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN},
    )
    try:
        snapshot = await e2e_fixtures.write_fixtures(school_id=actor.school_id, reset=reset)
    except E2eFixturesNotAvailableError as exc:
        raise HTTPException(status_code=404, detail=exc.public_message) from exc
    except E2eFixturesNoClassError as exc:
        raise HTTPException(status_code=409, detail=exc.public_message) from exc
    except E2eFixturesSeedMissingError as exc:
        raise HTTPException(status_code=409, detail=exc.public_message) from exc
    return E2eWriteFixturesResponse(
        student_id=snapshot.student_id,
        class_id=snapshot.class_id,
        assignment_id=snapshot.assignment_id,
        assignable_lesson_id=snapshot.assignable_lesson_id,
        review_lesson_id=snapshot.review_lesson_id,
        review_segment_id=snapshot.review_segment_id,
        thread_id=snapshot.thread_id,
        flag_id=snapshot.flag_id,
        recommendation_id=snapshot.recommendation_id,
        reset=snapshot.reset,
    )


@router.get("/e2e/write-fixtures", response_model=E2eWriteFixturesResponse)
async def e2e_write_fixtures(
    principal: PrincipalDependency,
    session: DatabaseSession,
    e2e_fixtures: E2eFixturesServiceDependency,
) -> E2eWriteFixturesResponse:
    return await _e2e_write_fixtures(
        principal=principal, session=session, e2e_fixtures=e2e_fixtures, reset=False
    )


@router.post("/e2e/write-fixtures/reset", response_model=E2eWriteFixturesResponse)
async def reset_e2e_write_fixtures(
    principal: PrincipalDependency,
    session: DatabaseSession,
    e2e_fixtures: E2eFixturesServiceDependency,
) -> E2eWriteFixturesResponse:
    return await _e2e_write_fixtures(
        principal=principal, session=session, e2e_fixtures=e2e_fixtures, reset=True
    )


async def _class_names_by_lesson(
    session: DatabaseSession, lesson_ids: list[UUID]
) -> dict[UUID, list[str]]:
    """Which classes each lesson is assigned to, in one query for the page.

    One grouped query rather than one per lesson, deliberately. At ~280ms a
    round trip from the dyno to Frankfurt, a per-lesson lookup turns a
    four-lesson page into an extra second of waiting, and this route already
    learned that lesson once. T11.
    """
    if not lesson_ids:
        return {}
    rows = (
        await session.execute(
            select(LessonAssignment.lesson_id, Class.name)
            .join(Class, Class.id == LessonAssignment.class_id)
            .where(
                LessonAssignment.lesson_id.in_(lesson_ids),
                LessonAssignment.status != "cancelled",
            )
            .distinct()
        )
    ).all()
    found: dict[UUID, set[str]] = {}
    for lesson_id, name in rows:
        if name:
            found.setdefault(lesson_id, set()).add(name)
    return {lesson_id: sorted(names) for lesson_id, names in found.items()}


async def _unapproved_counts(session: DatabaseSession, lesson_ids: list[UUID]) -> dict[UUID, int]:
    """Sections a teacher has still not cleared, per lesson, in one query.

    The same count the assignment refusal reports. reviewSegmentCount counts
    what was ever flagged and never falls, so a lesson already read by seven
    children still said "Needs review" on its card.
    """

    if not lesson_ids:
        return {}
    rows = await session.execute(
        select(LessonSegment.lesson_id, func.count(LessonSegment.id))
        .where(
            LessonSegment.lesson_id.in_(lesson_ids),
            LessonSegment.needs_review.is_(True),
            LessonSegment.approved_at.is_(None),
        )
        .group_by(LessonSegment.lesson_id)
    )
    return {lesson_id: int(total) for lesson_id, total in rows}


def _lesson_summary(
    lesson: Lesson,
    *,
    assignment_count: int = 0,
    author_names: dict[UUID, str] | None = None,
    unapproved_segment_count: int = 0,
    review_complete: bool = False,
    can_assign: bool = False,
    class_names: list[str] | None = None,
) -> dict[str, object]:
    return {
        "id": str(lesson.id),
        "title": lesson.title,
        "description": lesson.description,
        "status": lesson.status.value,
        "sourceType": lesson.source_type.value,
        "segmentCount": lesson.segment_count,
        "reviewSegmentCount": lesson.review_segment_count,
        "subject": lesson.subject,
        "assignmentCount": assignment_count,
        # Which classes, not only how many. T11.
        "classNames": list(class_names or []),
        "reviewComplete": review_complete,
        "canAssign": can_assign,
        "estimatedMinutes": lesson.estimated_minutes,
        "createdById": str(lesson.created_by_user_id) if lesson.created_by_user_id else None,
        "createdByName": (author_names or {}).get(lesson.created_by_user_id),
        "unapprovedSegmentCount": unapproved_segment_count,
        "failureReason": for_reply(lesson.failure_reason, lesson.incident_id),
        "incidentId": lesson.incident_id,
        "createdAt": lesson.created_at,
    }


def _normalise_answer(value: JsonValue) -> object:
    if isinstance(value, str):
        return value.strip().casefold()
    if isinstance(value, list):
        return sorted((_normalise_answer(item) for item in value), key=repr)
    if isinstance(value, dict):
        return {key: _normalise_answer(item) for key, item in sorted(value.items())}
    return value


def _attempt_payload(item: LessonQuestionAttempt) -> dict[str, object]:
    return {
        "id": str(item.id),
        "lessonId": str(item.lesson_id),
        "sessionId": str(item.session_id),
        "questionId": item.question_id,
        "segmentId": str(item.segment_id) if item.segment_id else None,
        "source": item.source,
        "attemptNumber": item.attempt_number,
        "question": without_held_answers(item.question_snapshot),
        "answer": item.answer,
        "offlineMarked": item.offline_marked,
        "verificationStatus": "server_verified" if item.server_verified_at else "unverified",
        "correct": item.correct,
        "submittedAt": item.submitted_at,
    }


def _str_or_none(value: object) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text or None


def reviewed_answer(question: dict[str, object]) -> str | None:
    """The answer as the child would read it: the right option's label, else
    the key itself, else the first accepted answer (S88)."""

    key = question.get("answerKey", question.get("correctOption", question.get("answer")))
    for option in cast(list[object], question.get("options") or []):
        if isinstance(option, dict) and key is not None and option.get("value") == key:
            return _str_or_none(option.get("label")) or _str_or_none(key)
    if key not in (None, ""):
        return _str_or_none(key)
    accepted = question.get("acceptedAnswers")
    if isinstance(accepted, list) and accepted:
        return _str_or_none(accepted[0])
    return None


async def _attempt_payload_with_outcome(
    session: DatabaseSession, item: LessonQuestionAttempt
) -> dict[str, object]:
    payload = _attempt_payload(item)
    payload["resultState"] = await _derive_result_state(session, item.session_id)
    prompts, deadline = await _socratic_handoff(session, item)
    payload["handoffTo"] = "socratic_panel" if prompts else None
    payload["guidedPrompts"] = prompts
    # Never. The hand-off happens because the child was stuck on this step, so
    # sending them past it means we never learn whether the conversation
    # worked and the mastery estimate keeps carrying the miss. They go back to
    # the original check. Lydia, 20 November (T9).
    #
    # This read true in production until now: it was tied to the comprehension
    # gate, and with COMPREHENSION_GATE_ENABLED off every hand-off told the
    # player to advance - the opposite of what the field above has always
    # claimed. Note that the gate is still what *holds* a child at a missed
    # check; while it is off this field is the only signal the player gets.
    payload["advanceAfterHandoff"] = False
    payload["handoffAvailableAt"] = deadline
    from nevo.intelligence.comprehension import gate_for_position

    sitting = await session.get(LessonSession, item.session_id)
    if sitting:
        segment = await session.get(LessonSegment, item.segment_id) if item.segment_id else None
        reteaching = (
            (sitting.delivery_state or {}).get("reteaching", {}).get(str(item.segment_id), {})
            if item.segment_id
            else {}
        )
        payload["reteaching"] = (
            reteaching.get("response")
            if item.correct is False and reteaching.get("questionId") == item.question_id
            else None
        )
        gate = await gate_for_position(
            session,
            sitting,
            segment.sequence_order if segment else None,
            complete=segment is None,
        )
        payload["comprehensionGate"] = gate.model_dump(mode="json", by_alias=True)
    # S88: once nothing is left to guess - a right answer, or a finished
    # lesson's review - the check's own explanation and answer come back on
    # the reply, so they survive STRIP_STUDENT_ANSWERS. A wrong answer the
    # child can still retry gets neither.
    if item.correct is True or (sitting is not None and sitting.ended_at is not None):
        payload["explanation"] = _str_or_none(item.question_snapshot.get("explanation"))
        payload["reviewedAnswer"] = reviewed_answer(item.question_snapshot)
    payload["supportStatus"] = item.question_snapshot.get(
        "supportStatus",
        "supported" if item.hint_count or item.attempt_number > 1 else "independent",
    )
    return payload


async def _derive_result_state(
    session: DatabaseSession, session_id: UUID
) -> Literal["landed", "partly_landed", "nothing_landed", "not_attempted"]:
    """Judge a sitting from the latest server-marked answer per problem."""

    attempts = list(
        await session.scalars(
            select(LessonQuestionAttempt)
            .where(LessonQuestionAttempt.session_id == session_id)
            .order_by(
                LessonQuestionAttempt.question_id,
                LessonQuestionAttempt.attempt_number.desc(),
                LessonQuestionAttempt.submitted_at.desc(),
            )
        )
    )
    latest: dict[str, bool | None] = {}
    for attempt in attempts:
        latest.setdefault(attempt.question_id, attempt.correct)
    marked = [value for value in latest.values() if value is not None]
    if not marked:
        return "not_attempted"
    right = sum(value is True for value in marked)
    if right == len(marked):
        return "landed"
    if right == 0:
        return "nothing_landed"
    return "partly_landed"


async def _socratic_handoff(
    session: DatabaseSession, item: LessonQuestionAttempt
) -> tuple[list[dict[str, str]], datetime | None]:
    """Return the server-owned SCRUM-241 hand-off after three misses."""

    if item.source == "calculation":
        return [], None

    recent = list(
        await session.scalars(
            select(LessonQuestionAttempt)
            .where(
                LessonQuestionAttempt.session_id == item.session_id,
                LessonQuestionAttempt.question_id == item.question_id,
            )
            .order_by(LessonQuestionAttempt.attempt_number.desc())
            .limit(100)
        )
    )
    from nevo.intelligence.question_support import guidance_deadline

    student = await session.get(User, item.student_id)
    deadline = guidance_deadline(recent, student) if student else None
    if deadline is None or datetime.now(UTC) < deadline:
        return [], deadline
    if item.question_snapshot.get("guidedStepsReviewStatus") != "approved":
        return [], deadline
    guided = item.question_snapshot.get("guidedSteps") or []
    return [
        {
            "id": step["id"],
            "prompt": step["prompt"],
            "answerType": step["answerType"],
            "options": step.get("options") or [],
        }
        for step in guided
    ], deadline


def _tap_answer(step):
    count = step.get("tapCount")
    if count is None:
        value = step.get("answer")
        try:
            count = int(str(value).strip())
        except (TypeError, ValueError) as error:
            raise HTTPException(409, detail={"code": "calculation_step_unmarkable"}) from error
        if str(count) != str(value).strip():
            raise HTTPException(409, detail={"code": "calculation_step_unmarkable"})
    if not isinstance(count, int) or isinstance(count, bool) or count < 1:
        raise HTTPException(409, detail={"code": "calculation_step_unmarkable"})
    return count


async def _question_for_attempt(
    session: DatabaseSession,
    lesson: Lesson,
    payload: LessonQuestionAttemptWrite,
    presentation_seed: str = "lesson",
) -> tuple[dict[str, object], UUID | None]:
    if payload.source == "assessment":
        from nevo.api.lesson_review import approved_check_ids

        approved = await approved_check_ids(session, lesson.id)
        questions = checkpoint_payloads(
            await assessment_with_concepts(session, lesson),
            segment_key="lesson-assessment",
            presentation_seed=presentation_seed,
            reviewed_question_ids={
                question_id for owner_id, question_id in approved if owner_id == str(lesson.id)
            },
        )
        segment_id = None
    else:
        if payload.segment_id is None:
            raise HTTPException(status_code=422, detail="segmentId is required for a checkpoint")
        segment = await session.get(LessonSegment, payload.segment_id)
        if segment is None or segment.lesson_id != lesson.id:
            raise HTTPException(status_code=404, detail="Lesson question not found")
        if "safety_hold" in (segment.review_reasons or ()):
            raise HTTPException(status_code=404, detail="Lesson question not found")
        if payload.source == "calculation":
            variant = segment.calculation_variant or {}
            concept_id = segment.concept_id or variant.get("conceptId")
            questions = [
                {
                    "id": str(step.get("stepId")),
                    "prompt": str(step.get("prompt") or ""),
                    "answerKey": _tap_answer(step)
                    if step.get("input") == "tap"
                    else step.get("answer"),
                    "acceptedAnswers": []
                    if step.get("input") == "tap"
                    else step.get("acceptedAnswers") or step.get("accepted") or [],
                    "options": step.get("options") or [],
                    "hint": step.get("hint"),
                    "conceptId": str(concept_id) if concept_id else None,
                    "answerType": "numeric"
                    if step.get("input") == "tap" or isinstance(step.get("answer"), int | float)
                    else "expression"
                    if any(symbol in str(step.get("answer") or "") for symbol in "+-*/=×÷")
                    else "text",
                    "textDensity": 0.1,
                    "calculationComplete": False,
                }
                for step in variant.get("steps", [])
            ]
            for step in variant.get("steps", []):
                if not approved_calculation_support(step):
                    continue
                for mini in step.get("miniSteps", []):
                    if not isinstance(mini, dict) or mini.get("answer") is None:
                        continue
                    answer = mini.get("answer")
                    questions.append(
                        {
                            "id": mini_step_question_id(
                                segment.id, step.get("stepId"), mini.get("id")
                            ),
                            "prompt": mini.get("prompt"),
                            "answerKey": answer,
                            "acceptedAnswers": mini.get("acceptedAnswers") or [],
                            "options": mini.get("options") or [],
                            "hint": None,
                            "conceptId": None,
                            "answerType": "numeric"
                            if mini.get("input") in {"tap", "number"}
                            else "single_choice"
                            if mini.get("input") == "choice"
                            else "expression"
                            if any(symbol in str(answer) for symbol in "+-*/=×÷")
                            else "text",
                            "textDensity": 0.1,
                            "calculationComplete": False,
                            "isMiniStep": True,
                            "supported": True,
                            "supportStatus": "supported",
                        }
                    )
            questions.append(
                {
                    "id": str(segment.id),
                    "prompt": variant.get("expression")
                    or segment.title
                    or "Complete the calculation.",
                    "answerKey": variant.get("answer"),
                    "conceptId": str(concept_id) if concept_id else None,
                    "answerType": "expression"
                    if any(symbol in str(variant.get("answer") or "") for symbol in "+-*/=×÷")
                    else "text",
                    "textDensity": 0.1,
                    "calculationComplete": True,
                }
            )
        else:
            from nevo.api.lesson_review import approved_check_ids

            approved = await approved_check_ids(session, lesson.id)
            questions = checkpoint_payloads(
                segment.comprehension_checkpoints,
                segment_key=segment.segment_key,
                concept_id=segment.concept_id,
                presentation_seed=presentation_seed,
                reviewed_question_ids={
                    question_id
                    for approved_segment_id, question_id in approved
                    if approved_segment_id == str(segment.id)
                },
            )
        segment_id = segment.id
    question = next(
        (item for item in questions if str(item.get("id")) == payload.question_id),
        None,
    )
    if question is None:
        raise HTTPException(status_code=404, detail="Lesson question not found")
    if payload.source in {"assessment", "checkpoint"} and question.get("authoredBy") != "person":
        from nevo.api.lesson_review import approved_check_ids

        reviewed = await approved_check_ids(session, lesson.id)
        owner_id = str(lesson.id if payload.source == "assessment" else segment_id)
        if (owner_id, str(question["id"])) not in reviewed:
            raise HTTPException(409, detail={"code": "lesson_content_requires_review"})
    if not question.get("conceptId"):
        concepts = list(
            await session.scalars(
                select(Concept).where(
                    Concept.school_id == lesson.school_id,
                    Concept.lesson_id == lesson.id,
                )
            )
        )
        named = next(
            (
                item
                for item in concepts
                if item.name.casefold() == str(question.get("conceptName", "")).casefold()
            ),
            None,
        )
        bound = named or (concepts[0] if len(concepts) == 1 else None)
        if bound is not None:
            question = {
                **question,
                "conceptId": str(bound.id),
                "conceptName": readable_concept_name(bound.name),
            }
    return question, segment_id


async def assessment_with_concepts(
    session: AsyncSession, lesson: Lesson
) -> list[dict[str, object]]:
    """S131: each end-check question names the idea it tests.

    The model writes an end-check question's conceptName itself and leaves
    conceptId empty, so a lesson of four ideas listed eight. A question that
    came from a section takes that section's concept, by id and by name, so
    the end check and the quick checks name the same ideas.
    """

    questions = list(lesson.assessment or [])
    if not any(item.get("sourceSegmentId") for item in questions):
        return questions
    rows = (
        await session.execute(
            select(LessonSegment.id, Concept.id, Concept.name)
            .join(Concept, Concept.id == LessonSegment.concept_id)
            .where(LessonSegment.lesson_id == lesson.id)
        )
    ).all()
    by_segment = {str(segment_id): (concept_id, name) for segment_id, concept_id, name in rows}
    bound = []
    for item in questions:
        concept = by_segment.get(str(item.get("sourceSegmentId")))
        if concept is None:
            bound.append(item)
            continue
        concept_id, name = concept
        bound.append(
            {**item, "conceptId": str(concept_id), "conceptName": readable_concept_name(name)}
        )
    return bound


async def _classes_for_lesson(session: DatabaseSession, lesson_id: UUID) -> list[dict[str, object]]:
    """Every class this lesson reached, with how many children hold it.

    One query. The screen shows all of them rather than one, and the only
    other way to build it was a request per class across the teacher's own
    list, filtered to those with somebody assigned.
    """

    rows = await session.execute(
        select(
            Class.id,
            Class.name,
            Class.year_group,
            func.count(func.distinct(LessonAssignment.student_id)),
        )
        .join(Class, Class.id == LessonAssignment.class_id)
        .where(
            LessonAssignment.lesson_id == lesson_id,
            LessonAssignment.status != "cancelled",
        )
        .group_by(Class.id, Class.name, Class.year_group)
        .order_by(Class.name)
    )
    return [
        {
            "id": str(class_id),
            "name": name,
            "yearGroup": year_group,
            "studentCount": int(student_count or 0),
        }
        for class_id, name, year_group, student_count in rows
    ]


async def _lesson_for_actor(
    lesson_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> tuple[User, Lesson]:
    actor = await actor_user(session, principal)
    lesson = await session.get(Lesson, lesson_id)
    if lesson is None:
        raise HTTPException(status_code=404, detail="Lesson not found")
    if actor.role == UserRole.STUDENT:
        if is_individual(actor):
            # /me: a learner's lesson is one they uploaded, never one assigned.
            if not owns_lesson(actor, lesson):
                raise HTTPException(status_code=404, detail="Lesson not found")
            if lesson.status == "failed":
                raise HTTPException(
                    409,
                    detail={"code": "lesson_preparation_failed", "message": COULD_NOT_PREPARE},
                )
        else:
            assignment = await session.scalar(
                select(LessonAssignment.id).where(
                    LessonAssignment.student_id == actor.id,
                    LessonAssignment.lesson_id == lesson.id,
                    LessonAssignment.status != "cancelled",
                    or_(
                        LessonAssignment.available_from.is_(None),
                        LessonAssignment.available_from <= datetime.now(UTC),
                    ),
                )
            )
            if assignment is None:
                from nevo.api.product_common import lesson_withdrawal, lesson_withdrawn_error

                if reason := await lesson_withdrawal(session, actor.id, lesson.id):
                    raise lesson_withdrawn_error(reason)
                raise HTTPException(status_code=404, detail="Lesson not found")
        if lesson.status == "failed":
            raise HTTPException(
                409,
                detail={
                    "code": "lesson_content_requires_review",
                    "message": "This lesson needs your teacher's review before it can be opened.",
                },
            )
        from nevo.intelligence.learning_runtime import ONBOARDING_MODULES, onboarding_modules

        if not set(ONBOARDING_MODULES).issubset(onboarding_modules(actor.baseline_profile or {})):
            actor.baseline_profile = {
                **(actor.baseline_profile or {}),
                "onboarding_return_lesson_id": str(lesson_id),
            }
            await session.commit()
        await ensure_onboarding(session, actor)
    elif actor.school_id != lesson.school_id:
        raise HTTPException(status_code=404, detail="Lesson not found")
    return actor, lesson


@router.get("/lessons", response_model=list[LessonSummaryResponse])
async def lessons(
    principal: PrincipalDependency,
    session: DatabaseSession,
    scope: LessonScopeFilter = None,
) -> list[dict[str, object]]:
    if principal.account_type == "individual":
        return await _individual_lessons(session, principal)
    actor = await require_school_actor(session, principal)
    rows = await accessible_lessons(session, actor, scope=scope)
    counts = dict(
        (
            await session.execute(
                select(LessonAssignment.lesson_id, func.count(LessonAssignment.id))
                .where(
                    LessonAssignment.lesson_id.in_([item.id for item in rows]),
                    LessonAssignment.status != "cancelled",
                )
                .group_by(LessonAssignment.lesson_id)
            )
        ).all()
    )
    authors = await _author_names(session, rows)
    class_names = await _class_names_by_lesson(session, [item.id for item in rows])
    outstanding = await _unapproved_counts(session, [item.id for item in rows])
    from nevo.api.lesson_review import review_complete_map

    # One answer, not two. This asked a second time with checks excluded so
    # that can_assign could be true while the questions were unreviewed,
    # which is the half-delivered lesson Lydia ruled against on 7 November.
    review_complete = await review_complete_map(session, [item.id for item in rows])
    assignable = review_complete
    return [
        _lesson_summary(
            item,
            assignment_count=int(counts.get(item.id, 0)),
            author_names=authors,
            unapproved_segment_count=outstanding.get(item.id, 0),
            class_names=class_names.get(item.id, []),
            review_complete=review_complete.get(item.id, False),
            can_assign=assignable.get(item.id, False) and outstanding.get(item.id, 0) == 0,
        )
        for item in rows
    ]


#: The school-shaped keys an individual's lesson list leaves out: who it is
#: assigned to, whether a teacher may assign it, a teacher's review state and
#: who wrote it (always the learner). Omitted, not empty or zero.
INDIVIDUAL_LESSON_OMITS = frozenset(
    {
        "assignment_count",
        "class_names",
        "can_assign",
        "review_complete",
        "review_segment_count",
        "unapproved_segment_count",
        "created_by_id",
        "created_by_name",
    }
)


async def _individual_lessons(session: DatabaseSession, principal) -> JSONResponse:
    """GET /lessons for a /me learner: the lessons they uploaded themselves."""

    actor = await actor_user(session, principal)
    rows = (
        await session.scalars(
            select(Lesson).where(owned_lessons(actor)).order_by(Lesson.created_at.desc())
        )
    ).all()
    # The learner's own progress on each, in one read (ME-K18, Lydia's M22):
    # not_started, in_progress or completed, and when it was finished.
    progress = (
        {
            lesson_id: (state, completed_at, position)
            for lesson_id, state, completed_at, position in (
                await session.execute(
                    select(
                        LessonProgress.lesson_id,
                        LessonProgress.status,
                        LessonProgress.completed_at,
                        LessonProgress.segment_position,
                    ).where(
                        LessonProgress.student_id == actor.id,
                        LessonProgress.lesson_id.in_([item.id for item in rows]),
                    )
                )
            ).all()
        }
        if rows
        else {}
    )
    summaries = []
    for item in rows:
        summary = _lesson_summary(item)
        if summary.get("failureReason") or item.status == "failed":
            # The teacher-facing reason assumes a teacher; a learner reads Lydia's.
            summary["failureReason"] = COULD_NOT_PREPARE
        body = LessonSummaryResponse.model_validate(summary).model_dump(
            mode="json", by_alias=True, exclude=INDIVIDUAL_LESSON_OMITS
        )
        state, completed_at, position = progress.get(item.id, (None, None, None))
        # The values the dashboard's recentProgress already sends.
        body["progress"] = {
            "status": state or "not_started",
            "completedAt": completed_at.isoformat() if completed_at else None,
            # ME-K34: how far through, zero-based, only while in progress.
            "segmentPosition": position if state == "in_progress" else None,
        }
        summaries.append(body)
    return JSONResponse(summaries)


async def _author_names(session: DatabaseSession, lessons: list[Lesson]) -> dict[UUID, str]:
    """One query for every author, rather than one per lesson."""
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
    "/lessons/{lesson_id}",
    response_model=LessonDetailResponse,
    responses=CONSENT_WITHDRAWN_RESPONSE,
)
async def lesson_detail(
    lesson_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    consent: StudentLearningConsent = None,
) -> dict[str, object]:
    actor, lesson = await _lesson_for_actor(lesson_id, principal, session)
    # A child's device has no use for a teacher's review state, and sending it
    # anywhere it is not needed is how it ends up rendered somewhere it should
    # not be. One route serves both, so it is omitted rather than removed.
    for_teacher = actor.role is not UserRole.STUDENT
    from nevo.intelligence.session_delivery import lesson_delivery_config

    reading_config = (
        await lesson_delivery_config(session, actor, lesson_id) if not for_teacher else {}
    )
    segments = (
        await session.scalars(
            select(LessonSegment)
            .where(LessonSegment.lesson_id == lesson.id)
            .order_by(LessonSegment.sequence_order)
        )
    ).all()
    if not for_teacher:
        segments = [item for item in segments if "safety_hold" not in (item.review_reasons or ())]
    modules = (
        await session.scalars(
            select(LessonModule)
            .where(LessonModule.lesson_id == lesson.id)
            .order_by(LessonModule.sequence_order)
        )
    ).all()
    assignment_count = await session.scalar(
        select(func.count(LessonAssignment.id)).where(
            LessonAssignment.lesson_id == lesson.id,
            LessonAssignment.status != "cancelled",
        )
    )
    modules = delivery_modules(lesson.id, segments, modules)
    reviewer_names = (
        await depth_reviewer_names(session, segments, lesson.school_id) if for_teacher else {}
    )
    sitting = (
        None
        if for_teacher
        else await session.scalar(
            select(LessonSession)
            .where(
                LessonSession.student_id == actor.id,
                LessonSession.lesson_id == lesson_id,
                LessonSession.completion_status == LessonCompletionStatus.IN_PROGRESS,
                LessonSession.ended_at.is_(None),
            )
            .order_by(LessonSession.started_at.desc())
            .limit(1)
        )
    )
    recommendations = (sitting.delivery_state or {}).get("recommendations", {}) if sitting else {}
    from nevo.intelligence.format_memory import opening_source

    opening = None if for_teacher else await opening_source(session, actor, sitting)
    from nevo.api.lesson_review import approved_check_ids, approved_level_ids

    reviewed_checks = await approved_check_ids(session, lesson.id)
    reviewed_levels = await approved_level_ids(session, lesson.id) if not for_teacher else set()
    from nevo.api.lesson_review import _review_result

    review_state = await _review_result(session, lesson) if for_teacher else None
    outstanding = (await _unapproved_counts(session, [lesson.id])).get(lesson.id, 0)
    result = {
        **_lesson_summary(
            lesson,
            assignment_count=int(assignment_count or 0),
            review_complete=review_state.review_complete if review_state else False,
            can_assign=bool(review_state and review_state.ready_to_assign and outstanding == 0),
            unapproved_segment_count=outstanding,
        ),
        "classes": await _classes_for_lesson(session, lesson.id),
        "confirmationSummary": lesson.confirmation_summary,
        "recap": lesson.recap,
        "assessment": (
            checkpoint_payloads(
                await assessment_with_concepts(session, lesson),
                segment_key="lesson-assessment",
                presentation_seed=str(actor.id),
            )
            if for_teacher
            else student_checkpoint_payloads(
                await assessment_with_concepts(session, lesson),
                segment_key="lesson-assessment",
                presentation_seed=str(actor.id),
                reviewed_question_ids={
                    qid for sid, qid in reviewed_checks if sid == str(lesson.id)
                },
                reviewed_level_ids={qid for sid, qid in reviewed_levels if sid == str(lesson.id)},
            )
        ),
        "segments": [
            {
                "id": str(item.id),
                "segmentKey": item.segment_key,
                "sequenceOrder": item.sequence_order,
                "contentType": item.content_type.value,
                "title": item.title,
                "body": item.body,
                "readingChunks": item.reading_chunks or reading_chunks(item.segment_key, item.body),
                "readingGroups": reading_groups(
                    item.reading_chunks or reading_chunks(item.segment_key, item.body),
                    reading_config,
                ),
                "availableModalities": item.available_modalities
                if for_teacher
                else student_modalities(item),
                "availableFormats": student_modalities(item),
                "primaryModality": segment_choice(sitting, item).get("modality")
                or opening_format(opening, item),
                "deliveryPreference": segment_choice(sitting, item) or None,
                "recommendedFormat": recommendations.get(str(item.id))
                if recommendations.get(str(item.id)) in student_modalities(item)
                else None,
                "comprehensionCheckpoints": (
                    checkpoint_payloads(
                        item.comprehension_checkpoints,
                        segment_key=item.segment_key,
                        presentation_seed=str(actor.id),
                        question_offset=item.sequence_order - 1,
                        include_pending_guidance=True,
                        reviewed_question_ids={
                            qid for sid, qid in reviewed_checks if sid == str(item.id)
                        },
                    )
                    if for_teacher
                    else student_checkpoint_payloads(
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
                ),
                "textVariant": item.text_variant,
                "visualVariant": item.visual_variant
                if for_teacher
                else (
                    safety_reviewed_visual(item.visual_variant)
                    if "visual" in student_modalities(item)
                    else None
                ),
                "audioVariant": item.audio_variant,
                "interactiveVariant": activity_for_delivery(item.interactive_variant, item.body)
                if for_teacher
                else student_activity(item),
                **(
                    {"classPractical": (item.interactive_variant or {}).get("classPractical")}
                    if for_teacher
                    else {}
                ),
                **(
                    {
                        "activityAvailability": {
                            "reachableByStudents": False,
                            "reason": "safety_instruction_not_rendered",
                        }
                    }
                    if for_teacher
                    and isinstance(item.interactive_variant, dict)
                    and item.interactive_variant.get("steps")
                    and activity_for_delivery(item.interactive_variant, item.body).get("safety")
                    and student_activity(item) is None
                    else {}
                ),
                "calculationVariant": calculation_for_delivery(
                    item.calculation_variant, for_teacher=for_teacher, segment_id=item.id
                ),
                "depthVariants": depth_payloads(
                    item.depth_variants,
                    item.text_variant,
                    for_student=not for_teacher,
                    reviewer_names=reviewer_names,
                ),
                **(
                    {
                        "needsReview": item.needs_review,
                        "reviewReasons": item.review_reasons,
                        "approved": item.approved_at is not None,
                        "approvedAt": item.approved_at,
                    }
                    if for_teacher
                    else {}
                ),
                "estimatedMinutes": item.estimated_minutes,
            }
            for item in segments
        ],
        "modules": [
            {
                "id": str(item.id),
                "title": item.title,
                "recap": item.recap,
                "preview": item.preview,
                "sequenceOrder": item.sequence_order,
                "segmentIds": item.segment_ids,
                "segmentRecordIds": [
                    str(segment.id)
                    for key in item.segment_ids
                    for segment in segments
                    if key in {segment.segment_key, str(segment.id)}
                ],
            }
            for item in modules
        ],
    }

    if not for_teacher:
        validated = LessonDetailResponse.model_validate(result)
        body = online_student_lesson(validated.model_dump(mode="json", by_alias=True))
        if is_individual(actor):
            await _with_safety_passages(session, lesson.id, segments, body)
        return JSONResponse(body)
    return result


async def _with_safety_passages(
    session: DatabaseSession, lesson_id: UUID, segments, body: dict[str, object]
) -> None:
    """For a /me learner's own lesson: name what the safety check did (ruling A).

    Added after the response model, which would otherwise strip fields it
    does not declare. Flagged passages are released and named; hard-refused
    ones are named with Lydia's message where one exists. A school-shaped
    key the learner has no use for (classes) is left out, not sent empty.
    """

    from nevo.db.models.content import ContentParseRun

    body.pop("classes", None)
    notes = await session.scalar(
        select(ContentParseRun.review_notes)
        .where(ContentParseRun.lesson_id == lesson_id)
        .order_by(ContentParseRun.created_at.desc())
        .limit(1)
    )
    flagged, refused = [], []
    for note in notes or []:
        if not isinstance(note, dict):
            continue
        pages = [item for item in note.get("pageNumbers") or [] if isinstance(item, int)]
        if note.get("code") == "lesson_text_flagged_released":
            flagged.append({"pages": pages, "category": note.get("reasonCategory")})
        elif note.get("code") == "lesson_text_refused_hard":
            refused.append(
                {
                    "pages": pages,
                    "category": note.get("reasonCategory"),
                    **(
                        {"message": with_contact_clause(str(note["message"]))}
                        if note.get("message")
                        else {}
                    ),
                }
            )
    if flagged:
        body["flaggedPassages"] = flagged
    if refused:
        body["refusedPassages"] = refused
    marked = {str(item.id) for item in segments if "safety_flagged" in (item.review_reasons or ())}
    for segment in body.get("segments") or []:
        if isinstance(segment, dict) and segment.get("id") in marked:
            segment["safetyFlagged"] = True
    held = await _held_sections(session, lesson_id, notes or [])
    if held:
        body["heldSections"] = held


async def _held_sections(
    session: DatabaseSession, lesson_id: UUID, notes: Sequence[object]
) -> list[dict[str, object]]:
    """Where each section held for safety was, for the player to mark (ME-K27).

    A held section never reaches a learner, so it has no entry in segments to
    carry a flag. Instead: the visible section it came after (null at the
    start), and Lydia's message where her ruling has one (self-harm, M27).
    Without a message the app shows her general "held for safety review"
    line. The parser holds one chunk per refusal note, in order, so the n-th
    held run is the n-th note; if the two counts ever disagree, no message is
    attached rather than a wrong one.
    """

    rows = (
        await session.execute(
            select(LessonSegment.id, LessonSegment.review_reasons)
            .where(LessonSegment.lesson_id == lesson_id)
            .order_by(LessonSegment.sequence_order)
        )
    ).all()
    runs: list[UUID | None] = []
    previous: UUID | None = None
    in_run = False
    for segment_id, reasons in rows:
        if "safety_hold" in (reasons or ()):
            if not in_run:
                runs.append(previous)
                in_run = True
        else:
            previous, in_run = segment_id, False
    holds = [
        note
        for note in notes
        if isinstance(note, dict)
        and note.get("code") in {"lesson_text_refused_hard", "lesson_text_blocked_by_safety"}
    ]
    messages = (
        [
            with_contact_clause(note.get("message"))
            if note.get("code") == "lesson_text_refused_hard"
            else None
            for note in holds
        ]
        if len(holds) == len(runs)
        else [None] * len(runs)
    )
    return [
        {
            "afterSegmentId": str(after) if after else None,
            **({"message": message} if message else {}),
        }
        for after, message in zip(runs, messages, strict=True)
    ]


@router.put(
    "/lessons/{lesson_id}/structure",
    response_model=CommittedLessonStructureResponse,
    responses={409: {"description": "lesson_structure_in_use"}},
)
async def edit_committed_lesson_structure(
    lesson_id: UUID,
    payload: CommittedLessonStructureWrite,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> CommittedLessonStructureResponse:
    actor = await require_school_actor(
        session, principal, roles={UserRole.TEACHER, UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN}
    )
    lesson = await session.get(Lesson, lesson_id, with_for_update=True)
    if lesson is None or lesson.school_id != actor.school_id:
        raise HTTPException(404, detail={"code": "lesson_not_found"})
    if not payload.title.strip() or any(not item.title.strip() for item in payload.modules):
        raise HTTPException(422, detail={"code": "structure_title_required"})
    segments = list(
        await session.scalars(
            select(LessonSegment)
            .where(LessonSegment.lesson_id == lesson_id)
            .order_by(LessonSegment.sequence_order)
            .with_for_update()
        )
    )
    modules = list(
        await session.scalars(
            select(LessonModule)
            .where(LessonModule.lesson_id == lesson_id)
            .order_by(LessonModule.sequence_order)
            .with_for_update()
        )
    )
    by_segment = {item.id: item for item in segments}
    requested = [item.id for item in payload.segments]
    if len(requested) != len(by_segment) or set(requested) != set(by_segment):
        raise HTTPException(422, detail={"code": "structure_segments_mismatch"})
    known_modules = {item.id: item for item in modules}
    module_ids = [item.id for item in payload.modules if item.id is not None]
    if len(module_ids) != len(set(module_ids)) or not set(module_ids).issubset(known_modules):
        raise HTTPException(422, detail={"code": "structure_modules_mismatch"})
    ordered = [sid for module in payload.modules for sid in module.segment_record_ids]
    if payload.modules and (len(ordered) != len(requested) or set(ordered) != set(requested)):
        raise HTTPException(422, detail={"code": "structure_module_segments_mismatch"})
    if not payload.modules:
        ordered = requested
    current_membership = {item.id: item.module_id for item in segments}
    desired_membership = {
        sid: module.id for module in payload.modules for sid in module.segment_record_ids
    }
    structural_change = (
        ordered != [item.id for item in segments]
        or set(module_ids) != set(known_modules)
        or any(current_membership[sid] != desired_membership.get(sid) for sid in requested)
        or [item.id for item in modules] != module_ids
    )
    if structural_change and await session.scalar(
        select(LessonAssignment.id)
        .where(
            LessonAssignment.lesson_id == lesson_id,
            LessonAssignment.status != "cancelled",
        )
        .limit(1)
    ):
        raise HTTPException(409, detail={"code": "lesson_structure_in_use"})
    lesson.title = payload.title.strip()
    for item in payload.segments:
        by_segment[item.id].title = item.title.strip() if item.title else None
    if structural_change:
        segment_offset = max((item.sequence_order for item in segments), default=0) + len(segments)
        for index, sid in enumerate(ordered, 1):
            by_segment[sid].sequence_order = segment_offset + index
            by_segment[sid].module_id = None
        module_offset = max((item.sequence_order for item in modules), default=0) + len(modules)
        for index, module in enumerate(modules, 1):
            module.sequence_order = module_offset + index
        await session.flush()
        for module in modules:
            if module.id not in module_ids:
                await session.delete(module)
        await session.flush()
        for index, item in enumerate(payload.modules, 1):
            module = known_modules.get(item.id)
            if module is None:
                module = LessonModule(
                    id=uuid4(), lesson_id=lesson_id, title=item.title, sequence_order=index
                )
                session.add(module)
            module.sequence_order = index
            module.title = item.title.strip()
            module.recap = item.recap
            module.preview = item.preview
            module.segment_ids = [by_segment[sid].segment_key for sid in item.segment_record_ids]
            for sid in item.segment_record_ids:
                by_segment[sid].module_id = module.id
        for index, sid in enumerate(ordered, 1):
            by_segment[sid].sequence_order = index
    for item in payload.modules:
        module = known_modules.get(item.id)
        if module is not None:
            module.title = item.title.strip()
            module.recap = item.recap
            module.preview = item.preview
    await session.commit()
    saved_modules = list(
        await session.scalars(
            select(LessonModule)
            .where(LessonModule.lesson_id == lesson_id)
            .order_by(LessonModule.sequence_order)
        )
    )
    return CommittedLessonStructureResponse(
        lessonId=lesson_id,
        title=lesson.title,
        segments=[CommittedSegmentEdit(id=sid, title=by_segment[sid].title) for sid in ordered],
        modules=[
            CommittedModuleEdit(
                id=module.id,
                title=module.title,
                recap=module.recap,
                preview=module.preview,
                segmentRecordIds=[
                    by_segment[sid].id for sid in ordered if by_segment[sid].module_id == module.id
                ],
            )
            for module in saved_modules
        ],
    )


def _assignment_response(record) -> dict[str, object]:
    return {
        "id": str(record.id),
        "lesson": record.lesson,
        "studentId": str(record.student_id),
        "classId": str(record.class_id) if record.class_id else None,
        "status": record.status,
        "dueAt": record.due_at,
        "availableFrom": record.available_from,
        "note": record.note,
        "cancellationReason": record.cancellation_reason,
        "recallWithdrawn": record.recall_withdrawn,
        "assignedById": str(record.assigned_by_id) if record.assigned_by_id else None,
        "assignedByName": record.assigned_by_name,
        "assignedAt": record.assigned_at,
    }


@router.get("/assignments", response_model=list[AssignmentResponse])
async def assignments(
    principal: PrincipalDependency,
    session: DatabaseSession,
    assignment_service: AssignmentServiceDependency,
    student_id: StudentFilter = None,
    class_id: ClassFilter = None,
) -> list[dict[str, object]]:
    actor = await require_school_actor(session, principal)
    if actor.role == UserRole.STUDENT:
        records = await assignment_service.list_for_student(actor.id)
    else:
        if student_id:
            await require_student_access(session, principal, student_id)
        if class_id:
            await require_class_access(session, actor, class_id)
        records = await assignment_service.list_for_school(
            actor.school_id, student_id=student_id, class_id=class_id
        )
    return [_assignment_response(record) for record in records]


@router.get("/uploads/import-config", response_model=CloudImportConfigResponse)
async def cloud_import_config(
    principal: PrincipalDependency,
    session: DatabaseSession,
    request: Request,
) -> CloudImportConfigResponse:
    """Describe provider setup without pretending a browser picker exists."""
    actor = await require_school_actor(
        session,
        principal,
        roles={UserRole.TEACHER, UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN},
    )
    sso = getattr(request.app.state, "sso_service", None)
    if not isinstance(sso, SsoService):
        # Not reachable once the app has started normally (main.py always
        # wires app.state.sso_service); kept as a defensive fallback.
        return CloudImportConfigResponse(
            providers=[
                CloudImportProviderConfig(
                    source_type=source_type,
                    configured=False,
                    picker_ready=False,
                    client_id=None,
                    reason="This provider is not connected for the school",
                )
                for source_type in ("google_drive", "onedrive")
            ]
        )
    statuses = await sso.import_config(school_id=actor.school_id)
    source_type_by_provider = {
        SsoProvider.GOOGLE: "google_drive",
        SsoProvider.MICROSOFT: "onedrive",
    }
    return CloudImportConfigResponse(
        providers=[
            CloudImportProviderConfig(
                source_type=source_type_by_provider[status.provider],
                configured=status.configured,
                # Selection is served through /uploads/cloud-files, so the
                # browser never receives a provider token or client secret.
                picker_ready=status.picker_ready,
                client_id=status.client_id,
                reason=status.reason,
            )
            for status in statuses
        ]
    )


@router.get("/uploads/cloud-files", response_model=CloudFileListResponse)
async def list_cloud_files(
    principal: PrincipalDependency,
    session: DatabaseSession,
    request: Request,
    source_type: Literal["google_drive", "onedrive"] = Query(alias="sourceType"),
    query: str | None = Query(default=None, max_length=120),
    drive_id: str | None = Query(default=None, alias="driveId", max_length=500),
    limit: int = Query(default=50, ge=1, le=100),
) -> CloudFileListResponse:
    actor = await require_school_actor(
        session,
        principal,
        roles={UserRole.TEACHER, UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN},
    )
    sso = getattr(request.app.state, "sso_service", None)
    if not isinstance(sso, SsoService):
        raise HTTPException(status_code=503, detail="Cloud import is unavailable")
    provider = SsoProvider.GOOGLE if source_type == "google_drive" else SsoProvider.MICROSOFT
    from nevo.sso import teacher_drive

    try:
        # S118: the teacher's own files once they have connected their
        # account; the school's until then.
        own = await teacher_drive.token_for(session, sso, user_id=actor.id, provider=provider)
        if own:
            files = await teacher_drive.list_files(
                sso,
                school_id=actor.school_id,
                provider=provider,
                refresh=own,
                query=query,
                drive_id=drive_id,
                limit=limit,
            )
        else:
            files = await sso.list_files(
                school_id=actor.school_id,
                provider=provider,
                query=query,
                drive_id=drive_id,
                limit=limit,
            )
    except LookupError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    return CloudFileListResponse(
        source_type=source_type,
        own_account=bool(own),
        files=[
            CloudFileItemResponse(
                file_id=item.file_id,
                name=item.name,
                content_type=item.content_type,
                drive_id=item.drive_id,
                size_bytes=item.size_bytes,
                modified_at=item.modified_at,
            )
            for item in files
        ],
    )


class CloudConnectionResponse(CamelResponse):
    source_type: Literal["google_drive", "onedrive"]
    connected: bool
    account_email: str | None = None
    connected_at: datetime | None = None


class CloudConnectionStart(CamelResponse):
    authorization_url: str


_SOURCE_PROVIDER = {"google_drive": SsoProvider.GOOGLE, "onedrive": SsoProvider.MICROSOFT}


@router.get("/uploads/cloud-connections", response_model=list[CloudConnectionResponse])
async def my_cloud_connections(
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> list[CloudConnectionResponse]:
    """S118: whether this teacher has connected their own Drive and OneDrive."""

    from nevo.db.models.sso import TeacherCloudConnection

    actor = await require_school_actor(
        session, principal, roles={UserRole.TEACHER, UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN}
    )
    rows = {
        row.provider: row
        for row in await session.scalars(
            select(TeacherCloudConnection).where(TeacherCloudConnection.user_id == actor.id)
        )
    }
    result = []
    for source, provider in _SOURCE_PROVIDER.items():
        row = rows.get(provider)
        connected = bool(row and row.connected_at and row.credential_ciphertext)
        result.append(
            CloudConnectionResponse(
                source_type=source,  # type: ignore[arg-type]
                connected=connected,
                account_email=row.account_email if connected and row else None,
                connected_at=row.connected_at if connected and row else None,
            )
        )
    return result


@router.post(
    "/uploads/cloud-connections/{source_type}/start",
    response_model=CloudConnectionStart,
    responses={409: {"description": "The school has not set this provider up"}},
)
async def start_cloud_connection(
    source_type: Literal["google_drive", "onedrive"],
    principal: PrincipalDependency,
    session: DatabaseSession,
    request: Request,
) -> CloudConnectionStart:
    """S118: where to send the teacher to connect their own account.

    The provider sends them back to the school's sign-in callback, which
    keeps the token and redirects to /teacher/lessons/upload?connected=<source>
    (or ?connectError=<message>).
    """

    from nevo.sso import teacher_drive

    actor = await require_school_actor(
        session, principal, roles={UserRole.TEACHER, UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN}
    )
    sso = getattr(request.app.state, "sso_service", None)
    if not isinstance(sso, SsoService):
        raise HTTPException(status_code=503, detail="Cloud import is unavailable")
    try:
        url = await teacher_drive.start(
            session,
            sso,
            user_id=actor.id,
            school_id=actor.school_id,
            provider=_SOURCE_PROVIDER[source_type],
        )
    except LookupError as error:
        raise HTTPException(
            status_code=409, detail={"code": "provider_not_set_up", "message": str(error)}
        ) from error
    return CloudConnectionStart(authorization_url=url)


@router.delete("/uploads/cloud-connections/{source_type}", status_code=204)
async def disconnect_cloud_connection(
    source_type: Literal["google_drive", "onedrive"],
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> None:
    """S118: forget this teacher's token. The picker goes back to the school's."""

    from sqlalchemy import delete as sql_delete

    from nevo.db.models.sso import TeacherCloudConnection

    actor = await require_school_actor(session, principal)
    await session.execute(
        sql_delete(TeacherCloudConnection).where(
            TeacherCloudConnection.user_id == actor.id,
            TeacherCloudConnection.provider == _SOURCE_PROVIDER[source_type],
        )
    )
    await session.commit()


@router.post(
    "/assignments",
    response_model=AssignmentCreatedResponse,
    status_code=status.HTTP_201_CREATED,
    responses={
        # Documented because it is rendered. A client that has written copy
        # for lesson_not_approved is depending on this body, and an
        # undocumented refusal can change shape without anything failing.
        409: {
            "description": (
                "lesson_not_approved when a lesson still has segments a teacher "
                "has not cleared. detail.code is lesson_not_approved and "
                "detail.message names each lesson and what is outstanding on it."
            )
        },
    },
)
async def create_assignments(
    payload: AssignmentCreate,
    principal: PrincipalDependency,
    session: DatabaseSession,
    assignment_service: AssignmentServiceDependency,
) -> dict[str, object]:
    actor = await require_school_actor(
        session,
        principal,
        roles={UserRole.TEACHER, UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN},
    )
    student_ids = set(payload.student_ids)
    if payload.class_id:
        await require_class_access(session, actor, payload.class_id)
        class_students = await session.scalars(
            select(StudentClassEnrollment.student_id).where(
                StudentClassEnrollment.class_id == payload.class_id
            )
        )
        student_ids.update(class_students.all())
    if not student_ids:
        raise HTTPException(status_code=422, detail="At least one student is required")
    for student_id in student_ids:
        await require_student_access(session, principal, student_id)
    lessons_by_id = {
        item.id: item
        for item in (
            await session.scalars(select(Lesson).where(Lesson.id.in_(payload.lesson_ids)))
        ).all()
    }
    if len(lessons_by_id) != len(set(payload.lesson_ids)) or any(
        item.school_id != actor.school_id for item in lessons_by_id.values()
    ):
        raise HTTPException(status_code=404, detail="Lesson not found")
    await require_approved_lessons(session, lessons_by_id.keys())
    result = await assignment_service.create(
        AssignmentCreateRequest(
            lesson_ids=tuple(payload.lesson_ids),
            student_ids=frozenset(student_ids),
            class_id=payload.class_id,
            due_at=payload.due_at,
            available_from=payload.available_from,
            note=payload.note,
        ),
        teacher_id=actor.id,
    )
    return {
        "assignmentIds": [str(item) for item in result.assignment_ids],
        "createdCount": result.created_count,
        "duplicateCount": result.duplicate_count,
    }


@router.patch("/assignments/{assignment_id}", response_model=AssignmentUpdatedResponse)
async def update_assignment(
    assignment_id: UUID,
    payload: AssignmentPatch,
    principal: PrincipalDependency,
    session: DatabaseSession,
    assignment_service: AssignmentServiceDependency,
) -> dict[str, object]:
    actor = await require_school_actor(
        session, principal, roles={UserRole.TEACHER, UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN}
    )
    try:
        updated = await assignment_service.update(
            assignment_id,
            school_id=actor.school_id,
            due_at=payload.due_at,
            available_from=payload.available_from,
            status=payload.status,
        )
    except AssignmentNotFoundError as error:
        raise HTTPException(status_code=404, detail="Assignment not found") from error
    return {
        "id": str(updated.id),
        "status": updated.status,
        "dueAt": updated.due_at,
        "availableFrom": updated.available_from,
    }


@router.delete("/assignments/{assignment_id}", status_code=204)
async def cancel_assignment(
    assignment_id: UUID,
    payload: AssignmentCancelRequest,
    principal: PrincipalDependency,
    session: DatabaseSession,
    assignment_service: AssignmentServiceDependency,
) -> None:
    actor = await require_school_actor(
        session, principal, roles={UserRole.TEACHER, UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN}
    )
    try:
        await assignment_service.cancel(
            assignment_id, school_id=actor.school_id, reason=payload.reason
        )
    except AssignmentNotFoundError as error:
        raise HTTPException(status_code=404, detail="Assignment not found") from error


async def _resume_point(
    session: DatabaseSession, student_id: UUID, lesson_id: UUID, position: int
) -> dict[str, object] | None:
    """Where the child stopped, in words, and whether at a check not yet passed.

    position is the saved segmentPosition, which is sequence_order - 1. A
    check counts as unpassed when it was answered in this lesson and never
    answered correctly: a part the child had not reached the check of yet is
    simply where they were reading.
    """

    from nevo.api.lesson_review import approved_check_ids

    parts = [
        segment
        for segment in await session.scalars(
            select(LessonSegment)
            .where(LessonSegment.lesson_id == lesson_id)
            .order_by(LessonSegment.sequence_order, LessonSegment.id)
        )
        if "safety_hold" not in (segment.review_reasons or [])
    ]
    here = next((part for part in parts if part.sequence_order == position + 1), None)
    if here is None:
        return None
    number = parts.index(here) + 1
    title = (here.title or "").strip() or None
    label = f"Part {number} of {len(parts)}" + (f": {title}" if title else "")
    approved = await approved_check_ids(session, lesson_id)
    checks = [
        str(item.get("id"))
        for item in here.comprehension_checkpoints or []
        if (str(here.id), str(item.get("id"))) in approved
    ]
    unpassed = None
    if checks:
        marks = (
            await session.execute(
                select(LessonQuestionAttempt.question_id, LessonQuestionAttempt.correct).where(
                    LessonQuestionAttempt.student_id == student_id,
                    LessonQuestionAttempt.lesson_id == lesson_id,
                    LessonQuestionAttempt.segment_id == here.id,
                    LessonQuestionAttempt.question_id.in_(checks),
                    LessonQuestionAttempt.correct.is_not(None),
                )
            )
        ).all()
        answered = {question for question, _ in marks}
        passed = {question for question, correct in marks if correct}
        unpassed = next((q for q in checks if q in answered and q not in passed), None)
    return {
        "segmentId": str(here.id),
        "partNumber": number,
        "partCount": len(parts),
        "partTitle": title,
        "label": label,
        "stoppedAtUnpassedCheck": unpassed is not None,
        "unpassedCheckQuestionId": unpassed,
    }


async def _approve_own_versions(session: DatabaseSession, actor: User, lesson_id: UUID) -> None:
    """ME-K24 for lessons stored before it, or versions written since the upload.

    New uploads are approved when they are saved; this catches the rest when
    the learner opens their own lesson. It changes nothing the safety screen
    did not pass (see nevo.me.own_versions), and nothing on a school lesson.
    """

    from nevo.me.own_versions import approve_own_versions

    lesson = await session.get(Lesson, lesson_id)
    if lesson is None or lesson.school_id is not None or lesson.created_by_user_id != actor.id:
        return
    segments = await session.scalars(
        select(LessonSegment).where(LessonSegment.lesson_id == lesson_id).with_for_update()
    )
    if approve_own_versions(segments, actor.id, datetime.now(UTC)):
        await session.flush()


@router.post(
    "/lessons/{lesson_id}/session",
    response_model=LessonSessionResponse,
    status_code=status.HTTP_201_CREATED,
    responses={
        **CONSENT_WITHDRAWN_RESPONSE,
        **LESSON_WITHDRAWN_RESPONSE,
        409: {
            "description": (
                "onboarding_required (with missingModules and navigatesTo) or "
                "prerequisite_work_required (with conceptIds, and earlierIdeas: each "
                "earlier idea's conceptName with the lessonId, segmentId and "
                "segmentPosition to work on it, as nextWork has them). "
                "Completed lessons retain completion and recover their review sitting."
            )
        },
    },
)
async def start_lesson_session(
    lesson_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    consent: StudentLearningConsent = None,
    start_again: Annotated[
        bool,
        Query(
            alias="startAgain",
            description=(
                "Begin an unfinished lesson again from the first part: the open sitting "
                "is closed as exited and a new one starts at segmentPosition 0. "
                "Ignored for a completed lesson, which opens for review."
            ),
        ),
    ] = False,
) -> dict[str, object]:
    del consent
    actor, _ = await _lesson_for_actor(lesson_id, principal, session)
    if actor.role != UserRole.STUDENT:
        raise HTTPException(status_code=403, detail="Student account required")
    await session.refresh(actor, with_for_update={"key_share": True})
    if is_individual(actor):
        await _approve_own_versions(session, actor, lesson_id)
    progress = await session.scalar(
        select(LessonProgress).where(
            LessonProgress.student_id == actor.id,
            LessonProgress.lesson_id == lesson_id,
        )
    )
    if progress is not None and (progress.status == "completed" or progress.completed_at):
        finished = await session.scalar(
            select(LessonSession)
            .where(
                LessonSession.student_id == actor.id,
                LessonSession.lesson_id == lesson_id,
                LessonSession.completion_status == LessonCompletionStatus.COMPLETED,
            )
            .order_by(LessonSession.ended_at.desc())
            .limit(1)
        )
        if finished is not None:
            progress.status = "completed"
            progress.session_id = finished.id
            await delivery_snapshot(session, actor, finished)
            await session.commit()
            return {
                "sessionId": str(finished.id),
                "resumed": True,
                "reviewMode": True,
                "reviewOfSessionId": str(finished.id),
                "completedAt": progress.completed_at or finished.ended_at,
                "depth": finished.delivery_depth,
                "reroutedFromSessionId": finished.rerouted_from_session_id,
                "deliveryState": delivery_for_read(finished),
                "segmentPosition": 0,
            }
        # Older signal snapshots could reopen the completed sitting. Recover
        # from the durable completion record, never from invented answers.
        finished = (
            await session.get(LessonSession, progress.session_id) if progress.session_id else None
        )
        if finished is not None and (
            finished.student_id != actor.id or finished.lesson_id != lesson_id
        ):
            finished = None
        completed_at = progress.completed_at or datetime.now(UTC)
        if finished is None:
            finished = LessonSession(
                id=uuid4(),
                student_id=actor.id,
                lesson_id=lesson_id,
                started_at=min(progress.started_at or completed_at, completed_at),
                ended_at=completed_at,
                completion_status=LessonCompletionStatus.COMPLETED,
            )
            session.add(finished)
        else:
            finished.completion_status = LessonCompletionStatus.COMPLETED
            finished.ended_at = max(completed_at, finished.started_at)
        progress.session_id = finished.id
        progress.status = "completed"
        # A recovered sitting has no delivery snapshot yet. delivery_snapshot
        # only builds one for an empty delivery_state, so the marker used to
        # go in first and the read came back without engineConfig, a 500
        # (found by the /me harness). Snapshot first, then keep what was there.
        kept = dict(finished.delivery_state or {})
        recovered = "engineConfig" not in kept
        if recovered:
            finished.delivery_state = {}
        await delivery_snapshot(session, actor, finished)
        if recovered:
            finished.delivery_state = {
                **(finished.delivery_state or {}),
                **kept,
                "reviewRecoveredFrom": "lesson_progress",
            }
        await session.commit()
        return {
            "sessionId": str(finished.id),
            "resumed": True,
            "reviewMode": True,
            "reviewOfSessionId": str(finished.id),
            "completedAt": completed_at,
            "depth": finished.delivery_depth,
            "reroutedFromSessionId": finished.rerouted_from_session_id,
            "deliveryState": delivery_for_read(finished),
            "segmentPosition": 0,
        }
    await ensure_prerequisites(session, actor.id, lesson_id)
    existing = await session.scalar(
        select(LessonSession)
        .where(
            LessonSession.student_id == actor.id,
            LessonSession.lesson_id == lesson_id,
            LessonSession.completion_status == LessonCompletionStatus.IN_PROGRESS,
            LessonSession.ended_at.is_(None),
        )
        .order_by(LessonSession.started_at.desc())
    )
    if start_again and progress is not None:
        # S48: from the top. The open sitting ends as exited, the place and
        # any half-done after-lesson check are forgotten, and the new sitting
        # below starts at the first part.
        progress.segment_position = 0
        progress.module_position = 0
        progress.check_position = None
        progress.check_resumable_until = None
    if existing and (
        start_again
        or existing.started_at.date() != datetime.now(UTC).date()
        or datetime.now(UTC) - existing.started_at >= timedelta(hours=10)
    ):
        existing.completion_status = LessonCompletionStatus.EXITED
        existing.ended_at = datetime.now(UTC)
        existing = None
    if existing:
        await delivery_snapshot(session, actor, existing)
        position = progress.segment_position if progress else 0
        resume_point = await _resume_point(session, actor.id, lesson_id, position)
        await session.commit()
        return {
            "sessionId": str(existing.id),
            "resumed": True,
            "depth": existing.delivery_depth,
            "reroutedFromSessionId": existing.rerouted_from_session_id,
            "checkPosition": progress.check_position if progress else None,
            "checkResumableUntil": progress.check_resumable_until if progress else None,
            "deliveryState": delivery_for_read(existing),
            "segmentPosition": position,
            "resumePoint": resume_point,
        }
    if (
        progress is not None
        and progress.session_id is not None
        and progress.check_position is not None
        and progress.check_resumable_until is not None
        and progress.check_resumable_until >= datetime.now(UTC)
    ):
        check_session = await session.get(LessonSession, progress.session_id)
        if check_session is not None:
            await delivery_snapshot(session, actor, check_session)
            await session.commit()
            return {
                "sessionId": str(check_session.id),
                "resumed": True,
                "depth": check_session.delivery_depth,
                "reroutedFromSessionId": check_session.rerouted_from_session_id,
                "checkPosition": progress.check_position,
                "checkResumableUntil": progress.check_resumable_until,
                "deliveryState": delivery_for_read(check_session),
                "segmentPosition": progress.segment_position,
            }
    record = LessonSession(
        id=uuid4(),
        student_id=actor.id,
        lesson_id=lesson_id,
        started_at=datetime.now(UTC),
        completion_status=LessonCompletionStatus.IN_PROGRESS,
    )
    session.add(record)
    await delivery_snapshot(session, actor, record)
    if progress and progress.session_id:
        from nevo.intelligence.adjustments import stopped

        prior = await session.get(LessonSession, progress.session_id)
        if prior and prior.student_id == actor.id and prior.lesson_id == lesson_id:
            record.delivery_state = {
                **record.delivery_state,
                **{
                    key: value
                    for key, value in (prior.delivery_state or {}).items()
                    if key in {"reteaching", "guidedProgress", "hintedQuestions"}
                    and not stopped(actor)
                },
            }
            # Lydia's checklist, 16: a chosen depth, Slower or More support
            # holds for the whole lesson, including a resume on a later day,
            # and resets for the next lesson or when the child starts again.
            chosen = (prior.delivery_state or {}).get("lessonPreferences")
            if chosen and not start_again:
                record.delivery_state = {**record.delivery_state, "lessonPreferences": chosen}
    if progress is None:
        from nevo.intelligence.progression import next_work

        starting = await next_work(session, actor, lesson_id=lesson_id, trace=True)
        progress = LessonProgress(
            student_id=actor.id,
            lesson_id=lesson_id,
            session_id=record.id,
            status="in_progress",
            segment_position=starting["segmentPosition"] if starting else 0,
            module_position=0,
            started_at=record.started_at,
        )
        session.add(progress)
    else:
        progress.session_id = record.id
        progress.status = "in_progress"
    # Carried over from an earlier day's sitting: say where, unless the child
    # asked to start again or is at the very start.
    resume_point = (
        await _resume_point(session, actor.id, lesson_id, progress.segment_position)
        if not start_again and progress.segment_position
        else None
    )
    await session.commit()
    return {
        "resumePoint": resume_point,
        "sessionId": str(record.id),
        "resumed": False,
        "depth": record.delivery_depth,
        "reroutedFromSessionId": record.rerouted_from_session_id,
        "deliveryState": delivery_for_read(record),
        "segmentPosition": progress.segment_position,
    }


@router.post(
    "/lessons/{lesson_id}/attempts",
    response_model=LessonQuestionAttemptResponse,
    status_code=status.HTTP_201_CREATED,
    responses={**CONSENT_WITHDRAWN_RESPONSE, **LESSON_WITHDRAWN_RESPONSE},
)
async def save_lesson_question_attempt(
    lesson_id: UUID,
    payload: LessonQuestionAttemptWrite,
    principal: PrincipalDependency,
    session: DatabaseSession,
    consent: StudentLearningConsent = None,
) -> dict[str, object]:
    """Persist one answer attempt for later review.

    The question is resolved from the stored lesson and snapshotted beside the
    answer. Clients never submit an answer key or decide whether they were
    correct.
    """
    del consent
    # Stage timings for SCRUM-315. The whole-request timer in main.py says
    # this route is slow; it cannot say which part. Deciding whether the
    # mastery engine belongs off the response path is a restructure of the
    # hottest write in the product, and it should rest on a measurement
    # rather than on a reading of the code. Logged only when the request is
    # already slow, so a normal answer writes nothing.
    stages: dict[str, float] = {}
    started = perf_counter()

    def stage(name: str) -> None:
        stages[name] = (perf_counter() - started) * 1000

    actor, lesson = await _lesson_for_actor(lesson_id, principal, session)
    if actor.role is not UserRole.STUDENT:
        raise HTTPException(status_code=403, detail="Student account required")
    await session.refresh(actor, with_for_update={"key_share": True})
    lesson_session = await session.get(LessonSession, payload.session_id, with_for_update=True)
    if (
        lesson_session is None
        or lesson_session.student_id != actor.id
        or lesson_session.lesson_id != lesson.id
    ):
        raise HTTPException(status_code=404, detail="Lesson session not found")
    if payload.client_attempt_id is not None:
        existing = await session.scalar(
            select(LessonQuestionAttempt).where(
                LessonQuestionAttempt.client_attempt_id == payload.client_attempt_id,
                LessonQuestionAttempt.student_id == actor.id,
            )
        )
        if existing is not None:
            if (
                existing.lesson_id != lesson_id
                or existing.session_id != payload.session_id
                or existing.question_id != payload.question_id
                or _normalise_answer(existing.answer) != _normalise_answer(payload.answer)
                or existing.offline_marked != payload.offline_marked
                or (
                    payload.offline_marked
                    and existing.marking_key_version != payload.marking_key_version
                )
            ):
                raise HTTPException(
                    409,
                    detail={
                        "code": "answer_attempt_conflict",
                        "message": "That attempt id belongs to a different answer.",
                    },
                )
            return await _with_calibration(
                session, actor, lesson_id, await _attempt_payload_with_outcome(session, existing)
            )
    question, segment_id = await _question_for_attempt(
        session, lesson, payload, presentation_seed=str(actor.id)
    )
    from nevo.intelligence.comprehension import (
        note_attempt,
        require_gate,
        require_next_question,
    )

    segment = await session.get(LessonSegment, segment_id) if segment_id else None
    if segment:
        await require_gate(session, lesson_session, segment.sequence_order - 1)
        if payload.source in {"checkpoint", "calculation"}:
            await require_next_question(session, lesson_session, segment, payload.question_id)
    else:
        await require_gate(session, lesson_session, complete=True)
    if question.get("answerKey") is None:
        raise HTTPException(
            409,
            detail={
                "code": "lesson_content_requires_review",
                "message": "This question needs its teacher's review.",
            },
        )
    current_key_version = marking_key_version(question)
    if payload.offline_marked and payload.marking_key_version != current_key_version:
        raise HTTPException(409, detail={"code": "offline_marking_key_changed"})
    # S128: earlier ideas are checked once, when the session opens. A session
    # that opened accepts its own answers and moves, so a child is never
    # refused partway through a lesson they were let into.
    attempt_number = int(
        await session.scalar(
            select(func.coalesce(func.max(LessonQuestionAttempt.attempt_number), 0) + 1).where(
                LessonQuestionAttempt.session_id == payload.session_id,
                LessonQuestionAttempt.question_id == payload.question_id,
            )
        )
        or 1
    )
    from nevo.content_parsing.answers import answer_matches
    from nevo.intelligence.away_time import active_response_ms

    record = LessonQuestionAttempt(
        student_id=actor.id,
        lesson_id=lesson.id,
        session_id=lesson_session.id,
        question_id=payload.question_id,
        segment_id=segment_id,
        source=payload.source,
        client_attempt_id=payload.client_attempt_id,
        attempt_number=attempt_number,
        question_snapshot=question,
        answer=payload.answer,
        offline_marked=payload.offline_marked,
        marking_key_version=current_key_version,
        server_verified_at=datetime.now(UTC),
        correct=answer_matches(payload.answer, question),
        response_time_ms=(
            active_response_ms(
                lesson_session,
                payload.response_time_ms,
                at=datetime.now(UTC),
                segment_id=str(segment_id) if segment_id else None,
            )
            if get_settings().focus_timing_verified
            else payload.response_time_ms
        ),
        hint_count=max(
            payload.hint_count,
            int(
                payload.question_id
                in (lesson_session.delivery_state or {}).get("hintedQuestions", [])
            ),
        ),
    )
    session.add(record)
    await session.flush()
    stage("marked")
    if segment and not question.get("isMiniStep"):
        await note_attempt(session, lesson_session, segment, record)
    stage("noted")
    await apply_marked_attempt(session, actor, record)
    stage("mastery")
    if is_individual(actor):
        # Harness spec section 2: a /me check records its verdict and what
        # it rested on. Internal; never returned.
        from nevo.harness import trace

        trace.check(
            session,
            learner_id=actor.id,
            lesson_id=lesson.id,
            attempt=record,
            question=question,
            segment=segment,
        )
    await session.commit()
    await session.refresh(record)
    stage("committed")
    payload_out = await _attempt_payload_with_outcome(session, record)
    stage("payload")
    if stages["payload"] >= 1000:
        logger.warning(
            "Slow answer lesson=%s question=%s total_ms=%.0f "
            "to_marked_ms=%.0f note_ms=%.0f mastery_ms=%.0f "
            "commit_ms=%.0f payload_ms=%.0f",
            lesson.id,
            payload.question_id,
            stages["payload"],
            stages["marked"],
            stages["noted"] - stages["marked"],
            stages["mastery"] - stages["noted"],
            stages["committed"] - stages["mastery"],
            stages["payload"] - stages["committed"],
        )
    return await _with_calibration(session, actor, lesson_id, payload_out)


async def _with_calibration(
    session: DatabaseSession, actor: User, lesson_id: UUID, payload: dict[str, object]
):
    """For a /me learner who predicted before this check, the gap rides on the result.

    Ruling D1: the gap is returned with the check result. Only for an
    individual account, and only when there is a prediction: a school
    learner's response gains no key. Returned as a response so the response
    model cannot strip the field it does not declare.
    """

    if not is_individual(actor):
        return payload
    from nevo.me.calibration import latest_for_lesson

    latest = await latest_for_lesson(session, actor.id, lesson_id)
    if latest is None:
        return payload
    body = LessonQuestionAttemptResponse.model_validate(payload).model_dump(
        mode="json", by_alias=True
    )
    from nevo.mastery.read import level_from_engine

    # The levels' public names, as GET /me/calibration sends them, never the
    # engine's "knowledge" or "analysis" (ME-K2).
    body["calibration"] = {
        key: value
        for key, value in {
            "predicted": level_from_engine(latest.predicted),
            "reached": level_from_engine(latest.reached) if latest.reached else None,
            "gap": latest.gap,
        }.items()
        if value is not None
    }
    return JSONResponse(body, status_code=status.HTTP_201_CREATED)


@router.get(
    "/lessons/{lesson_id}/sessions/{session_id}/comprehension", response_model=ComprehensionGate
)
async def lesson_comprehension_state(
    lesson_id: UUID,
    session_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    consent: StudentLearningConsent = None,
):
    from nevo.intelligence.comprehension import gate_for_position

    actor, _ = await _lesson_for_actor(lesson_id, principal, session)
    sitting = await session.get(LessonSession, session_id)
    if (
        actor.role != UserRole.STUDENT
        or not sitting
        or (sitting.student_id != actor.id or sitting.lesson_id != lesson_id)
    ):
        raise HTTPException(404, detail="Lesson session not found")
    return await gate_for_position(session, sitting, complete=True)


@router.post(
    "/lessons/{lesson_id}/sessions/{session_id}/break", response_model=BreakControlResponse
)
async def control_lesson_break(
    lesson_id: UUID,
    session_id: UUID,
    payload: BreakControlRequest,
    principal: PrincipalDependency,
    session: DatabaseSession,
    consent: StudentLearningConsent = None,
):
    from nevo.db.models.signal_event import SignalEvent
    from nevo.intelligence.comprehension import gate_for_position

    actor, _ = await _lesson_for_actor(lesson_id, principal, session)
    if actor.role != UserRole.STUDENT:
        raise HTTPException(403, detail={"code": "student_account_required"})
    await session.refresh(actor, with_for_update={"key_share": True})
    sitting = await session.get(LessonSession, session_id, with_for_update=True)
    if not sitting or sitting.student_id != actor.id or sitting.lesson_id != lesson_id:
        raise HTTPException(404, detail="Lesson session not found")
    delivery = dict(sitting.delivery_state or {})
    current = delivery.get("breakControl") or {}
    if sitting.ended_at and not (
        payload.action == "stop_for_day" and current.get("status") == "stopped"
    ):
        raise HTTPException(409, detail={"code": "lesson_session_ended"})
    next_status = {"start": "paused", "return": "learning", "stop_for_day": "stopped"}[
        payload.action
    ]
    gate = await gate_for_position(session, sitting, complete=True)
    if current.get("status") != next_status:
        now = datetime.now(UTC)
        if payload.action == "return" and current.get("status") == "paused":
            event = SignalEventType.BREAK_END
        elif payload.action in {"start", "stop_for_day"}:
            event = SignalEventType.BREAK_START
            sitting.break_count = (sitting.break_count or 0) + 1
        else:
            event = None
        if event:
            session.add(
                SignalEvent(
                    student_id=actor.id,
                    session_id=sitting.id,
                    event_type=event,
                    timestamp=now,
                    event_data={
                        "breakType": "stop_for_day"
                        if payload.action == "stop_for_day"
                        else payload.break_type,
                        "trigger": "student_request",
                    },
                )
            )
        if payload.action == "stop_for_day":
            sitting.ended_at = now
            sitting.completion_status = LessonCompletionStatus.EXITED
            progress = await session.scalar(
                select(LessonProgress).where(
                    LessonProgress.student_id == actor.id, LessonProgress.lesson_id == lesson_id
                )
            )
            if progress and progress.status != "completed":
                progress.status = "exited"
        delivery.pop("breakOffer", None)
        delivery["breakControl"] = {"status": next_status, "at": now.isoformat()}
        sitting.delivery_state = delivery
        await session.commit()
    return BreakControlResponse(
        session_id=str(sitting.id),
        status=next_status,
        resume_segment_id=gate.segment_id,
        can_advance=gate.can_advance,
    )


class StepUpRequest(BaseModel):
    model_config = CAMEL_CONFIG
    #: The part the child is on.
    segment_id: UUID


class StepUpResponse(CamelResponse):
    session_id: UUID
    #: False when there is nothing harder to give on this concept yet; the
    #: player carries on as it was.
    available: bool
    #: Where the item lives: send it as segmentId when answering.
    segment_id: UUID | None = None
    level: Literal["knowing_and_understanding", "application", "analysis_and_evaluation"] | None = (
        None
    )
    #: Presented exactly as checks are in the lesson read, answer fields held.
    #: Answer it with POST /lessons/{id}/attempts, source checkpoint.
    question: dict[str, object] | None = None


@router.post(
    "/lessons/{lesson_id}/sessions/{session_id}/step-up",
    response_model=StepUpResponse,
    response_model_exclude_none=True,
    responses={**CONSENT_WITHDRAWN_RESPONSE, **LESSON_WITHDRAWN_RESPONSE},
)
async def step_up(
    lesson_id: UUID,
    session_id: UUID,
    payload: StepUpRequest,
    principal: PrincipalDependency,
    session: DatabaseSession,
    consent: StudentLearningConsent = None,
) -> StepUpResponse:
    """Boredom's step-up (L112 f): the harder item the engine chose. S46.

    The item is an approved check on the same concept at a level above the
    child's highest reached, from this part or an earlier one. It is marked
    by the ordinary attempts route, so hints open on every miss as on any
    check. See nevo.intelligence.step_up.
    """
    del consent
    from nevo.api.lesson_review import approved_check_ids, approved_level_ids
    from nevo.intelligence.step_up import DELIVERY_KEY, harder_item

    actor, _ = await _lesson_for_actor(lesson_id, principal, session)
    if actor.role != UserRole.STUDENT:
        raise HTTPException(403, detail={"code": "student_account_required"})
    sitting = await session.get(LessonSession, session_id, with_for_update=True)
    if not sitting or sitting.student_id != actor.id or sitting.lesson_id != lesson_id:
        raise HTTPException(404, detail="Lesson session not found")
    if sitting.ended_at is not None:
        raise HTTPException(409, detail={"code": "lesson_session_ended"})
    segment = await session.get(LessonSegment, payload.segment_id)
    if segment is None or segment.lesson_id != lesson_id:
        raise HTTPException(404, detail="Lesson segment not found")
    # S129: one step-up per section. S162: every section it was asked in is
    # kept, so going back to an earlier one does not bring a second.
    state = cast(dict[str, object], sitting.delivery_state or {})
    previous = cast(dict[str, object], state.get(DELIVERY_KEY) or {})
    asked = list(cast(list[str], previous.get("askedInSections") or []))
    latest = previous.get("askedIn") or previous.get("segmentId")
    if latest and str(latest) not in asked:
        asked.append(str(latest))
    from nevo.intelligence.adjustments import stopped

    if str(segment.id) in asked or stopped(actor):
        return StepUpResponse(session_id=sitting.id, available=False)
    item = await harder_item(session, sitting, segment)
    if item is None:
        return StepUpResponse(session_id=sitting.id, available=False)
    reviewed_checks = await approved_check_ids(session, lesson_id)
    reviewed_levels = await approved_level_ids(session, lesson_id)
    presented = next(
        (
            question
            for question in student_checkpoint_payloads(
                item.segment.comprehension_checkpoints or [],
                segment_key=item.segment.segment_key,
                presentation_seed=str(actor.id),
                question_offset=item.segment.sequence_order - 1,
                reviewed_question_ids={
                    qid for sid, qid in reviewed_checks if sid == str(item.segment.id)
                },
                reviewed_level_ids={
                    qid for sid, qid in reviewed_levels if sid == str(item.segment.id)
                },
            )
            if str(question.get("id")) == str(item.question.get("id"))
        ),
        None,
    )
    if presented is None:
        return StepUpResponse(session_id=sitting.id, available=False)
    sitting.delivery_state = {
        **(sitting.delivery_state or {}),
        DELIVERY_KEY: {
            "askedIn": str(segment.id),
            "askedInSections": [*asked, str(segment.id)],
            "segmentId": str(item.segment.id),
            "questionId": str(item.question.get("id")),
            "level": item.level,
            "at": datetime.now(UTC).isoformat(),
        },
    }
    await session.commit()
    return StepUpResponse(
        session_id=sitting.id,
        available=True,
        segment_id=item.segment.id,
        level=item.level,
        question=online_student_question(presented),
    )


@router.get(
    "/lessons/{lesson_id}/attempts",
    response_model=list[LessonQuestionAttemptResponse],
)
async def lesson_question_attempts(
    lesson_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    session_id: Annotated[UUID | None, Query(alias="sessionId")] = None,
) -> list[dict[str, object]]:
    actor, lesson = await _lesson_for_actor(lesson_id, principal, session)
    if actor.role is not UserRole.STUDENT:
        raise HTTPException(status_code=403, detail="Student account required")
    query = select(LessonQuestionAttempt).where(
        LessonQuestionAttempt.student_id == actor.id,
        LessonQuestionAttempt.lesson_id == lesson.id,
    )
    if session_id is not None:
        query = query.where(LessonQuestionAttempt.session_id == session_id)
    records = (
        await session.scalars(
            query.order_by(
                LessonQuestionAttempt.submitted_at,
                LessonQuestionAttempt.attempt_number,
            )
        )
    ).all()
    return [await _attempt_payload_with_outcome(session, item) for item in records]


class SegmentChoiceResponse(SegmentChoice):
    lesson_preferences: LessonChoice = Field(
        default_factory=LessonChoice, alias="lessonPreferences"
    )
    available_formats: list[str] = Field(alias="availableFormats")
    recommended_format: str | None = Field(default=None, alias="recommendedFormat")


@router.put(
    "/lessons/{lesson_id}/sessions/{session_id}/segments/{segment_id}/preferences",
    response_model=SegmentChoiceResponse,
    responses={
        409: {"description": "format_unavailable, depth_unavailable or lesson_session_ended"}
    },
)
async def set_segment_preferences(
    lesson_id: UUID,
    session_id: UUID,
    segment_id: UUID,
    payload: SegmentChoiceWrite,
    principal: PrincipalDependency,
    session: DatabaseSession,
    consent: StudentLearningConsent = None,
):
    actor, _ = await _lesson_for_actor(lesson_id, principal, session)
    if actor.role != UserRole.STUDENT:
        raise HTTPException(403, detail={"code": "student_required"})
    sitting = await session.get(LessonSession, session_id, with_for_update=True)
    segment = await session.get(LessonSegment, segment_id)
    if (
        sitting is None
        or sitting.student_id != actor.id
        or sitting.lesson_id != lesson_id
        or segment is None
        or segment.lesson_id != lesson_id
    ):
        raise HTTPException(404, detail={"code": "lesson_session_not_found"})
    if sitting.ended_at or sitting.completion_status != LessonCompletionStatus.IN_PROGRESS:
        raise HTTPException(409, detail={"code": "lesson_session_ended"})
    if "safety_hold" in (segment.review_reasons or ()):
        raise HTTPException(404, detail={"code": "lesson_segment_not_found"})
    available = student_modalities(segment)
    if payload.modality is not None and payload.modality not in available:
        raise HTTPException(409, detail={"code": "format_unavailable"})
    if payload.depth in {"simplified", "expanded"}:
        from nevo.api.lesson_contracts import depth_approved

        variant = (segment.depth_variants or {}).get(payload.depth)
        if not variant or not depth_approved(variant):
            raise HTTPException(409, detail={"code": "depth_unavailable"})
    previous = segment_choice(sitting, segment)
    await delivery_snapshot(session, actor, sitting)
    current = save_choice(sitting, segment, payload)
    if payload.modality is not None and payload.modality != previous.get("modality"):
        session.add(
            SignalEvent(
                id=uuid4(),
                student_id=actor.id,
                session_id=sitting.id,
                event_type=SignalEventType.MODALITY_MANUAL_SWITCH,
                timestamp=datetime.now(UTC),
                event_data={
                    "segmentId": str(segment.id),
                    "fromModality": previous.get("modality"),
                    "toModality": payload.modality,
                    "source": "student_control",
                },
            )
        )
    recommendation = (sitting.delivery_state or {}).get("recommendations", {}).get(str(segment.id))
    await session.commit()
    return {
        **current,
        "lessonPreferences": lesson_choices(sitting),
        "availableFormats": available,
        "recommendedFormat": recommendation if recommendation in available else None,
    }


@router.put(
    "/lessons/{lesson_id}/progress",
    response_model=LessonProgressResponse,
    responses={**CONSENT_WITHDRAWN_RESPONSE, **LESSON_WITHDRAWN_RESPONSE},
)
async def save_lesson_progress(
    lesson_id: UUID,
    payload: ProgressWrite,
    principal: PrincipalDependency,
    session: DatabaseSession,
    request: Request,
    consent: StudentLearningConsent = None,
) -> dict[str, object]:
    del consent
    actor, _ = await _lesson_for_actor(lesson_id, principal, session)
    if actor.role != UserRole.STUDENT:
        raise HTTPException(status_code=403, detail="Student account required")
    # FOR NO KEY UPDATE serializes saves without blocking the foreign-key
    # checks of concurrent adaptation decisions and signal writes.
    await session.refresh(actor, with_for_update={"key_share": True})
    lesson_session = await session.get(LessonSession, payload.session_id)
    if (
        lesson_session is None
        or lesson_session.student_id != actor.id
        or lesson_session.lesson_id != lesson_id
    ):
        raise HTTPException(status_code=404, detail="Lesson session not found")
    progress = await session.scalar(
        select(LessonProgress).where(
            LessonProgress.student_id == actor.id,
            LessonProgress.lesson_id == lesson_id,
        )
    )
    if payload.assignment_id is not None:
        assignment = await session.get(LessonAssignment, payload.assignment_id)
        if (
            assignment is None
            or assignment.student_id != actor.id
            or assignment.lesson_id != lesson_id
            or assignment.status == "cancelled"
        ):
            raise HTTPException(404, detail={"code": "assignment_not_found"})
    if progress is not None and (progress.status == "completed" or progress.completed_at):
        # A late player save or review visit must never undo a completed lesson.
        progress.status = "completed"
        outcome_session = progress.session_id or lesson_session.id
        job = await session.get(PostLessonProcessing, outcome_session)
        mastered, revisit = await _check_in_outcome(session, outcome_session)
        result = await _derive_result_state(session, outcome_session)
        await session.commit()
        return {
            "lessonId": str(lesson_id),
            "status": "completed",
            "modulePosition": progress.module_position,
            "segmentPosition": progress.segment_position,
            "intelligence": {"status": job.status if job else "not_run"},
            "resultState": result,
            "reroute": None,
            "masteredConcepts": mastered,
            "revisitConcepts": revisit,
            "resultNote": _result_note(mastered, revisit),
            "checkPosition": progress.check_position,
            "checkResumableUntil": progress.check_resumable_until,
        }
    from nevo.intelligence.comprehension import cursor_index, require_gate

    # Leaving and saving the current location always remain possible. Only
    # forward navigation and completion require the earlier in-lesson checks.
    if payload.status == "completed":
        await require_gate(session, lesson_session, complete=True)
    elif payload.check_position is not None:
        await require_gate(session, lesson_session, complete=True)
    elif payload.status == "in_progress" and (
        {"segment_position", "module_position"} & payload.model_fields_set
    ):
        index = await cursor_index(
            session,
            lesson_id,
            payload.module_position
            if "module_position" in payload.model_fields_set
            else progress.module_position
            if progress
            else 0,
            payload.segment_position
            if "segment_position" in payload.model_fields_set
            else progress.segment_position
            if progress
            else 0,
        )
        await require_gate(session, lesson_session, index)
    elif payload.status == "exited" and progress:
        # Leaving cannot become an alternate forward-navigation write.
        payload.module_position = progress.module_position
        payload.segment_position = progress.segment_position
    if progress is None:
        progress = LessonProgress(
            student_id=actor.id,
            lesson_id=lesson_id,
            module_position=payload.module_position,
            segment_position=payload.segment_position,
        )
        session.add(progress)
    progress.session_id = payload.session_id
    if "assignment_id" in payload.model_fields_set:
        progress.assignment_id = payload.assignment_id
    if "module_position" in payload.model_fields_set:
        progress.module_position = payload.module_position
    if "segment_position" in payload.model_fields_set:
        progress.segment_position = payload.segment_position
    if "check_position" in payload.model_fields_set:
        progress.check_position = payload.check_position
        progress.check_resumable_until = (
            _end_of_day() if payload.check_position is not None else None
        )
    progress.status = payload.status
    # S128: no earlier-ideas check here; the session's open was the check.
    progress.started_at = progress.started_at or lesson_session.started_at
    lesson_session.exit_position = str(progress.segment_position)
    derived_result = await _derive_result_state(session, lesson_session.id)
    # A never-attempted lesson used to be reopened here; since the
    # comprehension gates (23 Oct) completing requires the in-lesson checks,
    # and whether a sitting counts is judged below, not by reopening it.
    if payload.status in {"completed", "exited"}:
        lesson_session.ended_at = lesson_session.ended_at or datetime.now(UTC)
        lesson_session.completion_status = LessonCompletionStatus(payload.status)
    # And then our own judgement, beside the app's claim rather than instead
    # of it. completion_status stays exactly what the player said; whether
    # the lesson counts towards a learner's profile is ours to decide, on
    # whether a check was taken and marked. Lydia, 22 November.
    from nevo.intelligence.finished_lessons import judge_finished

    await judge_finished(session, lesson_session)
    reroute: dict[str, object] | None = None
    if payload.status == "completed":
        from nevo.intelligence.learning_runtime import seed_completed_lesson_reviews

        await seed_completed_lesson_reviews(session, actor.id, lesson_session.id)
        progress.completed_at = datetime.now(UTC)
        assignment = (
            await session.get(LessonAssignment, payload.assignment_id)
            if payload.assignment_id
            else None
        )
        if assignment and assignment.student_id == actor.id:
            assignment.status = "completed"
            assignment.completed_at = datetime.now(UTC)
    # Final assessment measures outcomes; it cannot undo the in-lesson passes
    # or make completion conditional on the after-lesson score.
    intelligence: dict[str, object] = {"status": "not_run"}
    if payload.status == "completed":
        intelligence["status"] = await enqueue_post_lesson(
            session,
            session_id=lesson_session.id,
            student_id=actor.id,
            completed_at=lesson_session.ended_at,
        )
    mastered, revisit = await _check_in_outcome(session, lesson_session.id)
    await session.commit()
    return {
        "lessonId": str(lesson_id),
        "status": progress.status,
        "modulePosition": progress.module_position,
        "segmentPosition": progress.segment_position,
        "intelligence": intelligence,
        "resultState": derived_result,
        "reroute": reroute,
        "masteredConcepts": mastered,
        "revisitConcepts": revisit,
        "resultNote": _result_note(mastered, revisit),
        "checkPosition": progress.check_position,
        # A half-finished check is resumable for the rest of the day and no
        # longer. Stated rather than left to the client, so two tablets agree
        # on when it has lapsed. Ask B49.
        "checkResumableUntil": progress.check_resumable_until,
    }


def _end_of_day() -> datetime:
    """Midnight tonight, UTC. When a half-finished check stops resuming."""

    now = datetime.now(UTC)
    return datetime.combine(now.date(), time.max, tzinfo=UTC)


#: A concept counts as landed when the child got every question on it right.
#: Anything less is a revisit: "mostly right" on the idea the lesson was about
#: is not a reason to move on, and the child sees this sentence rather than a
#: score, so a near miss reading as a pass would be a lie told kindly.
async def _check_in_outcome(
    session: DatabaseSession, session_id: UUID
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """Group this session's check-in answers by concept. Ask B26.

    These three fields were in the contract and nothing ever set them, so the
    "From the check-in" part of the result screen has only ever shown sample
    content. Mastery cannot be worked out on the client - it has neither the
    answer key nor the other attempts - so it comes from here.
    """

    rows = list(
        await session.scalars(
            select(LessonQuestionAttempt).where(
                LessonQuestionAttempt.session_id == session_id,
                LessonQuestionAttempt.source == "checkpoint",
            )
        )
    )
    grouped: dict[tuple[str | None, str], dict[str, int]] = {}
    for row in rows:
        snapshot = row.question_snapshot or {}
        concept_id = snapshot.get("conceptId")
        # Humanised here, at the read, and not only where it is written: the
        # lessons already stored carry keys like conductorVsInsulator in them,
        # and Chidi read all five of Heat Transfer's on his result screen.
        # Doing it here fixes those lessons today rather than after a
        # backfill, and covers all three places the name surfaces -
        # masteredConcepts, the concepts needing another look, and the
        # sentence, since every one of them is derived from this list.
        name = readable_concept_name(snapshot.get("conceptName"))
        if not name:
            # No concept on the question, so nothing to attribute the answer
            # to. Counted nowhere rather than lumped under a made-up heading.
            continue
        key = (str(concept_id) if concept_id else None, name)
        tally = grouped.setdefault(key, {"asked": 0, "correct": 0})
        tally["asked"] += 1
        if row.correct:
            tally["correct"] += 1

    mastered: list[dict[str, object]] = []
    revisit: list[dict[str, object]] = []
    for (concept_id, name), tally in sorted(grouped.items(), key=lambda item: item[0][1]):
        outcome: dict[str, object] = {
            "conceptId": concept_id,
            "conceptName": name,
            "asked": tally["asked"],
            "correct": tally["correct"],
        }
        if tally["correct"] == tally["asked"]:
            mastered.append(outcome)
        else:
            revisit.append(outcome)
    return mastered, revisit


def _result_note(mastered: list[dict[str, object]], revisit: list[dict[str, object]]) -> str:
    """One sentence, derived from the lists so it cannot contradict them.

    Written to a child. It names what they have rather than what they lack,
    and where something needs another look it says so without ranking them
    against anybody.
    """

    if not mastered and not revisit:
        return ""
    kept = [str(item["conceptName"]) for item in mastered]
    again = [str(item["conceptName"]) for item in revisit]

    # Lydia's wording, 10 and 11 November, with "Today" dropped on 19 Dec
    # (S146): the sheet carries the lesson's date, so the line has to be
    # true whenever it is read. No same-day variant.
    #
    #   "You worked on {concepts}."
    #   "You worked on {concepts}. {concept} is one to come back to."
    #
    # {concepts} is every concept the check-in covered, not only the ones
    # that went well - a child worked on all of them, and which went well is
    # what the ticked rows beside this sentence are for. It used to name the
    # mastered ones only, so a child who missed something was told they had
    # worked on less than they had.
    covered = kept + again
    if not covered:
        return ""
    worked_on = f"You worked on {_join(covered)}."
    if not again:
        return worked_on
    if len(again) == 1:
        return f"{worked_on} {_starts_a_sentence(again[0])} is one to come back to."
    # Lydia has not given a form for two or more yet (Yinka is asking her).
    # Her own sentence inflected, rather than a new one invented here or -
    # worse - saying nothing, which would leave a child unable to tell which
    # of the concepts needs another look.
    return f"{worked_on} {_starts_a_sentence(_join(again))} are ones to come back to."


def _starts_a_sentence(name: str) -> str:
    """Capitalise a concept name that is about to open a sentence.

    Only when it is all lower case. str.capitalize() would lower the rest,
    turning "pH scale" into "Ph scale" and "ASCII Bit Width" into "Ascii bit
    width" - a child reading their own result screen should not see a
    quantity renamed. Most names are already capitalised; this is for the
    ones written in lower case.
    """
    if not name or not name.islower():
        return name
    return name[0].upper() + name[1:]


def _join(names: list[str]) -> str:
    if len(names) == 1:
        return names[0]
    return f"{', '.join(names[:-1])} and {names[-1]}"


@router.get("/students/me/dashboard", response_model=StudentDashboardResponse)
async def student_dashboard(
    request: Request,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> dict[str, object]:
    actor = await actor_user(session, principal)
    if actor.role != UserRole.STUDENT:
        raise HTTPException(status_code=403, detail="Student account required")
    from nevo.intelligence.learning_runtime import refresh_onboarding

    await refresh_onboarding(session, actor)
    await session.commit()
    enrolled_class = await session.scalar(
        select(Class)
        .join(StudentClassEnrollment, StudentClassEnrollment.class_id == Class.id)
        .where(
            StudentClassEnrollment.student_id == actor.id,
        )
        .order_by(StudentClassEnrollment.created_at)
        .limit(1)
    )
    age_band = coerce_band(actor.age_band, actor.date_of_birth) or band_for_year_group(
        enrolled_class.year_group if enrolled_class else None
    )
    individual = is_individual(actor)
    # An individual (/me) learner is never assigned anything, so they get no
    # assignments block at all - omitted, not empty (Yinka's contract point).
    # The service is fetched only for a school child: a /me learner has no
    # assignments, and their home must not depend on it (S121).
    items = (
        [] if individual else await assignments(principal, session, get_assignment_service(request))
    )
    due = [item for item in items if item["status"] != "completed"]
    progress = (
        await session.scalars(
            select(LessonProgress)
            .where(LessonProgress.student_id == actor.id)
            .order_by(LessonProgress.updated_at.desc())
        )
    ).all()
    recent = list(progress[:5])
    # One read for the five lessons rather than one each, so a library lesson
    # can appear under "Pick up where you left off" with its own name on it.
    # Asks B51 and B52.
    lessons = (
        {
            lesson.id: lesson
            for lesson in await session.scalars(
                select(Lesson).where(Lesson.id.in_([item.lesson_id for item in recent]))
            )
        }
        if recent
        else {}
    )
    outcomes: dict[UUID, tuple[list[dict[str, object]], list[dict[str, object]]]] = {}
    for item in recent:
        if item.session_id is not None:
            outcomes[item.session_id] = await _check_in_outcome(session, item.session_id)
    from nevo.intelligence.learning_runtime import ONBOARDING_MODULES, onboarding_modules
    from nevo.intelligence.progression import next_work

    ready = set(ONBOARDING_MODULES).issubset(onboarding_modules(actor.baseline_profile or {}))
    work = await next_work(session, actor) if ready else None
    # S147: a lesson part-way (any lesson, a library one included) is work
    # left, as "Pick up where you left off" shows it; and on /me, so is one
    # of the learner's own lessons not opened yet, which next_work reaches
    # only through its concepts.
    unfinished = any(item.status == "in_progress" for item in progress)
    if individual and not unfinished:
        from nevo.intelligence.learner_scope import available_lesson_ids

        unfinished = (
            await session.scalar(
                available_lesson_ids(actor, datetime.now(UTC))
                .where(
                    ~select(LessonProgress.id)
                    .where(
                        LessonProgress.student_id == actor.id,
                        LessonProgress.lesson_id == Lesson.id,
                    )
                    .exists()
                )
                .limit(1)
            )
            is not None
        )
    body = {
        "onboardingComplete": ready,
        "nextWork": work,
        # S85 (SCRUM-146, Lydia 21 Oct): the server says when there is
        # nothing to do. Onboarding done, nothing assigned left, and nothing
        # Nevo would choose next, review included.
        "caughtUp": ready and not due and work is None and not unfinished,
        "student": {
            "id": str(actor.id),
            "firstName": actor.first_name,
            "ageBand": age_band,
        },
        "assignments": due,
        "recentProgress": [
            {
                "lessonId": str(item.lesson_id),
                "status": item.status,
                "segmentPosition": item.segment_position,
                "updatedAt": item.updated_at,
                "completedAt": item.completed_at,
                "title": (lesson.title if (lesson := lessons.get(item.lesson_id)) else ""),
                "subject": lesson.subject if lesson else None,
                # The denominator segmentPosition is counted against, so a
                # client can draw a fraction without inventing a total.
                "segmentCount": lesson.segment_count or 0 if lesson else 0,
                "checkPosition": item.check_position,
                "checkResumableUntil": item.check_resumable_until,
                "masteredConcepts": outcomes.get(item.session_id, ([], []))[0],
                "revisitConcepts": outcomes.get(item.session_id, ([], []))[1],
                "resultNote": _result_note(*outcomes.get(item.session_id, ([], []))),
            }
            for item in recent
        ],
    }
    if individual:
        # Returned as a response so response_model cannot put the key back.
        shaped = StudentDashboardResponse.model_validate(body).model_dump(
            mode="json", by_alias=True, exclude={"assignments"}
        )
        return JSONResponse(shaped)
    return body


@router.get("/students/{student_id}/profile", response_model=StudentProfileResponse)
async def student_profile(
    student_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> dict[str, object]:
    from nevo.intelligence.finished_lessons import completed_lesson_count

    actor = await require_student_access(session, principal, student_id)
    # The deepest per-child view in the product. Held deliberately, by
    # somebody, and refused here rather than by hiding a menu item.
    if actor.role is not UserRole.TEACHER:
        await require_learning_support_if_admin(session, actor)
    student = await session.get(User, student_id)
    if student is None:
        raise HTTPException(status_code=404, detail="Student not found")
    profile = await session.scalar(
        select(LearnerProfile).where(LearnerProfile.learner_id == student_id)
    )
    flags = await session.scalar(
        select(func.count(AttentionFlag.id)).where(
            AttentionFlag.student_id == student_id,
            AttentionFlag.acknowledged_at.is_(None),
            AttentionFlag.resolved_at.is_(None),
        )
    )
    classes = list(
        await session.scalars(
            select(Class)
            .join(StudentClassEnrollment, StudentClassEnrollment.class_id == Class.id)
            .where(StudentClassEnrollment.student_id == student_id, Class.archived_at.is_(None))
            .order_by(Class.name)
        )
    )
    from nevo.db.models.teacher_assignment import TeacherClassAssignment

    viewer_teaches = classes and await session.scalar(
        select(TeacherClassAssignment.id)
        .where(
            TeacherClassAssignment.teacher_id == actor.id,
            TeacherClassAssignment.class_id.in_([item.id for item in classes]),
            TeacherClassAssignment.removed_at.is_(None),
        )
        .limit(1)
    )
    acknowledgements = []
    if await holds_learning_support(session, actor):
        from nevo.api.safety_retention import actionable_by_an_adult
        from nevo.db.models.safety import ContentSafetyEvent

        rows = await session.execute(
            select(ContentSafetyEvent, User)
            .outerjoin(User, User.id == ContentSafetyEvent.acknowledged_by)
            .where(
                ContentSafetyEvent.student_id == student_id,
                ContentSafetyEvent.school_id == actor.school_id,
                ContentSafetyEvent.action.in_(["block", "safeguard"]),
                ContentSafetyEvent.acknowledged_at.is_not(None),
                # The same rule as the safeguarding list itself: a name
                # finding on its own is not something an adult acts on, so it
                # does not appear on a child's profile either.
                actionable_by_an_adult(),
            )
            .order_by(ContentSafetyEvent.acknowledged_at.desc())
        )
        entries = rows.all()
        acknowledgements = [
            {
                "eventId": event.id,
                "acknowledgedAt": event.acknowledged_at,
                "acknowledgedBy": event.acknowledged_by,
                "acknowledgedByName": " ".join(
                    filter(None, (reviewer.first_name, reviewer.last_name))
                )
                if reviewer
                else None,
            }
            for event, reviewer in entries
        ]
        if entries:
            from nevo.safety.service import log_openings

            await log_openings(session, actor, [event.id for event, _ in entries], "profile")
    return {
        "student": {
            "id": str(student.id),
            "firstName": student.first_name,
            "lastName": student.last_name,
            # Derived where the stored value is absent or is a legacy age
            # string, so the dashboard can band the warm-up off this rather
            # than asking the child how old they are. Ask B5.
            "ageBand": coerce_band(student.age_band, student.date_of_birth),
        },
        "profile": (
            {
                "version": profile.version,
                "observedEventCount": profile.observed_event_count,
                "lastEvaluatedAt": profile.last_evaluated_at,
            }
            if profile
            else None
        ),
        "completedLessonCount": await completed_lesson_count(session, student_id),
        "openFlagCount": flags or 0,
        "safeguardingAcknowledgements": acknowledgements,
        "viewerTeaches": bool(viewer_teaches),
        "classNames": [item.name for item in classes],
        "classes": [
            {"id": item.id, "name": item.name, "yearGroup": item.year_group} for item in classes
        ],
    }


@router.get("/teachers/me/dashboard", response_model=TeacherDashboardResponse)
async def teacher_dashboard(
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> dict[str, object]:
    actor = await require_teacher_console_actor(session, principal)
    class_query = select(Class).where(Class.school_id == actor.school_id)
    from nevo.db.models.teacher_assignment import TeacherClassAssignment

    class_query = class_query.join(TeacherClassAssignment).where(
        TeacherClassAssignment.teacher_id == actor.id,
        TeacherClassAssignment.removed_at.is_(None),
    )
    classes = (await session.scalars(class_query.distinct().order_by(Class.name))).all()
    return {
        "teacher": {"id": str(actor.id), "firstName": actor.first_name},
        "classes": [
            {"id": str(item.id), "name": item.name, "yearGroup": item.year_group}
            for item in classes
        ],
    }


@router.post(
    "/connections/class-code",
    response_model=ConnectionResponse,
    status_code=status.HTTP_201_CREATED,
    # Either, not neither: the handler takes an optional principal and
    # behaves differently signed in, so a flat [] told a client the one
    # thing it must not conclude - that sending a bearer changes nothing.
    openapi_extra={"security": [{"HTTPBearer": []}, {}]},
)
async def connect_by_class_code(
    payload: ClassCodeConnectionRequest,
    principal: OptionalPrincipalDependency,
    session: DatabaseSession,
) -> dict[str, object]:
    query = select(Class)
    if payload.class_code:
        query = query.where(func.lower(Class.class_code) == payload.class_code.casefold())
    else:
        query = query.join(School, School.id == Class.school_id).where(
            Class.id == payload.class_id,
            func.lower(School.school_code) == (payload.school_code or "").casefold(),
        )
    school_class = await session.scalar(query.where(Class.archived_at.is_(None)))
    if school_class is None:
        raise HTTPException(status_code=404, detail="Class code not found")
    school = await session.get(School, school_class.school_id)
    if school is None:
        raise HTTPException(status_code=404, detail="School not found")

    if principal is None:
        token = secrets.token_urlsafe(32)
        expires_at = datetime.now(UTC) + timedelta(minutes=20)
        session.add(
            StudentOnboardingGrant(
                school_id=school.id,
                class_id=school_class.id,
                token_digest=hashlib.sha256(token.encode()).hexdigest(),
                expires_at=expires_at,
            )
        )
        await session.commit()
        return {
            "classId": school_class.id,
            "status": "onboarding_ready",
            "schoolCode": school.school_code,
            "onboardingToken": token,
            "expiresAt": expires_at,
        }

    student = await actor_user(session, principal)
    if student.role != UserRole.STUDENT:
        raise HTTPException(status_code=403, detail="Student account required")
    if school_class.school_id != student.school_id:
        raise HTTPException(status_code=404, detail="Class code not found")
    exists = await session.scalar(
        select(StudentClassEnrollment.id).where(
            StudentClassEnrollment.student_id == student.id,
            StudentClassEnrollment.class_id == school_class.id,
        )
    )
    if exists is None:
        session.add(StudentClassEnrollment(student_id=student.id, class_id=school_class.id))
    await session.commit()
    return {
        "classId": school_class.id,
        "status": "connected",
        "schoolCode": school.school_code,
    }


@router.get(
    "/lessons/{lesson_id}/offline-manifest",
    response_model=OfflineManifestResponse,
    responses=CONSENT_WITHDRAWN_RESPONSE,
)
async def read_offline_manifest(
    lesson_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    consent: StudentLearningConsent = None,
) -> dict[str, object]:
    """What a lesson would cost to keep, without keeping it. Ask B61.

    The Downloads screen shows a size on every row, and the only place a size
    existed was the response to POST /download - which records a download. So
    a size could not be shown until the child had already committed to one.

    A read, so it records nothing. The size is measured from the archive this
    describes rather than estimated, which costs a build per call: that is
    why this is per lesson and not a field on the list. A client wanting
    sizes for a page of lessons should ask for the ones it is about to show.
    """

    del consent
    _actor, _lesson = await _lesson_for_actor(lesson_id, principal, session)
    package = await _offline_package_payload(session, lesson_id, _actor)
    archive = _offline_archive(package, lesson_id)
    issued_at = datetime.now(UTC)
    return {
        "lessonId": str(lesson_id),
        "version": 1,
        "segmentCount": _segment_count(package),
        "generatedAt": issued_at.isoformat(),
        "expiresAt": (issued_at + timedelta(days=14)).isoformat(),
        # Same list the POST records, built from the same package. Added with
        # the field on the response model: a declared field with a default
        # would have made this route answer "no segments" rather than stay
        # silent, which is the worse of the two failures.
        "includedSegmentIds": [segment["id"] for segment in package["segments"]],
        "packageUrl": f"/api/v1/lessons/{lesson_id}/offline-package",
        "sizeBytes": len(archive),
        "files": ["lesson.json", "manifest.json"],
        "includesMedia": False,
    }


@router.get(
    "/lessons/{lesson_id}/offline-package.json",
    response_model=OfflinePackage,
    responses=CONSENT_WITHDRAWN_RESPONSE,
)
async def read_offline_package_json(
    lesson_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    consent: StudentLearningConsent = None,
) -> dict[str, object]:
    """lesson.json on its own, so a client can check it without unzipping.

    The spec described the archive's contents as "the lesson package" and
    nothing more, so the app had to validate it by guessing - and guessing
    LessonDetailResponse would have rejected a correct package, because this
    is a narrower and differently shaped thing. Ask B60.

    The same payload the archive carries, from the same builder, so the two
    cannot drift.
    """

    del consent
    actor, _ = await _lesson_for_actor(lesson_id, principal, session)
    return await _offline_package_payload(session, lesson_id, actor)


@router.post(
    "/lessons/{lesson_id}/download",
    response_model=OfflineDownloadResponse,
    responses=CONSENT_WITHDRAWN_RESPONSE,
)
async def create_offline_download(
    lesson_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    consent: StudentLearningConsent = None,
) -> dict[str, object]:
    del consent
    actor, _ = await _lesson_for_actor(lesson_id, principal, session)
    if actor.role != UserRole.STUDENT:
        raise HTTPException(status_code=403, detail="Student account required")
    record = await session.scalar(
        select(OfflineDownload).where(
            OfflineDownload.student_id == actor.id,
            OfflineDownload.lesson_id == lesson_id,
        )
    )
    package = await _offline_package_payload(session, lesson_id, actor)
    # Built here as well as on the GET, because a size the Downloads screen
    # can show has to be measured rather than estimated, and the only honest
    # measure is the archive itself. Ask B31.
    archive = _offline_archive(package, lesson_id)
    issued_at = datetime.now(UTC)
    manifest = {
        "lessonId": str(lesson_id),
        "version": 1,
        "segmentCount": _segment_count(package),
        "generatedAt": issued_at.isoformat(),
        "expiresAt": (issued_at + timedelta(days=14)).isoformat(),
        "includedSegmentIds": [segment["id"] for segment in package["segments"]],
        "packageUrl": f"/api/v1/lessons/{lesson_id}/offline-package",
        "sizeBytes": len(archive),
        "files": ["lesson.json", "manifest.json"],
        "includesMedia": False,
    }
    if record is None:
        record = OfflineDownload(
            student_id=actor.id,
            lesson_id=lesson_id,
            manifest=manifest,
        )
        session.add(record)
    else:
        record.manifest = manifest
    await session.commit()
    return {"id": str(record.id), "manifest": record.manifest}


class OfflineDownloadStatus(CamelResponse):
    id: UUID
    usable: bool
    reason: Literal["current", "expired", "safety_revoked"]
    checked_at: datetime
    expires_at: datetime


@router.get(
    "/offline-downloads/{download_id}/status",
    response_model=OfflineDownloadStatus,
    responses=CONSENT_WITHDRAWN_RESPONSE,
)
async def offline_download_status(
    download_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    consent: StudentLearningConsent = None,
) -> dict[str, object]:
    """The first online check must precede opening any cached lesson content."""
    del consent
    actor = await actor_user(session, principal)
    if actor.role != UserRole.STUDENT:
        raise HTTPException(status_code=403, detail="Student account required")
    record = await session.get(OfflineDownload, download_id)
    if record is None or record.student_id != actor.id:
        raise HTTPException(status_code=404, detail="Download not found")
    manifest = record.manifest or {}
    issued_at = (
        datetime.fromisoformat(manifest["generatedAt"])
        if manifest.get("generatedAt")
        else record.downloaded_at
    )
    if issued_at.tzinfo is None:
        issued_at = issued_at.replace(tzinfo=UTC)
    expires_at = issued_at + timedelta(days=14)
    now = datetime.now(UTC)
    held_ids = set(
        await session.scalars(
            select(LessonSegment.id).where(
                LessonSegment.lesson_id == record.lesson_id,
                LessonSegment.review_reasons.contains(["safety_hold"]),
            )
        )
    )
    included = manifest.get("includedSegmentIds")
    revoked = bool(held_ids) and (
        included is None or bool(held_ids.intersection(UUID(value) for value in included))
    )
    reason = "safety_revoked" if revoked else "expired" if now >= expires_at else "current"
    return {
        "id": record.id,
        "usable": reason == "current",
        "reason": reason,
        "checkedAt": now,
        "expiresAt": expires_at,
    }


def _segment_count(package: dict[str, object]) -> int:
    """How many segments the package holds, from an untyped payload."""

    segments = package.get("segments")
    return len(segments) if isinstance(segments, list) else 0


def _offline_archive(payload: dict[str, object], lesson_id: UUID) -> bytes:
    """The zip a client caches, built once and used by both routes.

    Two files: the lesson as JSON, and a manifest naming what is in the
    archive. Media is referenced rather than bundled, so this is the text of
    a lesson and not the whole of it - stated in the manifest so an offline
    client knows what it has.
    """

    output = BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr(
            "lesson.json",
            json.dumps(payload, ensure_ascii=True, default=str, separators=(",", ":")),
        )
        archive.writestr(
            "manifest.json",
            json.dumps(
                {
                    "lessonId": str(lesson_id),
                    "version": 1,
                    "files": ["lesson.json", "manifest.json"],
                    "includesMedia": False,
                },
                separators=(",", ":"),
            ),
        )
    return output.getvalue()


@router.get(
    "/lessons/{lesson_id}/offline-package",
    # Declared so the spec says what this returns. It was showing an untyped
    # empty object, which is not something a client can cache against: it is
    # a zip, and the shape inside it is the lesson package. Ask B31.
    response_class=Response,
    responses={
        **CONSENT_WITHDRAWN_RESPONSE,
        200: {
            "description": (
                "A zip holding lesson.json (the lesson package) and "
                "manifest.json. Media is referenced by URL, not bundled."
            ),
            "content": {"application/zip": {"schema": {"type": "string", "format": "binary"}}},
        },
    },
)
async def offline_package(
    lesson_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    consent: StudentLearningConsent = None,
) -> Response:
    actor, lesson = await _lesson_for_actor(lesson_id, principal, session)
    if actor.role != UserRole.STUDENT:
        raise HTTPException(status_code=403, detail="Student account required")
    payload = await _offline_package_payload(session, lesson_id, actor)
    content = _offline_archive(payload, lesson.id)
    filename = f"nevo-lesson-{lesson.id}.zip"
    return Response(
        content=content,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post(
    "/uploads/text",
    response_model=UploadCreatedResponse,
    status_code=status.HTTP_201_CREATED,
    responses=me_responses.UPLOAD,
)
async def staged_upload(
    payload: UploadRequest,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> dict[str, object]:
    """Text pasted into a box. A /me learner needs to send only sourceText (S179)."""

    actor = await _uploading_actor(session, principal)
    if len(payload.source_text.encode("utf-8")) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Lesson text exceeds 50 MB")
    if not has_lesson_text(payload.source_text):
        raise HTTPException(status_code=400, detail="No readable lesson text was found")
    return await _queue_upload(
        payload,
        actor=actor,
        session=session,
        source_content=payload.source_text.encode("utf-8"),
        content_type="text/plain; charset=utf-8",
        source_is_extracted_text=True,
    )


@router.post(
    "/uploads/photo",
    response_model=UploadCreatedResponse,
    status_code=status.HTTP_201_CREATED,
    responses={
        **me_responses.UPLOAD,
        413: {"description": "photo_too_large"},
        415: {"description": "photo_kind_not_accepted: image/jpeg, image/png or image/webp"},
        422: {
            "description": (
                "photo_missing; person_in_photo: not read, take another; "
                "photo_unreadable: take another; photo_not_used: the safety check "
                "stopped it and would again, so offer pasting the text"
            )
        },
        503: {"description": "photo_reader_unavailable: Nevo failed, not the photo; send it again"},
    },
)
async def staged_photo_upload(
    request: Request,
    principal: PrincipalDependency,
    session: DatabaseSession,
    gateway: AiGatewayDependency,
    scope: Annotated[str, Query(pattern="^(lesson|unit|term)$")] = "lesson",
    subject: Annotated[str | None, Query(max_length=120)] = None,
) -> dict[str, object]:
    """S179, /me only: a photographed page, as the request body.

    The body rather than a file field, because a file field is written to disk
    on its way in. The photo is held for the read and then gone; only the text
    Nevo read from it is kept, as the lesson's source.
    """

    from nevo.domain.ai_gateway.entities import MAX_IMAGE_BYTES, ProviderImage
    from nevo.me import page_photo

    if principal.account_type != "individual":
        raise HTTPException(status_code=403, detail={"code": "individual_account_required"})
    kind = (request.headers.get("content-type") or "").split(";")[0].strip().lower()
    if kind not in {"image/jpeg", "image/png", "image/webp"}:
        raise HTTPException(status_code=415, detail={"code": "photo_kind_not_accepted"})
    actor = await _uploading_actor(session, principal)
    # Before the photo goes anywhere: a guardian's consent, and a lesson left
    # this month. _queue_upload asks again when the lesson is really begun.
    try:
        await require_upload_allowed(session, actor)
    except UploadRefused as refusal:
        raise _upload_refusal(refusal) from refusal
    learner_id = actor.id
    # Lets go of the learner's upload lock and the connection while Nevo reads.
    await session.commit()
    held = bytearray()
    async for chunk in request.stream():
        held += chunk
        if len(held) > MAX_IMAGE_BYTES:
            raise HTTPException(status_code=413, detail={"code": "photo_too_large"})
    if not held:
        raise HTTPException(status_code=422, detail={"code": "photo_missing"})
    try:
        page = await page_photo.read_page(
            gateway,
            learner_id=learner_id,
            image=ProviderImage(data=bytes(held), media_type=kind),
            subject=subject,
        )
    except page_photo.PageNotRead as error:
        raise HTTPException(status_code=422, detail={"code": error.code}) from error
    except page_photo.PageReaderUnavailable as error:
        raise HTTPException(status_code=503, detail={"code": "photo_reader_unavailable"}) from error
    finally:
        held.clear()
    if not has_lesson_text(page):
        raise HTTPException(status_code=422, detail={"code": "photo_unreadable"})
    return await _queue_upload(
        UploadRequest(
            title="Photographed page",
            filename="photographed-page.txt",
            scope=scope,
            sourceText=page,
            subject=subject,
        ),
        actor=await _uploading_actor(session, principal),
        session=session,
        source_content=page.encode("utf-8"),
        content_type="text/plain; charset=utf-8",
        source_is_extracted_text=True,
    )


async def _uploading_actor(session: AsyncSession, principal: PrincipalDependency) -> User:
    """Who may start a lesson: a school's staff, or a /me learner for themselves."""

    if principal.account_type == "individual":
        # /me: a learner uploads for an audience of one. The gate is in
        # _queue_upload, where a new preparation actually begins.
        actor = await actor_user(session, principal)
        if actor.role is not UserRole.STUDENT:
            raise HTTPException(status_code=403, detail={"code": "student_required"})
        return actor
    return await require_school_actor(
        session,
        principal,
        roles={UserRole.TEACHER, UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN},
    )


def _same_school(actor: User):
    """The upload-job filter for this actor's own school, or for no school.

    For a /me learner the comparison is IS NULL, never = NULL, which would
    match nothing and succeed.
    """

    if actor.school_id is None:
        return UploadJob.school_id.is_(None)
    return UploadJob.school_id == actor.school_id


#: ME-K32: fewer distinct words than this is a scanner's mark, not a lesson.
MIN_DISTINCT_WORDS = 4


def has_lesson_text(text: str) -> bool:
    """Whether an upload has any text to make a lesson from.

    A phone scan has no text of its own, but some scanner apps print their
    name as real text on every page ("CamScanner", "Scanned with
    CamScanner"). That passed the empty check and became a lesson of the one
    word. Three distinct words or fewer is refused the same way as no text:
    before preparation starts, so it never counts against a learner's month.
    """

    return len(set(re.findall(r"[^\W\d_]+", text.casefold()))) >= MIN_DISTINCT_WORDS


def _failure_for(actor: User, job: UploadJob) -> str | None:
    """The failure text: a /me learner reads Lydia's sentence, not a teacher's."""

    if job.failure_reason and is_individual(actor):
        return COULD_NOT_PREPARE
    return for_reply(job.failure_reason, job.incident_id)


def _owns_upload(actor: User, job: UploadJob | None) -> bool:
    if job is None:
        return False
    if is_individual(actor):
        return job.school_id is None and job.requested_by_id == actor.id
    return job.school_id == actor.school_id


def _visible_uploads(actor: User):
    if is_individual(actor):
        return (UploadJob.school_id.is_(None)) & (UploadJob.requested_by_id == actor.id)
    return UploadJob.school_id == actor.school_id


async def _upload_actor(session: DatabaseSession, principal) -> User:
    if principal.account_type == "individual":
        return await actor_user(session, principal)
    return await require_school_actor(session, principal)


def _upload_refusal(refusal: UploadRefused) -> HTTPException:
    detail: dict[str, object] = {"code": refusal.code, "offer": refusal.offer}
    if refusal.guardian_contact is not None:
        detail["guardianContact"] = refusal.guardian_contact
    if refusal.confirming_tier is not None:
        detail["paymentConfirming"] = {"tier": refusal.confirming_tier}
    if (upgrade := refusal.upgrade_to) is not None:
        detail["upgradeTo"] = {
            "tier": upgrade.key,
            "lessonsPerMonth": upgrade.lessons_per_month,
            "priceNaira": upgrade.price_naira,
        }
    if refusal.usage is not None:
        detail["usage"] = {
            "used": refusal.usage.used,
            "allowance": refusal.usage.allowance,
            "resetsAt": (refusal.usage.resets_at.isoformat() if refusal.usage.resets_at else None),
            "tier": refusal.usage.tier.key,
        }
    return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=detail)


async def _queue_upload(
    payload: UploadRequest,
    *,
    actor: User,
    session: AsyncSession,
    source_content: bytes,
    content_type: str,
    source_is_extracted_text: bool,
) -> dict[str, object]:
    fingerprint = source_key(
        text=payload.source_text,
        title=payload.title,
        subject=payload.subject,
        source_type=payload.source_type.value,
        scope=payload.scope,
    )
    lock = int.from_bytes(
        hashlib.sha256(f"{actor.id}:{fingerprint}".encode()).digest()[:8], "big", signed=True
    )
    await session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock})
    reused = await find_reusable_upload(
        session,
        actor_id=actor.id,
        school_id=actor.school_id,
        scope=payload.scope,
        key=fingerprint,
        subject=payload.subject,
    )
    if reused is not None:
        await record_reused_media(session, reused)
        return reuse_response(reused)
    pending = await session.scalar(
        select(UploadJob)
        .where(
            UploadJob.requested_by_id == actor.id,
            _same_school(actor),
            UploadJob.scope == payload.scope,
            UploadJob.status == "processing",
            UploadJob.structure["sourceCacheKey"].astext == fingerprint,
        )
        .order_by(UploadJob.created_at.desc())
    )
    if pending is not None:
        return reuse_response(pending)
    if is_individual(actor):
        # The one tier gate (/me Phase 3): only a new preparation counts, so
        # a re-upload served from an earlier one above stays free.
        try:
            await require_upload_allowed(session, actor)
        except UploadRefused as refusal:
            raise _upload_refusal(refusal) from refusal
    job = UploadJob(
        school_id=actor.school_id,
        requested_by_id=actor.id,
        scope=payload.scope,
        filename=payload.filename,
        status="processing",
        stage=UploadStage.RECEIVING_FILE.value,
        structure={"sourceCacheKey": fingerprint},
    )
    upload_eta.start_run(job)
    session.add(job)
    await session.flush()
    session.add(
        UploadSourceBlob(
            upload_id=job.id,
            filename=payload.filename,
            content_type=content_type,
            content=source_content,
            parse_metadata={
                "title": payload.title,
                "sourceType": payload.source_type.value,
                "subject": payload.subject,
                "contentIsExtractedText": source_is_extracted_text,
                # /me: the parser releases flagged text to a learner's own
                # upload rather than holding it for a school (ruling A).
                **(
                    {"sourceMetadata": {"meAudience": "individual"}} if is_individual(actor) else {}
                ),
            },
        )
    )
    await session.commit()
    logger.info(
        "Upload queued upload=%s bytes=%s source_type=%s",
        job.id,
        len(source_content),
        payload.source_type.value,
    )
    eta = await upload_eta.estimate(session, job)
    upload_eta.note_estimate(job, eta)
    await session.commit()
    return {
        "uploadId": str(job.id),
        "status": job.status,
        "stage": job.stage,
        "timeEstimate": eta.as_response() if eta else None,
    }


@router.post(
    "/uploads",
    response_model=UploadCreatedResponse,
    status_code=status.HTTP_201_CREATED,
    responses=me_responses.UPLOAD,
)
async def staged_file_upload(
    principal: PrincipalDependency,
    session: DatabaseSession,
    file: LessonUpload,
    scope: UploadScope = "lesson",
    subject: UploadSubject = None,
) -> dict[str, object]:
    return await _ingest_one_file(
        file=file,
        filename=file.filename or "lesson.txt",
        scope=scope,
        subject=subject,
        principal=principal,
        session=session,
    )


async def _ingest_one_file(
    *,
    file: UploadFile,
    filename: str,
    scope: str,
    subject: str | None,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> dict[str, object]:
    """Parse one uploaded file into a staged upload job.

    Shared by the single-file and batch routes so both apply the same size
    limit, text extraction and source retention.
    """
    content = await file.read()
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Lesson file exceeds 50 MB")
    try:
        source_text = _extract_text(filename, content)
    except HTTPException:
        raise
    except Exception as error:
        raise HTTPException(status_code=400, detail="Could not read lesson file") from error
    if not has_lesson_text(source_text):
        raise HTTPException(status_code=400, detail="No readable lesson text was found")
    actor = await _uploading_actor(session, principal)
    reused = await find_reusable_upload(
        session,
        actor_id=actor.id,
        school_id=actor.school_id,
        scope=scope,
        content=content,
        subject=subject,
    )
    if reused is not None:
        await record_reused_media(session, reused)
        return reuse_response(reused)
    result = await _queue_upload(
        UploadRequest(
            title=_title_from_filename(filename),
            filename=filename,
            scope=scope,
            sourceType=_source_type(filename),
            sourceText=source_text,
            subject=subject,
        ),
        actor=actor,
        session=session,
        source_content=content,
        content_type=file.content_type or "application/octet-stream",
        source_is_extracted_text=False,
    )
    return result


@router.post(
    "/uploads/batch",
    response_model=BatchUploadResponse,
    status_code=status.HTTP_201_CREATED,
)
async def staged_batch_upload(
    principal: PrincipalDependency,
    session: DatabaseSession,
    files: BatchLessonUpload,
    scope: UploadScope = "lesson",
    subject: UploadSubject = None,
) -> dict[str, object]:
    """Ingest several lesson files in one request.

    Each file is parsed independently and reports its own outcome. A file that
    is too large or has no readable text is rejected on its own line rather
    than failing the whole batch, so the picker never has to guess which of a
    dozen files landed.
    """
    if not files:
        raise HTTPException(status_code=422, detail="At least one file is required")
    if len(files) > MAX_BATCH_UPLOAD_FILES:
        raise HTTPException(
            status_code=422,
            detail=f"A batch is limited to {MAX_BATCH_UPLOAD_FILES} files",
        )
    results: list[dict[str, object]] = []
    for file in files:
        filename = file.filename or "lesson.txt"
        try:
            result = await _ingest_one_file(
                file=file,
                filename=filename,
                scope=scope,
                subject=subject,
                principal=principal,
                session=session,
            )
        except HTTPException as error:
            results.append(
                {
                    "filename": filename,
                    "accepted": False,
                    "error": str(error.detail),
                    "reasonCode": failure_code(str(error.detail)),
                }
            )
        else:
            results.append({"filename": filename, "accepted": True, **result})
    accepted = sum(1 for item in results if item["accepted"])
    return {
        "uploads": results,
        "acceptedCount": accepted,
        "rejectedCount": len(results) - accepted,
    }


@router.post(
    "/uploads/import",
    response_model=UploadCreatedResponse,
    status_code=status.HTTP_201_CREATED,
)
async def import_cloud_file(
    payload: CloudImportRequest,
    principal: PrincipalDependency,
    session: DatabaseSession,
    request: Request,
) -> dict[str, object]:
    actor = await require_school_actor(
        session,
        principal,
        roles={UserRole.TEACHER, UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN},
    )
    sso = getattr(request.app.state, "sso_service", None)
    if not isinstance(sso, SsoService):
        raise HTTPException(status_code=503, detail="Cloud import is unavailable")
    provider = (
        SsoProvider.GOOGLE if payload.source_type == "google_drive" else SsoProvider.MICROSOFT
    )
    from nevo.sso import teacher_drive

    try:
        # S118: a teacher who connected their own account imports from it.
        own = await teacher_drive.token_for(session, sso, user_id=actor.id, provider=provider)
        if own:
            cloud_file = await teacher_drive.download_file(
                sso,
                school_id=actor.school_id,
                provider=provider,
                refresh=own,
                file_id=payload.file_id,
                drive_id=payload.drive_id,
            )
        else:
            cloud_file = await sso.download_file(
                school_id=actor.school_id,
                provider=provider,
                file_id=payload.file_id,
                drive_id=payload.drive_id,
            )
    except LookupError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    if len(cloud_file.content) > 50 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Cloud file exceeds 50 MB")
    source_text = _extract_text(cloud_file.filename, cloud_file.content)
    if not has_lesson_text(source_text):
        raise HTTPException(status_code=400, detail="No readable lesson text was found")
    result = await _queue_upload(
        UploadRequest(
            title=payload.title or _title_from_filename(cloud_file.filename),
            filename=cloud_file.filename,
            scope=payload.scope,
            sourceType=LessonSourceType(payload.source_type),
            sourceText=source_text,
            subject=payload.subject,
        ),
        actor=actor,
        session=session,
        source_content=cloud_file.content,
        content_type=cloud_file.content_type,
        source_is_extracted_text=False,
    )
    if result.get("reused"):
        return result
    return result


@router.post(
    "/uploads/{upload_id}/retry-pages",
    response_model=UploadRetryResponse,
    responses={
        409: {"description": "upload_already_processing, or the source is not a PDF"},
        404: {"description": "The upload or retained source was not found"},
    },
)
async def retry_upload_pages(
    upload_id: UUID,
    payload: RetryPagesRequest,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> dict[str, object]:
    actor = await require_school_actor(
        session,
        principal,
        roles={UserRole.TEACHER, UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN},
    )
    job = await session.get(UploadJob, upload_id)
    blob = await session.get(UploadSourceBlob, upload_id)
    if job is None or job.school_id != actor.school_id or blob is None:
        raise HTTPException(status_code=404, detail="Upload source was not found")
    if not blob.filename.casefold().endswith(".pdf"):
        raise HTTPException(status_code=409, detail="Page retry is available for PDF uploads")
    if job.status == "processing":
        raise HTTPException(
            status_code=409,
            detail={
                "code": "upload_already_processing",
                "message": "This upload is still being read.",
            },
        )
    pages = _extract_pdf_pages(blob.content, payload.page_numbers)
    if not pages:
        raise HTTPException(status_code=422, detail="None of those pages exist in the PDF")
    # Same reason as the first parse: re-reading pages is minutes of model
    # work, so the job records that it is running and the client polls.
    job.undo_stack = [*job.undo_stack, job.structure][-20:]
    job.status = "processing"
    job.stage = UploadStage.RECEIVING_FILE.value
    upload_eta.start_run(job)
    job.error_message = None
    job.failure_reason = None
    job.incident_id = None
    job.completed_at = None
    job.parse_lease_token = None
    job.parse_lease_until = None
    blob.parse_metadata = {
        "title": _title_from_filename(blob.filename),
        "sourceType": LessonSourceType.PDF.value,
        "contentIsExtractedText": False,
        "sourceMetadata": {
            "retryOfUploadId": str(upload_id),
            "retryPageNumbers": sorted(set(payload.page_numbers)),
        },
    }
    await session.commit()
    return {
        "uploadId": str(upload_id),
        "status": job.status,
        "stage": job.stage,
        "pagesRetried": sorted(set(payload.page_numbers)),
        "structure": job.structure,
    }


@router.post(
    "/uploads/{upload_id}/cancel",
    response_model=UploadCancelledResponse,
    responses={
        403: {"description": "School only: not the uploader, nor an admin"},
        404: {"description": "Upload not found"},
        409: {
            "description": "upload_not_processing: it is already ready, confirmed or failed, "
            "and status says which. upload_already_has_lesson: pages of an existing lesson "
            "are being read again."
        },
    },
)
async def cancel_staged_upload(
    upload_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> dict[str, object]:
    """Stop preparing an upload. Cancelling it twice is the same as once.

    The upload reads ``cancelled`` at once and leaves no lesson. It does not
    count against a /me learner's month.
    """

    actor = await _upload_actor(session, principal)
    # Locked, so a lesson that finishes at this moment is either ready
    # (refused below) or cancelled, never both.
    job = await session.get(UploadJob, upload_id, with_for_update=True)
    if job is None or not _owns_upload(actor, job):
        raise HTTPException(status_code=404, detail="Upload not found")
    if job.requested_by_id != actor.id and actor.role not in {
        UserRole.SENCO_ADMIN,
        UserRole.OTHER_ADMIN,
    }:
        raise HTTPException(status_code=403, detail="Only the uploader or an admin can cancel it")
    try:
        await cancel_upload(session, job)
    except NotCancellable as refusal:
        raise HTTPException(
            status_code=409, detail={"code": refusal.code, "status": job.status}
        ) from refusal
    await session.commit()
    logger.info("Upload cancelled upload=%s stage=%s", upload_id, job.stage)
    return {"uploadId": str(upload_id), "status": job.status}


def _title_of(job: UploadJob, titles: dict[UUID, str | None]) -> str | None:
    """The lesson's title, where this upload has landed one yet."""

    lesson_id = _uuid(job.structure.get("lessonId"))
    return titles.get(lesson_id) if lesson_id is not None else None


@router.get("/uploads/reason-codes", response_model=UploadReasonCatalogueResponse)
async def upload_reason_codes(principal: PrincipalDependency, session: DatabaseSession):
    await require_school_actor(
        session,
        principal,
        roles={UserRole.TEACHER, UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN},
    )
    return {"codes": list(UploadReasonCode), "fallbackCode": "unknown"}


def _upload_reason_code(job: UploadJob) -> UploadReasonCode | None:
    if job.status == "failed":
        return failure_code(job.error_message or job.failure_reason or "")
    if _failed_pages(job.structure):
        return UploadReasonCode.PARTIAL_READING
    return None


@router.get("/uploads", response_model=list[UploadStatusResponse])
async def upload_list(
    principal: PrincipalDependency,
    session: DatabaseSession,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    unsettled_only: Annotated[bool, Query(alias="unsettledOnly")] = False,
) -> list[dict[str, object]]:
    """Every recent upload for this school, in one request.

    A batch of twenty files was twenty polls every few seconds, because the
    batch response comes back before any title exists and the only way to ask
    was one upload at a time. One request answers for the whole screen.

    ``unsettledOnly`` returns just the ones still working, which is what a
    poll actually wants - a batch settles one file at a time and the finished
    ones do not need re-reading.
    """

    actor = await _upload_actor(session, principal)
    query = select(UploadJob).where(_visible_uploads(actor))
    if unsettled_only:
        query = query.where(UploadJob.status.in_(("pending", "processing")))
    jobs = (await session.scalars(query.order_by(UploadJob.created_at.desc()).limit(limit))).all()
    # Titles for the whole page in one query rather than one per upload, which
    # is the thing this route exists to stop.
    lesson_ids = [
        lesson_id
        for lesson_id in (_uuid(job.structure.get("lessonId")) for job in jobs)
        if lesson_id is not None
    ]
    titles: dict[UUID, str | None] = {}
    if lesson_ids:
        rows = await session.execute(
            select(Lesson.id, Lesson.title).where(Lesson.id.in_(lesson_ids))
        )
        titles = {lesson_id: title for lesson_id, title in rows.all()}  # noqa: C416
    estimates = {}
    for job in jobs:
        eta = await upload_eta.estimate(session, job)
        if eta is not None:
            estimates[job.id] = eta.as_response()
    return [
        {
            "id": str(job.id),
            "status": job.status,
            "stage": job.stage,
            "lessonTitle": _title_of(job, titles),
            "reviewReady": job.status in {"ready", "confirmed"},
            # Deliberately not the segments: this is the list, and a school
            # with twenty uploads of eleven segments each would be sending a
            # lesson's worth of body text to render a progress bar.
            "segments": [],
            **_needs_look(job.structure),
            "failedPages": _failed_pages(job.structure),
            "structure": job.structure,
            "error": job.error_message,
            "failureReason": _failure_for(actor, job),
            "reasonCode": _upload_reason_code(job),
            "incidentId": job.incident_id,
            "timeEstimate": estimates.get(job.id),
        }
        for job in jobs
    ]


@router.get("/uploads/{upload_id}", response_model=UploadStatusResponse)
async def upload_status(
    upload_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> dict[str, object]:
    actor = await _upload_actor(session, principal)
    job = await session.get(UploadJob, upload_id)
    if not _owns_upload(actor, job):
        raise HTTPException(status_code=404, detail="Upload not found")
    lesson_id = _uuid(job.structure.get("lessonId"))
    lesson = await session.get(Lesson, lesson_id) if lesson_id else None
    segments = (
        (
            await session.scalars(
                select(LessonSegment)
                .where(LessonSegment.lesson_id == lesson_id)
                .order_by(LessonSegment.sequence_order)
            )
        ).all()
        if lesson_id
        else []
    )
    from nevo.media_review.service import media_summary

    eta = await upload_eta.estimate(session, job) if job is not None else None
    return {
        "id": str(job.id),
        "status": job.status,
        "stage": job.stage,
        "reviewReady": job.status in {"ready", "confirmed"},
        "mediaPreparation": await media_summary(session, lesson_id) if lesson_id else None,
        "lessonTitle": lesson.title if lesson else None,
        "segments": [
            {
                "segmentKey": item.segment_key,
                "title": item.title,
                "contentType": item.content_type.value,
                "sequenceOrder": item.sequence_order,
                "estimatedMinutes": item.estimated_minutes,
                "needsReview": item.needs_review,
                **_uncertainty(item.review_reasons),
            }
            for item in segments
        ],
        **_needs_look(job.structure if job is not None else None),
        "structureSoFar": (
            (job.structure or {}).get("foundSoFar")
            if job is not None and job.status in {"pending", "processing"}
            else None
        ),
        "failedPages": _failed_pages(job.structure),
        "structure": job.structure,
        "error": job.error_message,
        "failureReason": _failure_for(actor, job),
        "reasonCode": _upload_reason_code(job),
        "incidentId": job.incident_id,
        "timeEstimate": eta.as_response() if eta else None,
    }


@router.put("/uploads/{upload_id}/structure", response_model=UploadStructureResponse)
async def update_upload_structure(
    upload_id: UUID,
    payload: UploadStructureWrite,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> dict[str, object]:
    actor = await require_school_actor(session, principal)
    job = await session.get(UploadJob, upload_id)
    if job is None or job.school_id != actor.school_id:
        raise HTTPException(status_code=404, detail="Upload not found")
    job.undo_stack = [*job.undo_stack, job.structure][-20:]
    job.structure = payload.structure.model_dump(by_alias=True, mode="json")
    await session.commit()
    return {"id": str(job.id), "structure": job.structure}


@router.post("/uploads/{upload_id}/undo", response_model=UploadStructureResponse)
async def undo_upload_structure(
    upload_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> dict[str, object]:
    actor = await require_school_actor(
        session, principal, roles={UserRole.TEACHER, UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN}
    )
    job = await session.get(UploadJob, upload_id)
    if job is None or job.school_id != actor.school_id:
        raise HTTPException(status_code=404, detail="Upload not found")
    if not job.undo_stack:
        raise HTTPException(status_code=409, detail="There are no upload changes to undo")
    history = list(job.undo_stack)
    job.structure = history.pop()
    job.undo_stack = history
    await session.commit()
    return {"id": str(job.id), "structure": job.structure, "canUndo": bool(history)}


async def _names_for(session: DatabaseSession, user_ids: set[UUID | None]) -> dict[UUID, str]:
    """Names for a page's worth of people, in one query.

    Returns nothing for an id it cannot resolve rather than a placeholder: a
    name that reaches a child attributed to a teacher has to be that
    teacher's, and "Nevo user" over a note from Mrs Adeyemi is worse than no
    name at all.
    """

    wanted = {user_id for user_id in user_ids if user_id is not None}
    if not wanted:
        return {}
    rows = await session.execute(
        select(User.id, User.first_name, User.last_name).where(User.id.in_(wanted))
    )
    named: dict[UUID, str] = {}
    for user_id, first_name, last_name in rows:
        name = " ".join(part for part in (first_name, last_name) if part).strip()
        if name:
            named[user_id] = name
    return named


async def _offline_package_payload(
    session: DatabaseSession, lesson_id: UUID, actor: User | None = None
) -> dict[str, object]:
    from nevo.intelligence.session_delivery import lesson_delivery_config

    config = (
        await lesson_delivery_config(session, actor, lesson_id)
        if actor and actor.role == UserRole.STUDENT
        else {}
    )
    sitting = (
        await session.scalar(
            select(LessonSession)
            .where(
                LessonSession.student_id == actor.id,
                LessonSession.lesson_id == lesson_id,
                LessonSession.completion_status == LessonCompletionStatus.IN_PROGRESS,
                LessonSession.ended_at.is_(None),
            )
            .order_by(LessonSession.started_at.desc())
            .limit(1)
        )
        if actor
        else None
    )
    recommendations = (sitting.delivery_state or {}).get("recommendations", {}) if sitting else {}
    from nevo.intelligence.format_memory import opening_source

    opening = (
        await opening_source(session, actor, sitting)
        if actor and actor.role == UserRole.STUDENT
        else None
    )
    lesson = await session.get(Lesson, lesson_id)
    modules = list(
        await session.scalars(
            select(LessonModule)
            .where(LessonModule.lesson_id == lesson_id)
            .order_by(LessonModule.sequence_order)
        )
    )
    segments = (
        await session.scalars(
            select(LessonSegment)
            .where(LessonSegment.lesson_id == lesson_id)
            .order_by(LessonSegment.sequence_order)
        )
    ).all()
    segments = [item for item in segments if "safety_hold" not in (item.review_reasons or ())]
    if lesson is None:
        raise HTTPException(status_code=404, detail="Lesson not found")
    from nevo.api.lesson_review import approved_check_ids, approved_level_ids

    reviewed_checks = await approved_check_ids(session, lesson_id)
    reviewed_levels = await approved_level_ids(session, lesson_id)
    modules = delivery_modules(lesson.id, segments, modules)
    # Built as a dict and then validated through OfflinePackage, so the shape
    # the spec publishes is the shape that actually ships. Ask B60.
    payload: dict[str, object] = {
        "id": str(lesson.id),
        "generatedAt": datetime.now(UTC),
        "expiresAt": datetime.now(UTC) + timedelta(days=14),
        "title": lesson.title,
        "version": str(lesson.parser_version),
        "modules": [
            {
                "id": str(module.id),
                "title": module.title,
                "sequenceOrder": module.sequence_order,
                "segmentIds": module.segment_ids,
                "segmentRecordIds": [
                    str(segment.id)
                    for key in module.segment_ids
                    for segment in segments
                    if key in {segment.segment_key, str(segment.id)}
                ],
                "recap": module.recap,
                "preview": module.preview,
            }
            for module in modules
        ],
        "recap": lesson.recap,
        "assessment": student_checkpoint_payloads(
            await assessment_with_concepts(session, lesson),
            segment_key="lesson-assessment",
            presentation_seed=str(actor.id),
            reviewed_question_ids={qid for sid, qid in reviewed_checks if sid == str(lesson.id)},
            reviewed_level_ids={qid for sid, qid in reviewed_levels if sid == str(lesson.id)},
        ),
        "segments": [
            {
                "id": str(item.id),
                "key": item.segment_key,
                "title": item.title,
                "body": item.body,
                "contentType": item.content_type.value,
                "readingChunks": item.reading_chunks or reading_chunks(item.segment_key, item.body),
                "readingGroups": reading_groups(
                    item.reading_chunks or reading_chunks(item.segment_key, item.body), config
                ),
                "sequenceOrder": item.sequence_order,
                "availableModalities": student_modalities(item),
                "availableFormats": student_modalities(item),
                "recommendedFormat": recommendations.get(str(item.id))
                if recommendations.get(str(item.id)) in student_modalities(item)
                else None,
                "primaryModality": segment_choice(sitting, item).get("modality")
                or opening_format(opening, item),
                "deliveryPreference": segment_choice(sitting, item) or None,
                "modalityVariants": {
                    "text": item.text_variant,
                    "visual": (
                        safety_reviewed_visual(item.visual_variant)
                        if "visual" in student_modalities(item)
                        else None
                    ),
                    "audio": item.audio_variant,
                    "interactive": student_activity(item),
                    "calculation": calculation_for_delivery(
                        item.calculation_variant, segment_id=item.id
                    ),
                },
                # Offline too: the point of the offline package is a lesson
                # that still adapts where there is no network, and an
                # adaptation that cannot reach its text is not one.
                "depthVariants": depth_payloads(
                    item.depth_variants, item.text_variant, for_student=True
                ),
                "comprehensionCheckpoints": student_checkpoint_payloads(
                    item.comprehension_checkpoints,
                    segment_key=item.segment_key,
                    presentation_seed=str(actor.id),
                    question_offset=item.sequence_order - 1,
                    reviewed_question_ids={
                        qid for sid, qid in reviewed_checks if sid == str(item.id)
                    },
                    reviewed_level_ids={qid for sid, qid in reviewed_levels if sid == str(item.id)},
                ),
            }
            for item in segments
        ],
    }
    versions: dict[str, str] = {}
    for question in payload["assessment"]:
        versions[f"assessment::{question['id']}"] = marking_key_version(question)
    for segment in payload["segments"]:
        segment_id = segment["id"]
        for question in segment["comprehensionCheckpoints"]:
            versions[f"checkpoint:{segment_id}:{question['id']}"] = marking_key_version(question)
    for segment in segments:
        variant = segment.calculation_variant or {}
        segment_id = str(segment.id)
        for step in variant.get("steps") or []:
            answer = _tap_answer(step) if step.get("input") == "tap" else step.get("answer")
            if answer is None:
                continue
            answer_type = (
                "numeric"
                if step.get("input") == "tap" or isinstance(answer, int | float)
                else "expression"
                if any(symbol in str(answer) for symbol in "+-*/=×÷")
                else "text"
            )
            question = {
                "id": str(step.get("stepId")),
                "answerKey": answer,
                "answerType": answer_type,
                "acceptedAnswers": []
                if step.get("input") == "tap"
                else step.get("acceptedAnswers") or step.get("accepted") or [],
            }
            versions[f"calculation:{segment_id}:{question['id']}"] = marking_key_version(question)
            if approved_calculation_support(step):
                for mini in step.get("miniSteps") or []:
                    if mini.get("answer") is None:
                        continue
                    answer = mini["answer"]
                    mini_type = (
                        "numeric"
                        if mini.get("input") in {"tap", "number"}
                        else "single_choice"
                        if mini.get("input") == "choice"
                        else "expression"
                        if any(symbol in str(answer) for symbol in "+-*/=×÷")
                        else "text"
                    )
                    mini_id = mini_step_question_id(segment.id, step.get("stepId"), mini.get("id"))
                    versions[f"calculation:{segment_id}:{mini_id}"] = marking_key_version(
                        {
                            "id": mini_id,
                            "answerKey": answer,
                            "answerType": mini_type,
                            "acceptedAnswers": mini.get("acceptedAnswers") or [],
                        }
                    )
        if variant.get("answer") is not None:
            answer = variant["answer"]
            versions[f"calculation:{segment_id}:{segment_id}"] = marking_key_version(
                {
                    "id": segment_id,
                    "answerKey": answer,
                    "answerType": "expression"
                    if any(symbol in str(answer) for symbol in "+-*/=×÷")
                    else "text",
                }
            )
    payload["markingKeyVersions"] = versions
    return OfflinePackage.model_validate(payload).model_dump(by_alias=True, mode="json")


def _upload_structure(parsed) -> dict[str, object]:
    """Shape a parse result for the structure review screen.

    ``lessons`` is the real structure: a unit or term upload can become
    several lessons. ``lessonId`` and ``modules`` mirror the first lesson so
    single-lesson clients written against the old shape keep working.
    """
    modules = [
        {
            "title": module.title,
            "sequenceOrder": position,
            "segmentIds": list(module.segment_keys),
            "recap": module.recap,
            "preview": module.preview,
        }
        for position, module in enumerate(getattr(parsed, "modules", ()), start=1)
    ]
    reason = no_modules_reason(len(parsed.segments), modules)
    lessons = [
        {
            "lessonId": str(parsed.lesson_id),
            "title": parsed.title,
            "sequenceOrder": 1,
            "modules": modules,
            "noModulesReason": reason,
            "segmentIds": [segment.segment_key for segment in parsed.segments]
            if not modules
            else [],
        }
    ]
    segment_rows = [
        {
            "segmentKey": str(item.segment_key),
            "title": item.title,
            "contentType": item.content_type.value,
            "sequenceOrder": item.sequence_order,
            "estimatedMinutes": item.estimated_minutes,
            "needsReview": item.needs_review,
            **_uncertainty(item.review_reasons),
        }
        for item in parsed.segments
    ]
    unsure = next((row for row in segment_rows if row["uncertain"]), None)
    for lesson in lessons:
        lesson["uncertain"] = unsure is not None
        lesson["uncertainReason"] = unsure["uncertainReason"] if unsure else None
    return {
        "title": parsed.title,
        "segments": segment_rows,
        "lessons": lessons,
        "lessonId": str(parsed.lesson_id),
        "modules": modules,
        "noModulesReason": reason,
        "reviewNotes": list(parsed.review_notes),
        "pageTotal": parsed.page_total,
    }


#: S153: the reasons Nevo can really tell, most telling first. Codes, not
#: sentences, so each is worded once in the app; never a confidence figure.
UNCERTAIN_REASONS = {
    "deterministic_parse_used": "section_not_formatted",
    "boundary_unclear": "boundary_unclear",
}


def _uncertainty(review_reasons: object) -> dict[str, object]:
    """S153: a section is uncertain when its text kept no structure, or the
    reading could not tell where it starts or ends."""

    reasons = set(review_reasons or ()) if isinstance(review_reasons, list | tuple) else set()
    code = next((code for raw, code in UNCERTAIN_REASONS.items() if raw in reasons), None)
    return {"uncertain": code is not None, "uncertainReason": code}


def _needs_look(structure: dict[str, object]) -> dict[str, object]:
    """S153: an upload needs a look when pages didn't come through or any
    section is uncertain. The codes, in a closed set, de-duplicated."""

    codes: list[str] = []
    if _failed_pages(structure):
        codes.append("pages_not_read")
    rows = structure.get("segments")
    for row in rows if isinstance(rows, list) else []:
        code = row.get("uncertainReason") if isinstance(row, dict) else None
        if isinstance(code, str) and code not in codes:
            codes.append(code)
    return {"needsLook": bool(codes), "needsLookReasons": codes}


def _failed_pages(structure: dict[str, object]) -> list[int]:
    direct = structure.get("failedPages")
    if isinstance(direct, list):
        return sorted({int(item) for item in direct if isinstance(item, int) and item > 0})
    notes = structure.get("reviewNotes")
    if not isinstance(notes, list):
        return []
    pages: set[int] = set()
    for note in notes:
        if not isinstance(note, dict) or note.get("code") not in {
            "page_text_missing",
            "page_extraction_failed",
        }:
            continue
        values = note.get("pageNumbers")
        if isinstance(values, list):
            pages.update(item for item in values if isinstance(item, int) and item > 0)
    return sorted(pages)


def _extract_pdf_pages(content: bytes, page_numbers: list[int]) -> list[SourcePage]:
    from pypdf import PdfReader

    try:
        reader = PdfReader(BytesIO(content))
    except Exception as error:
        raise HTTPException(status_code=400, detail="Could not read PDF pages") from error
    pages: list[SourcePage] = []
    for page_number in sorted(set(page_numbers)):
        if page_number < 1 or page_number > len(reader.pages):
            continue
        text = reader.pages[page_number - 1].extract_text() or ""
        pages.append(SourcePage(page_number=page_number, text=text))
    return pages


@router.post(
    "/uploads/{upload_id}/confirm",
    response_model=UploadConfirmedResponse,
    responses={
        409: {
            "description": "removed_section_has_learner_work: a section left out of every "
            "lesson has a child's paper work on it, so nothing was confirmed."
        }
    },
)
async def confirm_upload(
    upload_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> dict[str, object]:
    """Turn a reviewed upload into lessons.

    A unit or term upload parses into one lesson; the teacher splits it in the
    review screen by editing ``structure.lessons``. Confirm honours that: the
    first entry keeps the original lesson, and each additional entry becomes a
    new lesson with the segments the teacher assigned to it moved across.
    """
    actor = await _upload_actor(session, principal)
    job = await session.get(UploadJob, upload_id)
    if not _owns_upload(actor, job):
        raise HTTPException(status_code=404, detail="Upload not found")
    root_lesson_id = job.structure.get("lessonId")
    if not root_lesson_id:
        raise HTTPException(status_code=409, detail="Upload has no parsed lesson")
    root_id = UUID(str(root_lesson_id))
    root_lesson = await session.get(Lesson, root_id)
    if root_lesson is None:
        raise HTTPException(status_code=409, detail="Upload has no parsed lesson")

    entries = _structure_lessons(job.structure)
    segments = {
        item.segment_key: item
        for item in (
            await session.scalars(select(LessonSegment).where(LessonSegment.lesson_id == root_id))
        ).all()
    }
    edited_segments = job.structure.get("segments")
    if isinstance(edited_segments, list):
        for edited in edited_segments:
            if not isinstance(edited, dict):
                continue
            segment = segments.get(str(edited.get("segmentKey") or ""))
            title = edited.get("title")
            if segment is not None and isinstance(title, str) and title.strip():
                segment.title = title.strip()
    await session.execute(delete(LessonModule).where(LessonModule.lesson_id == root_id))

    lesson_ids: list[UUID] = []
    pending_module_segments: list[tuple[LessonModule, list[str]]] = []
    # Before anything is renumbered: a removed section still holds its old
    # position, and the kept ones moving into it would collide.
    claimed_keys = {key for entry in entries for key in _entry_keys(entry, entries, segments)}
    await _drop_removed_sections(session, entries, segments, claimed_keys)
    for index, entry in enumerate(entries):
        modules = [item for item in entry.get("modules", []) if isinstance(item, dict)]
        entry_id = _uuid(entry.get("lessonId"))
        if entry_id == root_id or (index == 0 and entry_id is None):
            lesson = root_lesson
        else:
            # No id, or an id we do not own: this entry is a new lesson and the
            # server mints it. Position in lessonIds is how the caller matches
            # it back.
            lesson = Lesson(
                school_id=root_lesson.school_id,
                title=str(entry.get("title") or f"{root_lesson.title} ({index + 1})"),
                source_type=root_lesson.source_type,
                status=root_lesson.status,
                subject=root_lesson.subject,
                created_by_user_id=root_lesson.created_by_user_id,
            )
            session.add(lesson)
            await session.flush()
        edited_title = entry.get("title")
        if not edited_title and index == 0:
            edited_title = job.structure.get("title")
        if isinstance(edited_title, str) and edited_title.strip():
            lesson.title = edited_title.strip()
        lesson_ids.append(lesson.id)

        claimed = [segments[key] for key in _entry_keys(entry, entries, segments)]
        for position, segment in enumerate(claimed, start=1):
            segment.lesson_id = lesson.id
            segment.sequence_order = position
        # Counts are denormalised onto the lesson, so they have to follow the
        # segments to whichever lesson they were moved into.
        lesson.segment_count = len(claimed)
        lesson.review_segment_count = sum(1 for item in claimed if item.needs_review)
        lesson.estimated_minutes = sum(item.estimated_minutes for item in claimed)

        for module in modules:
            module_row = LessonModule(
                id=uuid4(),
                lesson_id=lesson.id,
                title=str(module.get("title") or "Module"),
                recap=module.get("recap"),
                preview=module.get("preview"),
                sequence_order=int(module.get("sequenceOrder") or 1),
                segment_ids=(
                    list(segment_ids)
                    if isinstance((segment_ids := module.get("segmentIds")), list)
                    else []
                ),
            )
            session.add(module_row)
            pending_module_segments.append((module_row, module_row.segment_ids))

    # These rows are referenced by lesson_segments.module_id. Flush their
    # inserts before assigning those foreign keys; without this boundary,
    # SQLAlchemy may batch segment updates ahead of the module inserts.
    await session.flush()
    for module_row, segment_keys in pending_module_segments:
        for key in segment_keys:
            if key in segments:
                segments[key].module_id = module_row.id

    job.status = "confirmed"
    job.stage = UploadStage.READY_TO_ASSIGN.value
    await session.commit()
    return {
        "lessonId": str(lesson_ids[0]),
        "lessonIds": [str(item) for item in lesson_ids],
        "status": job.status,
    }


def _entry_keys(
    entry: dict[str, object], entries: list[dict[str, object]], segments: dict[str, LessonSegment]
) -> list[str]:
    """The sections one lesson of a confirmed upload claims, in order."""

    def listed(item: dict[str, object]) -> list[object]:
        value = item.get("segmentIds")
        return value if isinstance(value, list) else []

    raw = entry.get("modules")
    modules = [item for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []
    keys: list[object] = (
        [key for module in modules for key in listed(module)]
        if modules
        else listed(entry) or (list(segments) if len(entries) == 1 else [])
    )
    return [key for key in keys if isinstance(key, str) and key in segments]


async def _drop_removed_sections(
    session: DatabaseSession,
    entries: list[dict[str, object]],
    segments: dict[str, LessonSegment],
    claimed_keys: set[str],
) -> None:
    """A section the teacher removed in the structure editor is gone (S68).

    The editor removes a section by leaving it out of every lesson's
    segmentIds. Confirm used to move only what was listed, so a removed
    section stayed on the first lesson at its old position and reached
    children. Only when the teacher sent the lists: a structure without them
    (an older console) keeps every section, as before. A section with a
    child's paper work on it is refused rather than deleting that work;
    attempts survive deletion with no section, so they do not block it.
    """

    from nevo.db.models.paper_work import PaperWorkEvidence

    def listed(item: dict[str, object]) -> bool:
        return isinstance(item.get("segmentIds"), list)

    def modules(entry: dict[str, object]) -> list[object]:
        value = entry.get("modules")
        return value if isinstance(value, list) else []

    explicit = any(
        listed(entry)
        or any(isinstance(module, dict) and listed(module) for module in modules(entry))
        for entry in entries
    )
    removed = [item for key, item in segments.items() if key not in claimed_keys]
    if not explicit or not removed:
        return
    ids = [item.id for item in removed]
    if await session.scalar(
        select(PaperWorkEvidence.id).where(PaperWorkEvidence.segment_id.in_(ids)).limit(1)
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "removed_section_has_learner_work",
                "message": "A section you removed has children's work on it, so it was kept.",
            },
        )
    await session.execute(delete(LessonSegment).where(LessonSegment.id.in_(ids)))
    await session.flush()
    for key in [key for key in segments if key not in claimed_keys]:
        del segments[key]


def _structure_lessons(structure: dict[str, object]) -> list[dict[str, object]]:
    """The lessons a confirmed upload should produce.

    Falls back to the single-lesson shape when a client has not sent
    ``lessons``, so an older console keeps working unchanged.
    """
    entries = structure.get("lessons")
    if isinstance(entries, list) and entries:
        lessons = [item for item in entries if isinstance(item, dict)]
        if lessons:
            return lessons
    modules = structure.get("modules")
    return [
        {
            "lessonId": structure.get("lessonId"),
            "modules": modules if isinstance(modules, list) else [],
        }
    ]


def _uuid(value: object) -> UUID | None:
    """Parse an identifier that may be absent or malformed, without raising."""
    try:
        return UUID(str(value))
    except (TypeError, ValueError):
        return None
