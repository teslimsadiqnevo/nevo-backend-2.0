from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal, cast
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field, JsonValue
from sqlalchemy import func, select

from nevo.api.auth import PrincipalDependency
from nevo.api.dependencies import DatabaseSession
from nevo.api.learning_support import require_learning_support_if_admin
from nevo.api.product_common import (
    require_class_access,
    require_school_actor,
    require_student_access,
    require_teacher_console_actor,
    require_teacher_console_class,
)
from nevo.api.response_models import (
    AdaptationResponse,
    CamelResponse,
    ClassInsightsNarrativeResponse,
    ConversationEvidenceResponse,
    EngineConfig,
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
from nevo.content_parsing.concept_names import readable_concept_name
from nevo.db.models.account import Class, ConsentRecord, StudentClassEnrollment, User
from nevo.db.models.ask_nevo import AskNevoInteraction
from nevo.db.models.attention_flag import AttentionFlag
from nevo.db.models.content import ContentParseRun, Lesson, LessonSegment
from nevo.db.models.frontend_support import Concept, LessonAssignment
from nevo.db.models.mark_override import LessonMarkOverride
from nevo.db.models.mastery import StudentConceptMastery
from nevo.db.models.product import LessonProgress, LessonQuestionAttempt
from nevo.db.models.signal_event import LessonSession, SignalEvent
from nevo.db.models.teacher_assignment import TeacherClassAssignment
from nevo.domain.accounts.vocabulary import ConsentStatus, UserRole
from nevo.domain.ask_nevo.vocabulary import AskNevoQuestionCategory
from nevo.domain.consent.vocabulary import REQUIRED_LEARNING_CONSENT
from nevo.domain.intelligence.pulse import PULSE_BANDS, PULSE_NO_DATA_LABEL, pulse_label
from nevo.domain.intelligence.vocabulary import AccommodationType, ClassInsightState
from nevo.domain.signal_events.vocabulary import LessonCompletionStatus, SignalEventType

#: What the engine needs before it will call a week settled rather than
#: unexamined. One learner's quiet week says nothing about a class, and a
#: single session says nothing about anybody - so below either of these the
#: honest answer is that it does not know yet.
SESSIONS_FOR_A_PATTERN = 3
LEARNERS_FOR_A_PATTERN = 2

router = APIRouter(prefix="/api", tags=["intelligence"])

HELP_SEEKING_CATEGORY_LABELS = {
    AskNevoQuestionCategory.LESSON_HELP.value: "Lesson help",
    AskNevoQuestionCategory.PROFILE_PATTERN.value: "Learning patterns",
    AskNevoQuestionCategory.CLASS_PLANNING.value: "Class planning",
    AskNevoQuestionCategory.FAMILY_MESSAGE.value: "Family communication",
    AskNevoQuestionCategory.FLAG_REVIEW.value: "Recent changes",
    AskNevoQuestionCategory.GENERAL.value: "General help",
}

ADAPTATION_EVENTS = {
    SignalEventType.SIMPLIFY_TRIGGER,
    SignalEventType.EXPAND_TRIGGER,
    SignalEventType.SLOWER_TRIGGER,
    SignalEventType.MODALITY_SUGGESTION_ACCEPTED,
    SignalEventType.MODALITY_MANUAL_SWITCH,
    SignalEventType.MODALITY_SWITCH_OUTCOME,
    SignalEventType.ADAPTATION_SUPPRESSED,
}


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
) -> dict[str, object]:
    actor = await require_teacher_console_actor(session, principal)
    class_query = select(Class).where(
        Class.school_id == actor.school_id,
        Class.archived_at.is_(None),
    )
    class_query = class_query.join(TeacherClassAssignment).where(
        TeacherClassAssignment.teacher_id == actor.id,
        TeacherClassAssignment.removed_at.is_(None),
    )
    classes = (await session.scalars(class_query.distinct().order_by(Class.name))).all()
    class_ids = [item.id for item in classes]
    enrollment_rows = (
        await session.execute(
            select(StudentClassEnrollment.class_id, StudentClassEnrollment.student_id).where(
                StudentClassEnrollment.class_id.in_(class_ids)
            )
        )
    ).all()
    students_by_class: dict[UUID, set[UUID]] = {item.id: set() for item in classes}
    for class_id, student_id in enrollment_rows:
        students_by_class[class_id].add(student_id)
    student_ids = {student_id for _, student_id in enrollment_rows}
    since = datetime.now(UTC) - timedelta(days=30)
    lesson_sessions = (
        await session.scalars(
            select(LessonSession).where(
                LessonSession.student_id.in_(student_ids),
                LessonSession.started_at >= since,
            )
        )
    ).all()
    signal_events = (
        await session.scalars(
            select(SignalEvent)
            .where(
                SignalEvent.student_id.in_(student_ids),
                SignalEvent.timestamp >= since,
            )
            .order_by(SignalEvent.timestamp.desc())
            .limit(10_000)
        )
    ).all()
    pulse = [
        _class_pulse(
            school_class,
            students_by_class[school_class.id],
            lesson_sessions,
            signal_events,
        )
        for school_class in classes
    ]
    return {
        "classLearningPulse": pulse,
        "recentActivity": await _teacher_recent_activity(
            session,
            school_id=actor.school_id,
            class_ids=class_ids,
            student_ids=student_ids,
        ),
    }


@router.get(
    "/v1/lessons/{lesson_id}/class-progress",
    response_model=LessonClassProgressResponse,
)
async def lesson_class_progress(
    lesson_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    class_id: Annotated[UUID, Query(alias="classId")],
) -> dict[str, object]:
    actor = await require_teacher_console_actor(session, principal)
    await require_class_access(session, actor, class_id)
    await require_teacher_console_class(session, actor, class_id)
    lesson = await session.get(Lesson, lesson_id)
    if lesson is None or lesson.school_id != actor.school_id:
        raise HTTPException(status_code=404, detail="Lesson not found")
    student_ids = set(
        (
            await session.scalars(
                select(StudentClassEnrollment.student_id).where(
                    StudentClassEnrollment.class_id == class_id
                )
            )
        ).all()
    )
    assigned_ids = set(
        (
            await session.scalars(
                select(LessonAssignment.student_id).where(
                    LessonAssignment.lesson_id == lesson_id,
                    LessonAssignment.student_id.in_(student_ids),
                    LessonAssignment.status != "cancelled",
                )
            )
        ).all()
    )
    if assigned_ids:
        student_ids = assigned_ids
    # S1: when the class got it, and how many have finished it.
    opened_at = await session.scalar(
        select(
            func.min(func.coalesce(LessonAssignment.available_from, LessonAssignment.assigned_at))
        ).where(
            LessonAssignment.lesson_id == lesson_id,
            LessonAssignment.student_id.in_(student_ids),
            LessonAssignment.status != "cancelled",
        )
    )
    finished = int(
        await session.scalar(
            select(func.count(func.distinct(LessonSession.student_id))).where(
                LessonSession.lesson_id == lesson_id,
                LessonSession.student_id.in_(student_ids),
                LessonSession.verified_complete_at.is_not(None),
            )
        )
        or 0
    )
    segments = (
        await session.scalars(
            select(LessonSegment)
            .where(LessonSegment.lesson_id == lesson_id)
            .order_by(LessonSegment.sequence_order)
        )
    ).all()
    session_ids = set(
        (
            await session.scalars(
                select(LessonSession.id).where(
                    LessonSession.lesson_id == lesson_id,
                    LessonSession.student_id.in_(student_ids),
                )
            )
        ).all()
    )
    events = (
        await session.scalars(select(SignalEvent).where(SignalEvent.session_id.in_(session_ids)))
    ).all()
    rows = _segment_progress_rows(segments, events, len(student_ids))
    timed_rows = [item for item in rows if item["averageTimeSeconds"] is not None]
    slowest = max(timed_rows, key=lambda item: item["averageTimeSeconds"]) if timed_rows else None
    return {
        "lessonId": str(lesson_id),
        "classId": str(class_id),
        "assignedStudentCount": len(student_ids),
        "finishedStudentCount": finished,
        "openedAt": opened_at,
        "segments": rows,
        "slowestSegmentId": slowest["segmentId"] if slowest else None,
        "slowdownNote": slowest["note"] if slowest else None,
    }


@router.get(
    "/v1/students/{student_id}/sessions",
    response_model=StudentSessionListResponse,
)
async def student_sessions(
    student_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, object]:
    """A child's sittings, newest first.

    The detail read below has always been correct and was unreachable: its
    session id appeared on nothing a teacher could already hold, so a panel
    that opens from a list had no list to open from.
    """
    await require_student_access(session, principal, student_id)
    bounded_limit = min(max(limit, 1), 100)
    bounded_offset = max(offset, 0)

    total = int(
        await session.scalar(
            select(func.count(LessonSession.id)).where(LessonSession.student_id == student_id)
        )
        or 0
    )
    rows = (
        await session.execute(
            select(LessonSession, Lesson)
            .join(Lesson, Lesson.id == LessonSession.lesson_id)
            .where(LessonSession.student_id == student_id)
            .order_by(LessonSession.started_at.desc(), LessonSession.id.desc())
            .limit(bounded_limit)
            .offset(bounded_offset)
        )
    ).all()

    signal_counts: dict[UUID, int] = {
        session_id: int(count)
        for session_id, count in (
            await session.execute(
                select(SignalEvent.session_id, func.count(SignalEvent.id))
                .where(
                    SignalEvent.session_id.in_([lesson_session.id for lesson_session, _ in rows])
                )
                .group_by(SignalEvent.session_id)
            )
        ).all()
    }

    sessions = []
    for lesson_session, lesson in rows:
        sitting = int(
            await session.scalar(
                select(func.count(LessonSession.id)).where(
                    LessonSession.student_id == student_id,
                    LessonSession.lesson_id == lesson.id,
                    LessonSession.started_at <= lesson_session.started_at,
                )
            )
            or 1
        )
        sessions.append(
            {
                "sessionId": str(lesson_session.id),
                "lessonId": str(lesson.id),
                "lessonTitle": lesson.title,
                "occurredAt": lesson_session.started_at,
                "endedAt": lesson_session.ended_at,
                "completionStatus": lesson_session.completion_status,
                "exitPosition": lesson_session.exit_position,
                "sitting": sitting,
                "signalCount": int(signal_counts.get(lesson_session.id, 0)),
            }
        )

    return {
        "studentId": str(student_id),
        "sessions": sessions,
        "total": total,
        "limit": bounded_limit,
        "offset": bounded_offset,
    }


@router.get(
    "/v1/students/{student_id}/sessions/{session_id}",
    response_model=StudentSessionDetailResponse,
)
async def student_session_detail(
    student_id: UUID,
    session_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> dict[str, object]:
    await require_student_access(session, principal, student_id)
    lesson_session = await session.get(LessonSession, session_id)
    if lesson_session is None or lesson_session.student_id != student_id:
        raise HTTPException(status_code=404, detail="Lesson session not found")
    lesson = (
        await session.get(Lesson, lesson_session.lesson_id)
        if lesson_session.lesson_id is not None
        else None
    )
    if lesson is None:
        raise HTTPException(status_code=404, detail="Lesson not found for this session")
    segments = (
        await session.scalars(
            select(LessonSegment)
            .where(LessonSegment.lesson_id == lesson.id)
            .order_by(LessonSegment.sequence_order)
        )
    ).all()
    events = (
        await session.scalars(
            select(SignalEvent)
            .where(SignalEvent.session_id == lesson_session.id)
            .order_by(SignalEvent.timestamp)
        )
    ).all()
    sittings = int(
        await session.scalar(
            select(func.count(LessonSession.id)).where(
                LessonSession.student_id == student_id,
                LessonSession.lesson_id == lesson.id,
                LessonSession.started_at <= lesson_session.started_at,
            )
        )
        or 1
    )
    return {
        "sessionId": str(lesson_session.id),
        "lessonId": str(lesson.id),
        "lessonTitle": lesson.title,
        "occurredAt": lesson_session.started_at,
        "sittings": sittings,
        "narrative": _session_narrative(lesson_session, sittings),
        "sections": _student_session_sections(segments, events, sittings),
    }


@router.get(
    "/v1/classes/{class_id}/insights",
    response_model=ClassInsightsNarrativeResponse,
)
async def class_insights_narrative(
    class_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> dict[str, object]:
    actor = await require_teacher_console_actor(session, principal)
    await require_class_access(session, actor, class_id)
    await require_teacher_console_class(session, actor, class_id)
    school_class = await session.get(Class, class_id)
    if school_class is None:
        raise HTTPException(status_code=404, detail="Class not found")
    student_ids = set(
        (
            await session.scalars(
                select(StudentClassEnrollment.student_id).where(
                    StudentClassEnrollment.class_id == class_id
                )
            )
        ).all()
    )
    since = datetime.now(UTC) - timedelta(days=7)
    sessions = (
        await session.scalars(
            select(LessonSession).where(
                LessonSession.student_id.in_(student_ids),
                LessonSession.started_at >= since,
            )
        )
    ).all()
    session_ids = [item.id for item in sessions]
    events = (
        await session.scalars(select(SignalEvent).where(SignalEvent.session_id.in_(session_ids)))
    ).all()
    completed = sum(item.completion_status is LessonCompletionStatus.COMPLETED for item in sessions)
    replays = sum(item.event_type is SignalEventType.REPLAY for item in events)
    exits = sum(item.event_type is SignalEventType.EXIT_ATTEMPT for item in events)
    learners = len({item.student_id for item in sessions})

    if len(sessions) < SESSIONS_FOR_A_PATTERN or learners < LEARNERS_FOR_A_PATTERN:
        # Not enough to say anything either way. Distinct from a quiet week,
        # which is a finding.
        state = ClassInsightState.GATHERING
        summary = (
            f"{school_class.name} has no recorded lesson sessions in the past seven days."
            if not sessions
            else (
                f"{school_class.name} recorded {len(sessions)} lesson "
                f"session{'s' if len(sessions) != 1 else ''} this week, across "
                f"{learners} learner{'s' if learners != 1 else ''} - not yet enough "
                "to describe a shared pattern."
            )
        )
        ahead = (
            "Once more of the class has worked through lessons, this view will "
            "describe what they have in common."
        )
    elif exits:
        state = ClassInsightState.SUMMARY
        summary = (
            f"{school_class.name} recorded {len(sessions)} lesson sessions this week, "
            f"with {completed} completed."
        )
        ahead = (
            "Look first at lessons students left and returned to, then check where "
            "support may help."
        )
    elif replays:
        state = ClassInsightState.SUMMARY
        summary = (
            f"{school_class.name} recorded {len(sessions)} lesson sessions this week, "
            f"with {completed} completed."
        )
        ahead = "Several parts were replayed; revisiting those explanations together may help next."
    else:
        # The engine looked and found nothing needing attention. That is a
        # finding, and it must not read like an absence of one.
        state = ClassInsightState.SETTLED
        summary = (
            f"{school_class.name} recorded {len(sessions)} lesson sessions this week, "
            f"with {completed} completed, and nothing stood out as needing attention."
        )
        ahead = (
            "No one part of the week is asking for a change. Keep the current rhythm "
            "and this view will say so again, or tell you when that alters."
        )

    return {
        "classId": str(class_id),
        "className": school_class.name,
        "state": state,
        "weeklySummary": summary,
        "lookingAhead": ahead,
        "generatedAt": datetime.now(UTC),
    }


@router.get("/session/state/{student_id}", response_model=SessionStateResponse)
async def session_state(
    student_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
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
    student = await session.get(User, student_id)
    if student is None:
        raise HTTPException(status_code=404, detail="Student not found")
    from nevo.intelligence.session_delivery import delivery_snapshot

    query = select(LessonSession).where(
        LessonSession.student_id == student_id,
        LessonSession.completion_status == LessonCompletionStatus.IN_PROGRESS,
        LessonSession.ended_at.is_(None),
    )
    if session_id is not None:
        query = query.where(LessonSession.id == session_id)
    sitting = await session.scalar(query.order_by(LessonSession.started_at.desc()).limit(1))
    if session_id is not None and sitting is None:
        raise HTTPException(404, detail="Lesson session not found")
    snapshot = await delivery_snapshot(session, student, sitting)
    if sitting is not None:
        await session.commit()
    stored = dict(snapshot["engineConfig"])
    consent_status = await session.scalar(
        select(ConsentRecord.status).where(
            ConsentRecord.subject_user_id == student_id,
            ConsentRecord.consent_type == REQUIRED_LEARNING_CONSENT,
        )
    )
    if consent_status is ConsentStatus.CONFIRMED:
        consent_state: Literal["given", "pending", "withdrawn"] = "given"
    elif consent_status is ConsentStatus.WITHDRAWN:
        consent_state = "withdrawn"
    else:
        consent_state = "pending"
    active = sorted(
        {
            accommodation
            for name in snapshot["accommodations"]
            if (accommodation := _known_accommodation(str(name))) is not None
        }
    )
    engine_config = EngineConfig.model_validate(stored) if stored else EngineConfig()
    # The accommodations decide these two, so a client never has to work out
    # what an accommodation means - it reads the directive and follows it.
    return SessionStateResponse(
        student_id=student_id,
        configured=bool(student.engine_config),
        # Validated through the typed model, so a stored config written by an
        # older build is read against today's shape rather than passed on raw.
        engine_config=engine_config,
        baseline_version=(
            version
            if isinstance(version := (student.baseline_profile or {}).get("version"), int)
            else None
        ),
        accommodations=active,
        consent_state=consent_state,
    )


def _stored_accommodations(engine_config: dict[str, object]) -> list[object]:
    """Whatever the stored config lists, as a list we can walk safely."""

    held = engine_config.get("accommodations")
    return list(held) if isinstance(held, list) else []


def _known_accommodation(name: str) -> AccommodationType | None:
    """An accommodation we recognise, or nothing.

    A name we do not know is dropped rather than guessed at: an unrecognised
    override rendered as a real one would tell a teacher a child has support
    that nothing is actually applying.
    """

    try:
        return AccommodationType(name)
    except ValueError:
        return None


@router.get("/engine-config/student/{student_id}", response_model=EngineConfigResponse)
async def engine_config(
    student_id: UUID, principal: PrincipalDependency, session: DatabaseSession
) -> dict[str, object]:
    if principal.role != UserRole.STUDENT or principal.user_id != student_id:
        raise HTTPException(status_code=404, detail="Student configuration not found")
    student = await session.get(User, student_id)
    if student is None:
        raise HTTPException(status_code=404, detail="Student not found")
    from nevo.intelligence.session_delivery import delivery_snapshot

    sitting = await session.scalar(
        select(LessonSession)
        .where(
            LessonSession.student_id == student_id,
            LessonSession.lesson_id.is_not(None),
            LessonSession.completion_status == LessonCompletionStatus.IN_PROGRESS,
        )
        .order_by(LessonSession.started_at.desc())
        .limit(1)
    )
    snapshot = await delivery_snapshot(session, student, sitting)
    if sitting is not None:
        await session.commit()
    return {
        "studentId": str(student_id),
        "configured": bool(student.engine_config),
        "engineConfig": snapshot["engineConfig"],
        "baselineVersion": student.baseline_profile.get("version"),
    }


@router.get("/adaptations/student/{student_id}", response_model=list[AdaptationResponse])
async def student_adaptations(
    student_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[dict[str, object]]:
    actor = await require_student_access(session, principal, student_id)
    await require_learning_support_if_admin(session, actor)
    rows = (
        await session.execute(
            select(SignalEvent, LessonSession.lesson_id, Lesson.title)
            .join(LessonSession, LessonSession.id == SignalEvent.session_id)
            .outerjoin(Lesson, Lesson.id == LessonSession.lesson_id)
            .where(
                SignalEvent.student_id == student_id,
                SignalEvent.event_type.in_(ADAPTATION_EVENTS),
            )
            .order_by(SignalEvent.timestamp.desc())
            .limit(limit)
        )
    ).all()
    return [
        {
            "id": str(event.id),
            "studentId": str(student_id),
            "lessonId": str(lesson_id),
            "lessonTitle": title or "Lesson",
            "timestamp": event.timestamp,
            "eventType": event.event_type.value,
            "trigger": _plain_trigger(event),
            "adaptation": _plain_adaptation(event),
            "suppressed": event.event_type is SignalEventType.ADAPTATION_SUPPRESSED,
        }
        for event, lesson_id, title in rows
    ]


#: Below this many interactions, in the period or in one topic, nothing is
#: shown: few enough questions could identify what a child asked.
MINIMUM_HELP_SEEKING_INTERACTIONS = 3


@router.get(
    "/conversation-evidence/student/{student_id}",
    response_model=ConversationEvidenceResponse,
)
async def conversation_evidence(
    student_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    days: Annotated[int, Query(ge=1, le=365)] = 30,
) -> dict[str, object]:
    await require_student_access(session, principal, student_id)
    since = datetime.now(UTC) - timedelta(days=days)
    interactions = (
        await session.scalars(
            select(AskNevoInteraction)
            .where(
                AskNevoInteraction.created_at >= since,
                AskNevoInteraction.context_ids["studentId"].as_string() == str(student_id),
            )
            .order_by(AskNevoInteraction.created_at.desc())
        )
    ).all()
    category_counts: dict[str, int] = {}
    helpful = 0
    rated = 0
    for item in interactions:
        category_counts[item.question_category.value] = (
            category_counts.get(item.question_category.value, 0) + 1
        )
        if item.response_helpful is not None:
            rated += 1
            helpful += int(item.response_helpful)
    if len(interactions) < MINIMUM_HELP_SEEKING_INTERACTIONS:
        return {
            "studentId": str(student_id),
            "periodDays": days,
            "interactionCount": 0,
            "categories": {},
            "categoryLabels": HELP_SEEKING_CATEGORY_LABELS,
            "helpfulResponseRate": None,
            "privacy": "withheld_below_minimum",
            "minimumInteractions": MINIMUM_HELP_SEEKING_INTERACTIONS,
        }
    # S10, 25 November: the floor per topic, not only for the whole period.
    # The profile says a topic appears "only once {name} has asked about it
    # enough times to be worth showing", so a topic asked about once must not
    # be listed - and dropping it here keeps the counting off the device.
    shown = {
        category: count
        for category, count in category_counts.items()
        if count >= MINIMUM_HELP_SEEKING_INTERACTIONS
    }
    return {
        "studentId": str(student_id),
        "periodDays": days,
        "interactionCount": len(interactions),
        "categories": shown,
        "categoryLabels": HELP_SEEKING_CATEGORY_LABELS,
        "helpfulResponseRate": round(helpful / rated, 4) if rated else None,
        "privacy": "aggregate_only",
        "minimumInteractions": MINIMUM_HELP_SEEKING_INTERACTIONS,
    }


@router.get("/misconceptions/class/{class_id}", response_model=list[MisconceptionResponse])
async def class_misconceptions(
    class_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    minimum_students: Annotated[int, Query(alias="minimumStudents", ge=3, le=50)] = 3,
) -> list[dict[str, object]]:
    await require_class_access(session, principal, class_id)
    rows = (
        await session.execute(
            select(
                StudentConceptMastery.concept_id,
                Concept.name,
                StudentConceptMastery.last_failure_attribution,
                func.count(func.distinct(StudentConceptMastery.student_id)),
            )
            .join(
                StudentClassEnrollment,
                StudentClassEnrollment.student_id == StudentConceptMastery.student_id,
            )
            .outerjoin(Concept, Concept.id == StudentConceptMastery.concept_id)
            .where(
                StudentClassEnrollment.class_id == class_id,
                StudentConceptMastery.last_response_correct.is_(False),
            )
            .group_by(
                StudentConceptMastery.concept_id,
                Concept.name,
                StudentConceptMastery.last_failure_attribution,
            )
            .having(func.count(func.distinct(StudentConceptMastery.student_id)) >= minimum_students)
            .order_by(func.count(func.distinct(StudentConceptMastery.student_id)).desc())
        )
    ).all()
    return [
        {
            "conceptId": str(concept_id),
            "conceptName": readable_concept_name(name) or "Concept",
            "pattern": attribution.value,
            "studentCount": count,
            "description": _misconception_description(name, attribution.value, count),
        }
        for concept_id, name, attribution, count in rows
    ]


@router.get("/transformation-metrics", response_model=TransformationMetricsResponse)
async def transformation_metrics(
    principal: PrincipalDependency,
    session: DatabaseSession,
    scope: Literal["student", "cohort", "school"] = Query(default="school"),
    student_id: Annotated[UUID | None, Query(alias="studentId")] = None,
    cohort_id: Annotated[UUID | None, Query(alias="cohortId")] = None,
) -> dict[str, object]:
    actor = await require_school_actor(session, principal)
    student_ids = await _scope_students(scope, student_id, cohort_id, actor, principal, session)
    lesson_filter = select(Lesson.id).where(Lesson.school_id == actor.school_id)
    lessons = (
        await session.scalar(
            select(func.count(Lesson.id)).where(Lesson.school_id == actor.school_id)
        )
        or 0
    )
    parse_runs = (
        await session.scalar(
            select(func.count(ContentParseRun.id)).where(
                ContentParseRun.lesson_id.in_(lesson_filter)
            )
        )
        or 0
    )
    session_query = select(func.count(LessonSession.id)).where(
        LessonSession.lesson_id.in_(lesson_filter)
    )
    adaptation_query = select(func.count(SignalEvent.id)).where(
        SignalEvent.event_type.in_(ADAPTATION_EVENTS)
    )
    if student_ids is not None:
        session_query = session_query.where(LessonSession.student_id.in_(student_ids))
        adaptation_query = adaptation_query.where(SignalEvent.student_id.in_(student_ids))
    lesson_sessions = await session.scalar(session_query) or 0
    adaptations = await session.scalar(adaptation_query) or 0
    return {
        "scope": scope,
        "studentCount": len(student_ids)
        if student_ids is not None
        else await _student_count(session, actor.school_id),
        "lessonsTransformed": int(lessons),
        "transformationRuns": int(parse_runs),
        "lessonSessions": int(lesson_sessions),
        "adaptationsApplied": int(adaptations),
        "adaptationsPerSession": round(int(adaptations) / int(lesson_sessions), 3)
        if lesson_sessions
        else 0.0,
    }


@router.get("/students/{student_id}/progress", response_model=StudentProgressResponse)
async def student_progress(
    student_id: UUID, principal: PrincipalDependency, session: DatabaseSession
) -> dict[str, object]:
    await require_student_access(session, principal, student_id)
    return await _progress_payload(
        session, student_id, subject=None, student_view=principal.role == "student"
    )


@router.get("/students/{student_id}/progress/{subject}", response_model=StudentProgressResponse)
async def student_subject_progress(
    student_id: UUID,
    subject: str,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> dict[str, object]:
    await require_student_access(session, principal, student_id)
    return await _progress_payload(
        session, student_id, subject=subject, student_view=principal.role == "student"
    )


async def _scope_students(scope, student_id, cohort_id, actor, principal, session):
    if scope == "student":
        if student_id is None:
            raise HTTPException(status_code=422, detail="studentId is required for student scope")
        await require_student_access(session, principal, student_id)
        return [student_id]
    if scope == "cohort":
        if cohort_id is None:
            raise HTTPException(status_code=422, detail="cohortId is required for cohort scope")
        await require_class_access(session, actor, cohort_id)
        return list(
            (
                await session.scalars(
                    select(StudentClassEnrollment.student_id).where(
                        StudentClassEnrollment.class_id == cohort_id
                    )
                )
            ).all()
        )
    return None


async def _student_count(session, school_id):
    return int(
        await session.scalar(
            select(func.count(User.id)).where(
                User.school_id == school_id, User.role == UserRole.STUDENT
            )
        )
        or 0
    )


async def _progress_payload(session, student_id, subject, *, student_view=False):
    mastery_query = (
        select(StudentConceptMastery, Concept)
        .outerjoin(Concept, Concept.id == StudentConceptMastery.concept_id)
        .where(StudentConceptMastery.student_id == student_id)
    )
    if subject:
        mastery_query = mastery_query.where(func.lower(Concept.subject) == subject.casefold())
    mastery = (await session.execute(mastery_query)).all()
    lesson_rows = (
        await session.execute(
            select(LessonProgress, Lesson)
            .join(Lesson, Lesson.id == LessonProgress.lesson_id)
            .where(LessonProgress.student_id == student_id)
            .order_by(LessonProgress.updated_at.desc())
        )
    ).all()
    if subject:
        lesson_rows = [
            row
            for row in lesson_rows
            if str(row[1].source_reference.get("subject", "")).casefold() == subject.casefold()
        ]
    probabilities = [item.mastery_probability_concept for item, _ in mastery]
    mastery_average = sum(probabilities) / len(probabilities) if probabilities else None
    reflection, highlights, note = _progress_narrative(
        mastery_average=mastery_average,
        concept_count=len(mastery),
        practice_count=sum(item.practice_count for item, _ in mastery),
        lesson_count=len(lesson_rows),
        subject=subject,
    )
    return {
        "studentId": str(student_id),
        "subject": subject,
        "masteryAverage": round(mastery_average, 4)
        if mastery_average is not None and not student_view
        else None,
        **_topic_counts(mastery),
        "concepts": [
            {
                "conceptId": str(item.concept_id),
                "lessonId": concept.lesson_id if concept else None,
                "name": readable_concept_name(concept.name) if concept else "Concept",
                "subject": concept.subject if concept else None,
                "understanding": round(item.mastery_probability_concept, 4)
                if not student_view
                else None,
                "reading": round(item.mastery_probability_reading, 4) if not student_view else None,
                "practiceCount": item.practice_count,
            }
            for item, concept in mastery
        ],
        "lessons": [
            {
                "lessonId": str(lesson.id),
                "title": lesson.title,
                "status": progress.status,
                "modulePosition": progress.module_position,
                "segmentPosition": progress.segment_position,
                "positionBase": 0,
                "moduleNumber": progress.module_position + 1,
                "segmentNumber": progress.segment_position + 1,
                "updatedAt": progress.updated_at,
            }
            for progress, lesson in lesson_rows
        ],
        "reflection": reflection,
        "note": note,
        "highlights": highlights,
    }


#: Understanding at or above this counts as a topic done. The same number the
#: engine treats as learned, so a card and the engine cannot disagree about
#: whether a child has got something.
TOPIC_DONE_AT = 0.8


def _topic_counts(mastery: object) -> dict[str, object]:
    """The three fields the Progress card draws. Ask B53.

    "N of M topics done" and "Working on X". M is the topics this child has
    met, not the curriculum: a denominator a child has never seen makes early
    progress read as failure.

    "Working on" is the unfinished topic with the most practice behind it -
    the one they are actually in, rather than the first alphabetically.
    """

    rows = list(mastery)  # type: ignore[call-overload]
    done = 0
    unfinished: list[tuple[int, str]] = []
    for item, concept in rows:
        name = readable_concept_name(concept.name) if concept else "Concept"
        if item.mastery_probability_concept >= TOPIC_DONE_AT:
            done += 1
        else:
            unfinished.append((item.practice_count, name))
    current = max(unfinished, key=lambda row: row[0])[1] if unfinished else ""
    return {
        "topicsDone": done,
        "topicsTotal": len(rows),
        "currentTopic": current,
    }


def _progress_narrative(
    *,
    mastery_average: float | None,
    concept_count: int,
    practice_count: int,
    lesson_count: int,
    subject: str | None,
) -> tuple[str, list[str], str]:
    area = subject or "your recent learning"
    if mastery_average is None:
        return (
            f"Your {area} reflection will grow as you complete lessons.",
            ["Complete a lesson to start building your progress story."],
            "Nothing yet - finish a lesson to start.",
        )
    reflection = f"You have been exploring ideas in {area}, one step at a time."
    note = "Your learning story grows with each visit."
    highlights = [f"Worked with {concept_count} concept{'s' if concept_count != 1 else ''}."]
    if practice_count:
        practice_suffix = "s" if practice_count != 1 else ""
        highlights.append(f"Completed {practice_count} recorded practice attempt{practice_suffix}.")
    if lesson_count:
        lesson_suffix = "s" if lesson_count != 1 else ""
        highlights.append(f"Made progress in {lesson_count} lesson{lesson_suffix}.")
    return reflection, highlights, note


def _plain_trigger(event: SignalEvent) -> str:
    data = event.event_data
    signals = data.get("triggerSignals") or data.get("signals")
    if isinstance(signals, list) and signals:
        return " + ".join(str(item).replace("_", " ") for item in signals)
    return event.event_type.value.replace("_", " ").capitalize()


def _plain_adaptation(event: SignalEvent) -> str:
    data = event.event_data
    source = data.get("fromModality") or data.get("from")
    target = data.get("toModality") or data.get("to") or data.get("modality")
    if source and target:
        return f"{source} to {target}"
    return str(data.get("adaptation") or event.event_type.value.replace("_", " ")).capitalize()


def _misconception_description(name: str | None, attribution: str, count: int) -> str:
    concept = name or "this concept"
    reason = "reading load" if attribution == "reading" else "the concept itself"
    return (
        f"{count} students may need another example of {concept}; the pattern points to {reason}."
    )


def _class_pulse(
    school_class: Class,
    student_ids: set[UUID],
    lesson_sessions: list[LessonSession],
    events: list[SignalEvent],
) -> dict[str, object]:
    class_sessions = [item for item in lesson_sessions if item.student_id in student_ids]
    class_events = [item for item in events if item.student_id in student_ids]
    engagement_values = [
        score
        for item in class_events
        if (score := _event_score(item.event_data, "engagementScore", "engagement")) is not None
    ]
    comprehension_values = [
        score
        for item in class_events
        if item.event_type is SignalEventType.COMPREHENSION_RESPONSE
        and (
            score := _event_score(
                item.event_data,
                "comprehensionScore",
                "score",
                "accuracy",
            )
        )
        is not None
    ]
    completed = sum(item.completion_status.value == "completed" for item in class_sessions)
    fallback_engagement = (
        round(completed / len(class_sessions) * 100, 1) if class_sessions else None
    )
    exit_attempts = sum(item.event_type is SignalEventType.EXIT_ATTEMPT for item in class_events)
    replay_count = sum(item.event_type is SignalEventType.REPLAY for item in class_events)
    focus = None
    if class_sessions:
        focus = round(
            max(
                0.0,
                100.0
                - min(45.0, exit_attempts / len(class_sessions) * 15)
                - min(25.0, replay_count / len(class_sessions) * 3),
            ),
            1,
        )
    engagement = (
        round(sum(engagement_values) / len(engagement_values), 1)
        if engagement_values
        else fallback_engagement
    )
    comprehension = (
        round(sum(comprehension_values) / len(comprehension_values), 1)
        if comprehension_values
        else None
    )
    return {
        "classId": str(school_class.id),
        "className": school_class.name,
        "studentCount": len(student_ids),
        "engagement": engagement,
        "comprehension": comprehension,
        "focus": focus,
        "engagementLabel": _pulse_label(engagement),
        "comprehensionLabel": _pulse_label(comprehension),
        "focusLabel": _pulse_label(focus),
    }


def _pulse_label(score: float | None) -> str:
    return pulse_label(score)


async def _teacher_recent_activity(
    session: DatabaseSession,
    *,
    school_id: UUID,
    class_ids: list[UUID],
    student_ids: set[UUID],
) -> list[dict[str, object]]:
    # From lesson_progress, not from ended sittings. A sitting ends whenever
    # a child stops, and "Leave for now" ends one, so every ended sitting was
    # being announced to a teacher as a completed lesson: Tunde left Speed
    # partway twice and Home told his teacher he had completed it twice. In
    # production this read 88 ended sittings against 14 completed lessons.
    #
    # lesson_progress carries completed_at and is unique on (student, lesson),
    # so this is both "actually finished" and "once per lesson" without any
    # de-duplicating here.
    completed_rows = (
        await session.execute(
            select(LessonProgress, User, Lesson)
            .join(User, User.id == LessonProgress.student_id)
            .outerjoin(Lesson, Lesson.id == LessonProgress.lesson_id)
            .where(
                LessonProgress.student_id.in_(student_ids),
                LessonProgress.completed_at.is_not(None),
            )
            .order_by(LessonProgress.completed_at.desc())
            .limit(12)
        )
    ).all()
    flag_rows = (
        await session.execute(
            select(AttentionFlag, User)
            .join(User, User.id == AttentionFlag.student_id)
            .where(
                User.school_id == school_id,
                AttentionFlag.student_id.in_(student_ids),
                # Open ones only. There was no status filter at all, so a
                # flag a teacher had already acknowledged or resolved stayed
                # on Home for ever and the list could not be cleared by
                # dealing with anything - Spare Teacher's Home was still
                # showing fixtures raised on 25 September. "Open" is already
                # a concept in the schema; ix_attention_flags_open_student
                # is a partial index on exactly this condition.
                AttentionFlag.acknowledged_at.is_(None),
                AttentionFlag.resolved_at.is_(None),
            )
            .order_by(AttentionFlag.generated_at.desc())
            .limit(12)
        )
    ).all()
    assignment_rows = (
        await session.execute(
            select(LessonAssignment, Lesson)
            .join(Lesson, Lesson.id == LessonAssignment.lesson_id)
            .where(
                LessonAssignment.class_id.in_(class_ids),
                LessonAssignment.status != "cancelled",
            )
            .order_by(LessonAssignment.assigned_at.desc())
            .limit(12)
        )
    ).all()
    activity: list[dict[str, object]] = []
    for progress, student, lesson in completed_rows:
        student_name = student.first_name or "A student"
        activity.append(
            {
                # Keyed on the lesson rather than the sitting, so a child who
                # finished over two sittings appears once.
                "id": f"lesson-completed:{progress.id}",
                "activityType": "lesson_completed",
                "occurredAt": progress.completed_at,
                "title": f"{student_name} completed a lesson",
                "detail": lesson.title if lesson else "Lesson activity",
                "studentId": str(student.id),
                "lessonId": str(lesson.id) if lesson else None,
                "actionTarget": f"/teacher/students/{student.id}",
                "completedCount": 1,
                "totalCount": 1,
            }
        )
    for flag, student in flag_rows:
        student_name = student.first_name or "A student"
        activity.append(
            {
                "id": f"flag:{flag.id}",
                "activityType": "attention_flag",
                "occurredAt": flag.generated_at,
                "title": f"Review {student_name}'s recent pattern",
                "detail": flag.description,
                "studentId": str(student.id),
                "actionTarget": f"/teacher/students/{student.id}",
            }
        )
    seen_assignments: set[tuple[UUID | None, UUID]] = set()
    for assignment, lesson in assignment_rows:
        key = (assignment.class_id, lesson.id)
        if key in seen_assignments:
            continue
        seen_assignments.add(key)
        completion_counts = (
            await session.execute(
                select(
                    func.count(LessonAssignment.id),
                    func.count(LessonAssignment.id).filter(LessonAssignment.status == "completed"),
                ).where(
                    LessonAssignment.class_id == assignment.class_id,
                    LessonAssignment.lesson_id == lesson.id,
                    LessonAssignment.status != "cancelled",
                )
            )
        ).one()
        activity.append(
            {
                "id": f"assignment:{assignment.id}",
                "activityType": "lesson_assigned",
                "occurredAt": assignment.assigned_at,
                "title": "Lesson assigned",
                "detail": lesson.title,
                "classId": str(assignment.class_id) if assignment.class_id else None,
                "lessonId": str(lesson.id),
                "actionTarget": f"/teacher/lessons/{lesson.id}",
                "completedCount": int(completion_counts[1] or 0),
                "totalCount": int(completion_counts[0] or 0),
            }
        )
    return sorted(activity, key=lambda item: item["occurredAt"], reverse=True)[:20]


def _segment_progress_rows(
    segments: list[LessonSegment],
    events: list[SignalEvent],
    assigned_student_count: int,
) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    completion_types = {
        SignalEventType.TIME_ON_SEGMENT,
        SignalEventType.COMPREHENSION_RESPONSE,
        SignalEventType.MODALITY_SWITCH_OUTCOME,
    }
    for segment in segments:
        matching = [
            event
            for event in events
            if str(event.event_data.get("segmentId") or event.event_data.get("segment_id") or "")
            in {str(segment.id), segment.segment_key}
        ]
        completed_students = {
            event.student_id for event in matching if event.event_type in completion_types
        }
        times = [
            seconds
            for event in matching
            if (seconds := _event_elapsed_seconds(event.event_data)) is not None
        ]
        average = round(sum(times) / len(times), 1) if times else None
        slowdown_count = (
            sum(value > max(90.0, average * 1.25) for value in times) if average is not None else 0
        )
        completion_rate = (
            round(len(completed_students) / assigned_student_count, 4)
            if assigned_student_count
            else 0.0
        )
        chunk_rereads = _chunk_rereads(matching)
        note = None
        if slowdown_count:
            learner_word = "student" if slowdown_count == 1 else "students"
            note = (
                f"{slowdown_count} {learner_word} spent longer in this section "
                "than the class pattern."
            )
        elif matching and assigned_student_count and completion_rate < 0.5:
            # Only once somebody has actually worked on it. A class that was
            # assigned a lesson ten minutes ago has a completion rate of zero
            # on every segment, and calling that "fewer than half have
            # completed" put an alarm on every fresh assignment.
            note = "Fewer than half of assigned students have completed this section."
        rows.append(
            {
                "segmentId": str(segment.id),
                "segmentKey": segment.segment_key,
                "title": segment.title,
                "sequenceOrder": segment.sequence_order,
                "assignedStudentCount": assigned_student_count,
                "completionCount": len(completed_students),
                "completionRate": completion_rate,
                "averageTimeSeconds": average,
                "slowdownCount": slowdown_count,
                "note": note,
                "chunkRereads": chunk_rereads,
            }
        )
    return rows


def _chunk_rereads(events: list[SignalEvent]) -> list[dict[str, object]]:
    """Count only re-entry after a chunk was passed, independently per learner."""

    passed: set[tuple[UUID, UUID, str, str]] = set()
    counts: dict[str, int] = {}
    elapsed: dict[str, int] = {}
    evidence = sorted(
        (event for event in events if event.event_type is SignalEventType.READING_CHUNK_VIEWED),
        key=lambda event: event.timestamp,
    )
    for event in evidence:
        chunk_id = str(event.event_data.get("chunkId") or "")
        if not chunk_id:
            continue
        key = (
            event.student_id,
            event.session_id,
            chunk_id,
            str(event.event_data.get("formFactor") or ""),
        )
        action = event.event_data.get("action")
        if action == "passed":
            passed.add(key)
        elif action == "entered" and key in passed:
            counts[chunk_id] = counts.get(chunk_id, 0) + 1
            passed.remove(key)
        duration = event.event_data.get("durationMs")
        if isinstance(duration, int | float) and not isinstance(duration, bool):
            elapsed[chunk_id] = elapsed.get(chunk_id, 0) + max(0, int(duration))
    return [
        {
            "chunkId": chunk_id,
            "rereadCount": count,
            "timeInChunkMs": elapsed.get(chunk_id),
        }
        for chunk_id, count in sorted(counts.items())
    ]


def _session_narrative(lesson_session: LessonSession, sittings: int) -> str:
    if lesson_session.completion_status is LessonCompletionStatus.COMPLETED:
        if sittings > 1:
            return f"Completed this lesson across {sittings} sittings, returning when ready."
        return "Completed this lesson in one sitting."
    if lesson_session.completion_status is LessonCompletionStatus.EXITED:
        return "Paused this lesson before the end; the saved position is ready for a return."
    return "This lesson sitting is still in progress."


def _student_session_sections(
    segments: list[LessonSegment],
    events: list[SignalEvent],
    sittings: int,
) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for segment in segments:
        matching = [
            event
            for event in events
            if str(event.event_data.get("segmentId") or event.event_data.get("segment_id") or "")
            in {str(segment.id), segment.segment_key}
        ]
        times = [
            seconds
            for event in matching
            if (seconds := _event_elapsed_seconds(event.event_data)) is not None
        ]
        elapsed = max(times, default=0.0)
        expected = max(90.0, float(segment.estimated_minutes or 1) * 75.0)
        took_time = elapsed >= expected
        if not matching:
            note = "No activity was recorded for this section in this sitting."
        elif took_time and sittings > 1:
            note = "Took time here during a lesson worked across more than one sitting."
        elif took_time:
            note = "Took time here before moving on."
        else:
            note = "Worked through this section and moved on."
        rows.append(
            {
                "title": segment.title or f"Section {segment.sequence_order}",
                "note": note,
                "tookTime": took_time,
            }
        )
    return rows


def _event_score(data: dict[str, object], *keys: str) -> float | None:
    for key in keys:
        value = data.get(key)
        if isinstance(value, int | float):
            score = float(value)
            if score <= 1:
                score *= 100
            return max(0.0, min(100.0, score))
    return None


def _event_elapsed_seconds(data: dict[str, object]) -> float | None:
    """Read explicitly named units; timeOnSegment is milliseconds."""

    if "timeOnSegment" in data:
        return _time_seconds(data.get("timeOnSegment"), milliseconds=True)
    if "durationMs" in data:
        return _time_seconds(data.get("durationMs"), milliseconds=True)
    return _time_seconds(data.get("durationSeconds"), milliseconds=False)


def _time_seconds(value: object, *, milliseconds: bool = False) -> float | None:
    if not isinstance(value, int | float):
        return None
    seconds = float(value)
    if milliseconds:
        seconds /= 1_000
    return max(0.0, seconds)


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
    attempt = await session.get(LessonQuestionAttempt, attempt_id)
    # The student in the path is the one access was checked against, so an
    # attempt belonging to another child must read as absent rather than
    # forbidden - otherwise the 403 confirms the attempt exists.
    if attempt is None or attempt.student_id != student_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "attempt_not_found"},
        )
    if attempt.correct is payload.correct:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "mark_unchanged",
                "message": "That answer is already marked that way.",
            },
        )
    previous = attempt.correct
    override = LessonMarkOverride(
        attempt_id=attempt.id,
        student_id=attempt.student_id,
        lesson_id=attempt.lesson_id,
        teacher_id=actor.id,
        previous_correct=previous,
        corrected_to=payload.correct,
        reason=payload.reason.strip(),
    )
    session.add(override)
    # The attempt itself carries the corrected mark, because everything
    # downstream - mastery, the result state, a parent's report - reads
    # `correct` and must not have to know about overrides to be right.
    attempt.correct = payload.correct
    await session.commit()
    await session.refresh(override)
    return {
        "attemptId": str(attempt.id),
        "previousCorrect": previous,
        "correctedTo": override.corrected_to,
        "reason": override.reason,
        "correctedById": str(actor.id),
        "correctedByName": " ".join(part for part in (actor.first_name, actor.last_name) if part)
        or None,
        "occurredAt": override.occurred_at,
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
    sitting = await session.get(LessonSession, session_id)
    if sitting is None or sitting.student_id != student_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail={"code": "session_not_found"}
        )
    from nevo.api.lesson_contracts import without_held_answers

    attempts = list(
        await session.scalars(
            select(LessonQuestionAttempt)
            .where(
                LessonQuestionAttempt.session_id == session_id,
                LessonQuestionAttempt.student_id == student_id,
            )
            .order_by(LessonQuestionAttempt.submitted_at, LessonQuestionAttempt.attempt_number)
        )
    )
    overrides: dict[UUID, list[LessonMarkOverride]] = {}
    teachers: dict[UUID, User] = {}
    if attempts:
        rows = list(
            await session.scalars(
                select(LessonMarkOverride)
                .where(LessonMarkOverride.attempt_id.in_([item.id for item in attempts]))
                .order_by(LessonMarkOverride.occurred_at)
            )
        )
        for row in rows:
            overrides.setdefault(row.attempt_id, []).append(row)
        teacher_ids = {row.teacher_id for row in rows}
        if teacher_ids:
            teachers = {
                user.id: user
                for user in await session.scalars(select(User).where(User.id.in_(teacher_ids)))
            }

    def latest(item: LessonQuestionAttempt) -> MarkOverrideResponse | None:
        history = overrides.get(item.id)
        if not history:
            return None
        row = history[-1]
        teacher = teachers.get(row.teacher_id)
        name = (
            " ".join(part for part in (teacher.first_name, teacher.last_name) if part)
            if teacher
            else None
        )
        return MarkOverrideResponse(
            attempt_id=item.id,
            previous_correct=row.previous_correct,
            corrected_to=row.corrected_to,
            reason=row.reason,
            corrected_by_id=row.teacher_id,
            corrected_by_name=name or None,
            occurred_at=row.occurred_at,
        )

    return StaffSessionAttemptsRead(
        student_id=student_id,
        session_id=session_id,
        lesson_id=sitting.lesson_id,
        attempts=[
            StaffAttemptRead(
                id=item.id,
                question_id=item.question_id,
                segment_id=item.segment_id,
                source=cast(AttemptSource, item.source),
                attempt_number=item.attempt_number,
                question=cast(dict[str, object], without_held_answers(item.question_snapshot)),
                answer_key=cast(JsonValue, (item.question_snapshot or {}).get("answerKey")),
                answer=cast(JsonValue, item.answer),
                nevo_correct=(
                    overrides[item.id][0].previous_correct
                    if overrides.get(item.id)
                    else item.correct
                ),
                correct=item.correct,
                verification_status=(
                    "server_verified" if item.server_verified_at else "unverified"
                ),
                submitted_at=item.submitted_at,
                latest_override=latest(item),
            )
            for item in attempts
        ],
    )
