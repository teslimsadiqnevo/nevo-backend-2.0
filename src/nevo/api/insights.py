from datetime import datetime
from typing import Annotated, Any, Literal, cast
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field, JsonValue
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.api.auth import PrincipalDependency
from nevo.api.dependencies import DatabaseSession
from nevo.api.learning_support import require_learning_support_if_admin
from nevo.api.product_common import (
    require_class_access,
    require_school_actor,
    require_student_access,
    require_teacher_console_actor,
    require_teacher_console_class,
    require_teaching_access,
)
from nevo.api.response_models import (
    AdaptationResponse,
    CamelResponse,
    ClassInsightsNarrativeResponse,
    ConversationEvidenceResponse,
    EngineConfigResponse,
    HelpCategoryCatalogueResponse,
    LessonClassProgressResponse,
    MisconceptionResponse,
    PulseThresholdsResponse,
    SessionStateResponse,
    StudentProgressResponse,
    StudentSessionDetailResponse,
    StudentSessionListResponse,
    TeacherHomeResponse,
    TransformationMetricsResponse,
)
from nevo.domain.accounts.vocabulary import UserRole
from nevo.domain.ask_nevo.vocabulary import AskNevoQuestionCategory
from nevo.domain.intelligence.pulse import PULSE_BANDS, PULSE_NO_DATA_LABEL
from nevo.insights.service import InsightsService

router = APIRouter(prefix="/api", tags=["intelligence"])


def get_insights_service(request: Request) -> InsightsService:
    service = getattr(request.app.state, "insights_service", None)
    if not isinstance(service, InsightsService):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "insights_service_unavailable",
                "message": "Insights are temporarily unavailable.",
            },
        )
    return service


InsightsServiceDependency = Annotated[InsightsService, Depends(get_insights_service)]


@router.get("/intelligence/pulse-thresholds", response_model=PulseThresholdsResponse)
async def pulse_thresholds(principal: PrincipalDependency, session: DatabaseSession):
    await require_school_actor(
        session,
        principal,
        roles={UserRole.TEACHER, UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN},
    )
    return {
        "bands": [
            {
                "code": code,
                "minimumInclusive": minimum,
                "maximum": maximum,
                "maximumInclusive": maximum == 100,
                "label": label,
            }
            for code, minimum, maximum, label in PULSE_BANDS
        ],
        "noDataLabel": PULSE_NO_DATA_LABEL,
    }


@router.get("/intelligence/help-categories", response_model=HelpCategoryCatalogueResponse)
async def help_categories(principal: PrincipalDependency, session: DatabaseSession):
    await require_school_actor(
        session,
        principal,
        roles={UserRole.TEACHER, UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN},
    )
    return {"codes": list(AskNevoQuestionCategory), "fallbackCode": "general"}


@router.get("/v1/teachers/me/home", response_model=TeacherHomeResponse)
async def teacher_home(
    principal: PrincipalDependency,
    session: DatabaseSession,
    service: InsightsServiceDependency,
) -> dict[str, object]:
    actor = await require_teacher_console_actor(session, principal)
    body = await service.teacher_home(school_id=actor.school_id, teacher_id=actor.id)
    body["goodToKnow"] = await _good_to_know(session, actor.id)
    return body


async def _good_to_know(session: AsyncSession, teacher_id: UUID) -> str | None:
    """S110: the engine's one line for home, or null for no card."""

    from nevo.insights.teacher_lines import TEACHER_LINES_ON, good_to_know

    if not TEACHER_LINES_ON:
        return None
    from datetime import UTC, timedelta

    from sqlalchemy import func, select

    from nevo.db.models.account import StudentClassEnrollment
    from nevo.db.models.frontend_support import Concept
    from nevo.db.models.mastery import StudentConceptScheduling
    from nevo.db.models.teacher_assignment import TeacherClassAssignment

    week = datetime.now(UTC) + timedelta(days=7)
    rows = await session.execute(
        select(Concept.name, func.count(func.distinct(StudentConceptScheduling.student_id)))
        .join(Concept, Concept.id == StudentConceptScheduling.concept_id)
        .join(
            StudentClassEnrollment,
            StudentClassEnrollment.student_id == StudentConceptScheduling.student_id,
        )
        .join(
            TeacherClassAssignment,
            TeacherClassAssignment.class_id == StudentClassEnrollment.class_id,
        )
        .where(
            TeacherClassAssignment.teacher_id == teacher_id,
            TeacherClassAssignment.removed_at.is_(None),
            StudentConceptScheduling.next_review_due <= week,
        )
        .group_by(Concept.name)
    )
    return good_to_know({str(name): int(count) for name, count in rows.tuples()})


@router.get(
    "/v1/lessons/{lesson_id}/class-progress",
    response_model=LessonClassProgressResponse,
)
async def lesson_class_progress(
    lesson_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    service: InsightsServiceDependency,
    class_id: Annotated[UUID, Query(alias="classId")],
) -> dict[str, object]:
    actor = await require_teacher_console_actor(session, principal)
    await require_class_access(session, actor, class_id)
    await require_teacher_console_class(session, actor, class_id)
    payload = await service.lesson_class_progress(
        lesson_id=lesson_id, class_id=class_id, school_id=actor.school_id
    )
    if payload is None:
        raise HTTPException(status_code=404, detail="Lesson not found")
    payload["recentFormatOnThisMaterial"] = await recent_format_on_material(
        session, lesson_id, class_id
    )
    return payload


#: S111: the window the format read looks back over, and the fewest sections
#: it will speak from.
FORMAT_WINDOW_DAYS = 30
FORMAT_MIN_SECTIONS = 5


async def recent_format_on_material(
    session: AsyncSession, lesson_id: UUID, class_id: UUID
) -> dict[str, object] | None:
    """Which format has been carrying this material's sections (S111).

    About the material, never a child (Lydia, 16 Nov): it counts sections
    of this lesson worked by this class in the window, by the format each
    was in, and how many of them landed (a check in that section answered
    right). Nothing is stored or returned per learner. A section with no
    format chosen was in text, the default. Null below five sections.
    """

    from datetime import UTC, timedelta

    from sqlalchemy import select

    from nevo.db.models.account import StudentClassEnrollment
    from nevo.db.models.product import LessonQuestionAttempt
    from nevo.db.models.signal_event import LessonSession

    window_end = datetime.now(UTC)
    window_start = window_end - timedelta(days=FORMAT_WINDOW_DAYS)
    sittings = {
        row.id: row
        for row in await session.scalars(
            select(LessonSession)
            .join(
                StudentClassEnrollment,
                StudentClassEnrollment.student_id == LessonSession.student_id,
            )
            .where(
                StudentClassEnrollment.class_id == class_id,
                LessonSession.lesson_id == lesson_id,
                LessonSession.started_at >= window_start,
            )
        )
    }
    if not sittings:
        return None
    landed: dict[tuple[UUID, UUID], bool] = {}
    for attempt in await session.scalars(
        select(LessonQuestionAttempt).where(
            LessonQuestionAttempt.session_id.in_(list(sittings)),
            LessonQuestionAttempt.segment_id.is_not(None),
        )
    ):
        key = (attempt.session_id, cast(UUID, attempt.segment_id))
        landed[key] = landed.get(key, False) or attempt.correct is True
    counts: dict[str, list[int]] = {}
    for (sitting_id, segment_id), did_land in landed.items():
        delivery = cast(dict[str, Any], sittings[sitting_id].delivery_state or {})
        choices = cast(dict[str, Any], delivery.get("segmentChoices") or {})
        choice = cast(dict[str, Any], choices.get(str(segment_id)) or {})
        lesson_wide = cast(dict[str, Any], delivery.get("lessonPreferences") or {})
        modality = str(choice.get("modality") or lesson_wide.get("modality") or "text")
        worked_and_landed = counts.setdefault(modality, [0, 0])
        worked_and_landed[0] += 1
        worked_and_landed[1] += int(did_land)
    if sum(worked for worked, _ in counts.values()) < FORMAT_MIN_SECTIONS:
        return None
    ranked = sorted(counts.items(), key=lambda item: (-item[1][1], -item[1][0], item[0]))
    by_format = [
        {"format": name, "sectionsWorked": worked, "sectionsLanded": done}
        for name, (worked, done) in ranked
    ]
    return {
        "format": by_format[0]["format"],
        "byFormat": by_format,
        "windowStart": window_start,
        "windowEnd": window_end,
    }


@router.get(
    "/v1/students/{student_id}/sessions",
    response_model=StudentSessionListResponse,
)
async def student_sessions(
    student_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    service: InsightsServiceDependency,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, object]:
    """A child's sittings, newest first.

    The detail read below has always been correct and was unreachable: its
    session id appeared on nothing a teacher could already hold, so a panel
    that opens from a list had no list to open from.
    """
    await require_teaching_access(session, principal, student_id)
    body = await service.student_sessions(student_id=student_id, limit=limit, offset=offset)
    from nevo.insights.teacher_lines import TEACHER_LINES_ON, sitting_note

    for row in cast(list[dict[str, object]], body["sessions"]):
        row["note"] = None
        if TEACHER_LINES_ON:
            from nevo.api.product_learning import _check_in_outcome

            kept, again = await _check_in_outcome(session, UUID(str(row["sessionId"])))
            row["note"] = sitting_note(
                [str(item["conceptName"]) for item in [*kept, *again]],
                [str(item["conceptName"]) for item in again],
            )
    return body


@router.get(
    "/v1/students/{student_id}/sessions/{session_id}",
    response_model=StudentSessionDetailResponse,
)
async def student_session_detail(
    student_id: UUID,
    session_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    service: InsightsServiceDependency,
) -> dict[str, object]:
    await require_teaching_access(session, principal, student_id)
    outcome, payload = await service.student_session_detail(
        student_id=student_id, session_id=session_id
    )
    if outcome == "session_not_found":
        raise HTTPException(status_code=404, detail="Lesson session not found")
    if outcome == "lesson_not_found":
        raise HTTPException(status_code=404, detail="Lesson not found for this session")
    assert payload is not None
    return payload


@router.get(
    "/v1/classes/{class_id}/insights",
    response_model=ClassInsightsNarrativeResponse,
)
async def class_insights_narrative(
    class_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    service: InsightsServiceDependency,
) -> dict[str, object]:
    actor = await require_teacher_console_actor(session, principal)
    await require_class_access(session, actor, class_id)
    await require_teacher_console_class(session, actor, class_id)
    payload = await service.class_insights_narrative(class_id=class_id)
    if payload is None:
        raise HTTPException(status_code=404, detail="Class not found")
    return payload


@router.get("/session/state/{student_id}", response_model=SessionStateResponse)
async def session_state(
    student_id: UUID,
    principal: PrincipalDependency,
    service: InsightsServiceDependency,
    session_id: Annotated[UUID | None, Query(alias="sessionId")] = None,
) -> SessionStateResponse:
    """Everything a lesson needs at the moment it starts. Ask B24.

    Architecture v3.0 specifies this read and it was never built, so a client
    opening a lesson fetched the engine configuration, the accommodations and
    the consent gate separately and hoped the three agreed. One read now, from
    one moment, so they cannot disagree.

    A child with no baseline yet gets ``configured: false`` and the engine's
    defaults rather than nulls, because a lesson has to be able to start.
    """

    if principal.role != UserRole.STUDENT or principal.user_id != student_id:
        raise HTTPException(status_code=404, detail="Student configuration not found")
    outcome, payload = await service.session_state(student_id=student_id, session_id=session_id)
    if outcome == "student_not_found":
        raise HTTPException(status_code=404, detail="Student not found")
    if outcome == "session_not_found":
        raise HTTPException(404, detail="Lesson session not found")
    assert payload is not None
    return SessionStateResponse(**payload)


@router.get("/engine-config/student/{student_id}", response_model=EngineConfigResponse)
async def engine_config(
    student_id: UUID,
    principal: PrincipalDependency,
    service: InsightsServiceDependency,
) -> dict[str, object]:
    if principal.role != UserRole.STUDENT or principal.user_id != student_id:
        raise HTTPException(status_code=404, detail="Student configuration not found")
    payload = await service.engine_config(student_id=student_id)
    if payload is None:
        raise HTTPException(status_code=404, detail="Student not found")
    return payload


@router.get("/adaptations/student/{student_id}", response_model=list[AdaptationResponse])
async def student_adaptations(
    student_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    service: InsightsServiceDependency,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[dict[str, object]]:
    actor = await require_student_access(session, principal, student_id)
    await require_learning_support_if_admin(session, actor)
    return await service.student_adaptations(student_id=student_id, limit=limit)


@router.get(
    "/conversation-evidence/student/{student_id}",
    response_model=ConversationEvidenceResponse,
)
async def conversation_evidence(
    student_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    service: InsightsServiceDependency,
    days: Annotated[int, Query(ge=1, le=365)] = 30,
) -> dict[str, object]:
    await require_student_access(session, principal, student_id)
    return await service.conversation_evidence(student_id=student_id, days=days)


@router.get("/misconceptions/class/{class_id}", response_model=list[MisconceptionResponse])
async def class_misconceptions(
    class_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    service: InsightsServiceDependency,
    minimum_students: Annotated[int, Query(alias="minimumStudents", ge=3, le=50)] = 3,
) -> list[dict[str, object]]:
    await require_class_access(session, principal, class_id)
    return await service.class_misconceptions(class_id=class_id, minimum_students=minimum_students)


@router.get("/transformation-metrics", response_model=TransformationMetricsResponse)
async def transformation_metrics(
    principal: PrincipalDependency,
    session: DatabaseSession,
    service: InsightsServiceDependency,
    scope: Literal["student", "cohort", "school"] = Query(default="school"),
    student_id: Annotated[UUID | None, Query(alias="studentId")] = None,
    cohort_id: Annotated[UUID | None, Query(alias="cohortId")] = None,
) -> dict[str, object]:
    actor = await require_school_actor(session, principal)
    student_ids = await _scope_students(
        scope, student_id, cohort_id, actor, principal, session, service
    )
    return await service.transformation_metrics(
        school_id=actor.school_id, scope=scope, student_ids=student_ids
    )


@router.get("/students/{student_id}/progress", response_model=StudentProgressResponse)
async def student_progress(
    student_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    service: InsightsServiceDependency,
) -> dict[str, object]:
    await require_teaching_access(session, principal, student_id)
    body = await service.student_progress(
        student_id=student_id, subject=None, student_view=principal.role == "student"
    )
    return await _with_lesson_markers(session, student_id, body)


@router.get("/students/{student_id}/progress/{subject}", response_model=StudentProgressResponse)
async def student_subject_progress(
    student_id: UUID,
    subject: str,
    principal: PrincipalDependency,
    session: DatabaseSession,
    service: InsightsServiceDependency,
) -> dict[str, object]:
    await require_teaching_access(session, principal, student_id)
    body = await service.student_progress(
        student_id=student_id, subject=subject, student_view=principal.role == "student"
    )
    return await _with_lesson_markers(session, student_id, body)


#: A sitting longer than this was left open, not worked through; it counts
#: up to this much.
SITTING_CAP_SECONDS = 2 * 60 * 60


def lesson_pace(minutes_spent: float, estimated_minutes: int) -> str | None:
    """How a finished lesson's time compares with its plan (S86).

    Named against the lesson's plan, never as a speed of the child.
    """

    if estimated_minutes <= 0 or minutes_spent <= 0:
        return None
    ratio = minutes_spent / estimated_minutes
    if ratio < 0.75:
        return "quicker_than_planned"
    if ratio > 1.5:
        return "longer_than_planned"
    return "about_as_planned"


async def _with_lesson_markers(
    session: AsyncSession, student_id: UUID, body: dict[str, object]
) -> dict[str, object]:
    """S86: time spent, pace and Nevo's note for each lesson row."""

    from sqlalchemy import select

    from nevo.api.product_learning import _check_in_outcome, _result_note
    from nevo.db.models.content import Lesson
    from nevo.db.models.signal_event import LessonSession

    rows = cast(list[dict[str, object]], body.get("lessons") or [])
    ids = [UUID(str(row["lessonId"])) for row in rows]
    if not ids:
        return body
    estimates = dict(
        (
            await session.execute(
                select(Lesson.id, Lesson.estimated_minutes).where(Lesson.id.in_(ids))
            )
        )
        .tuples()
        .all()
    )
    spent: dict[UUID, float] = {}
    latest: dict[UUID, LessonSession] = {}
    for sitting in await session.scalars(
        select(LessonSession)
        .where(LessonSession.student_id == student_id, LessonSession.lesson_id.in_(ids))
        .order_by(LessonSession.started_at)
    ):
        lesson_id = cast(UUID, sitting.lesson_id)
        if sitting.ended_at is not None:
            seconds = (sitting.ended_at - sitting.started_at).total_seconds()
            spent[lesson_id] = spent.get(lesson_id, 0.0) + min(
                max(seconds, 0.0), SITTING_CAP_SECONDS
            )
        latest[lesson_id] = sitting
    for row in rows:
        lesson_id = UUID(str(row["lessonId"]))
        minutes = round(spent[lesson_id] / 60, 1) if lesson_id in spent else None
        estimate = int(estimates.get(lesson_id) or 0)
        row["minutesSpent"] = minutes
        row["estimatedMinutes"] = estimate or None
        row["pace"] = (
            lesson_pace(minutes, estimate)
            if minutes is not None and row.get("status") == "completed"
            else None
        )
        last = latest.get(lesson_id)
        row["note"] = (
            _result_note(*await _check_in_outcome(session, last.id)) or None
            if last is not None
            else None
        )
    return body


async def _scope_students(
    scope,
    student_id: UUID,
    cohort_id: UUID,
    actor,
    principal,
    session: AsyncSession,
    service: InsightsService,
) -> list[UUID] | None:
    if scope == "student":
        if student_id is None:
            raise HTTPException(status_code=422, detail="studentId is required for student scope")
        await require_student_access(session, principal, student_id)
        return [student_id]
    if scope == "cohort":
        if cohort_id is None:
            raise HTTPException(status_code=422, detail="cohortId is required for cohort scope")
        await require_class_access(session, actor, cohort_id)
        return await service.cohort_student_ids(class_id=cohort_id)
    return None


class MarkOverrideWrite(BaseModel):
    """A teacher's decision to change how one answer was marked."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    correct: bool
    #: Required, and not a formality. A mark changed with no reason is
    #: indistinguishable from a mistake, and the person who most needs it is
    #: whoever reads the record months later - a parent asking, or the
    #: teacher themself. T12 / SCRUM-350.
    reason: str = Field(min_length=3, max_length=500)


class MarkOverrideResponse(CamelResponse):
    attempt_id: UUID
    #: What the machine said, kept so the correction can always be read
    #: against what it replaced.
    previous_correct: bool | None
    corrected_to: bool
    reason: str
    corrected_by_id: UUID
    corrected_by_name: str | None = None
    occurred_at: datetime


@router.post(
    "/v1/students/{student_id}/attempts/{attempt_id}/mark",
    response_model=MarkOverrideResponse,
    status_code=status.HTTP_201_CREATED,
    responses={
        403: {"description": "teacher_required when the actor is not school staff"},
        404: {"description": "attempt_not_found, including when it is another child's"},
        409: {"description": "mark_unchanged when the mark is already what was asked for"},
    },
)
async def correct_a_mark(
    student_id: UUID,
    attempt_id: UUID,
    payload: MarkOverrideWrite,
    principal: PrincipalDependency,
    session: DatabaseSession,
    service: InsightsServiceDependency,
) -> dict[str, object]:
    """Change how one answer was marked, and record who decided.

    An answer can be right in a way a comparison cannot see - a child writes
    "half" where the key says 0.5 - so a teacher has to be able to correct
    it. This is also the one write where an adult changes the record of what
    a child did, so the correction is appended rather than applied silently:
    the attempt carries the new mark so mastery and every report read the
    truth, and the override row keeps the machine's mark, the teacher, the
    time and the reason.

    Not available to a child or a parent. A child correcting their own mark
    is the end of the mastery estimate meaning anything.
    """
    actor = await require_student_access(session, principal, student_id)
    if actor.role not in {UserRole.TEACHER, UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN}:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "teacher_required",
                "message": "Only a teacher or an administrator can change a mark.",
            },
        )
    outcome = await service.correct_a_mark(
        student_id=student_id,
        attempt_id=attempt_id,
        correct=payload.correct,
        reason=payload.reason,
        teacher_id=actor.id,
        teacher_name=(
            " ".join(part for part in (actor.first_name, actor.last_name) if part) or None
        ),
    )
    if outcome.status == "attempt_not_found":
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "attempt_not_found"},
        )
    if outcome.status == "mark_unchanged":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "mark_unchanged",
                "message": "That answer is already marked that way.",
            },
        )
    assert outcome.record is not None
    record = outcome.record
    return {
        "attemptId": str(record.attempt_id),
        "previousCorrect": record.previous_correct,
        "correctedTo": record.corrected_to,
        "reason": record.reason,
        "correctedById": str(record.corrected_by_id),
        "correctedByName": record.corrected_by_name,
        "occurredAt": record.occurred_at,
    }


AttemptSource = Literal["checkpoint", "assessment", "calculation"]


class StaffAttemptRead(CamelResponse):
    id: UUID
    question_id: str
    segment_id: UUID | None = None
    source: AttemptSource
    attempt_number: int
    #: The question as the child was shown it, held answer fields removed.
    question: dict[str, object]
    #: The key the answer was marked against, for the teacher deciding
    #: whether the mark was fair. Never on a child's read.
    answer_key: JsonValue = None
    #: What the child answered, exactly as submitted. A typed paper-work pass
    #: carries {"typedPaperWorkEvidenceId": ...} here instead (S38).
    answer: JsonValue
    #: Nevo's own mark, before any teacher changed it. Null when Nevo could
    #: not mark it.
    nevo_correct: bool | None
    #: The mark as it stands now, after the latest override if there is one.
    correct: bool | None
    verification_status: Literal["server_verified", "unverified"]
    submitted_at: datetime
    #: The newest teacher correction, or null when nobody changed the mark.
    latest_override: MarkOverrideResponse | None = None


class StaffSessionAttemptsRead(CamelResponse):
    student_id: UUID
    session_id: UUID
    lesson_id: UUID | None = None
    #: In the order they were answered.
    attempts: list[StaffAttemptRead]


@router.get(
    "/v1/students/{student_id}/sessions/{session_id}/attempts",
    response_model=StaffSessionAttemptsRead,
    responses={
        403: {"description": "teacher_required when the actor is not school staff"},
        404: {"description": "Student not found, or session_not_found for another child's"},
    },
)
async def staff_session_attempts(
    student_id: UUID,
    session_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    service: InsightsServiceDependency,
) -> StaffSessionAttemptsRead:
    """Every answer a child gave in one sitting, for the teacher who may correct a mark.

    S23. The read behind POST .../attempts/{attemptId}/mark (L67): the
    question as asked, the child's answer, Nevo's mark, the mark now, and the
    latest correction with who made it and why. Same access as the write.
    """
    actor = await require_student_access(session, principal, student_id)
    if actor.role not in {UserRole.TEACHER, UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN}:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "teacher_required",
                "message": "Only a teacher or an administrator can read a child's answers here.",
            },
        )
    data = await service.staff_session_attempts(student_id=student_id, session_id=session_id)
    if data is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail={"code": "session_not_found"}
        )
    return StaffSessionAttemptsRead(
        student_id=student_id,
        session_id=session_id,
        lesson_id=cast(UUID | None, data["lesson_id"]),
        attempts=[StaffAttemptRead(**attempt) for attempt in data["attempts"]],
    )
