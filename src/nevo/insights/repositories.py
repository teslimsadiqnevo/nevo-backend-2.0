"""Persistence for the teacher- and student-facing insight reads.

Every method opens its own session from the sessionmaker it was built with,
matching the rest of the codebase's repositories (billing, consent,
compliance audit): a read is a self-contained unit of work, not something
that shares the caller's open transaction.
"""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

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
from nevo.domain.consent.vocabulary import REQUIRED_LEARNING_CONSENT
from nevo.domain.insights.entities import (
    AdaptationEventRow,
    AttemptOverrideRecord,
    AttemptRecord,
    ClassInsightsData,
    ClassLessonProgressData,
    ClassRecord,
    CompletedLessonActivity,
    EngineConfigSnapshot,
    LessonAssignmentActivity,
    LessonProgressRow,
    LessonSegmentRecord,
    LessonSessionRecord,
    MarkOverrideOutcome,
    MarkOverrideRecord,
    MasteryRow,
    MisconceptionRow,
    OpenAttentionFlagActivity,
    SessionAttemptsData,
    SessionStateResult,
    SessionStateSnapshot,
    SignalEventRecord,
    StudentProgressData,
    StudentSessionDetail,
    StudentSessionDetailResult,
    StudentSessionRow,
    StudentSessionsPage,
    TeacherHomeSnapshot,
)
from nevo.domain.signal_events.vocabulary import LessonCompletionStatus, SignalEventType


def _session_record(row: LessonSession) -> LessonSessionRecord:
    return LessonSessionRecord(
        id=row.id,
        student_id=row.student_id,
        lesson_id=row.lesson_id,
        started_at=row.started_at,
        ended_at=row.ended_at,
        completion_status=row.completion_status,
        exit_position=row.exit_position,
    )


def _event_record(row: SignalEvent) -> SignalEventRecord:
    return SignalEventRecord(
        id=row.id,
        student_id=row.student_id,
        session_id=row.session_id,
        event_type=row.event_type,
        event_data=row.event_data,
        timestamp=row.timestamp,
    )


def _segment_record(row: LessonSegment) -> LessonSegmentRecord:
    return LessonSegmentRecord(
        id=row.id,
        segment_key=row.segment_key,
        title=row.title,
        sequence_order=row.sequence_order,
        estimated_minutes=row.estimated_minutes,
    )


#: The teacher Home pulse reads the last 30 days, and says so (S105).
PULSE_WINDOW = timedelta(days=30)


class SqlAlchemyInsightsRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def teacher_home_snapshot(
        self, *, school_id: UUID, teacher_id: UUID
    ) -> TeacherHomeSnapshot:
        async with self._sessions() as session:
            class_query = select(Class).where(
                Class.school_id == school_id,
                Class.archived_at.is_(None),
            )
            class_query = class_query.join(TeacherClassAssignment).where(
                TeacherClassAssignment.teacher_id == teacher_id,
                TeacherClassAssignment.removed_at.is_(None),
            )
            classes = (await session.scalars(class_query.distinct().order_by(Class.name))).all()
            class_ids = [item.id for item in classes]
            enrollment_rows = (
                await session.execute(
                    select(
                        StudentClassEnrollment.class_id,
                        StudentClassEnrollment.student_id,
                    ).where(StudentClassEnrollment.class_id.in_(class_ids))
                )
            ).all()
            students_by_class: dict[UUID, set[UUID]] = {item.id: set() for item in classes}
            for class_id, student_id in enrollment_rows:
                students_by_class[class_id].add(student_id)
            student_ids = {student_id for _, student_id in enrollment_rows}
            until = datetime.now(UTC)
            since = until - PULSE_WINDOW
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
            completed, open_flags, assignments = await self._teacher_recent_activity(
                session,
                school_id=school_id,
                class_ids=class_ids,
                student_ids=student_ids,
            )
        return TeacherHomeSnapshot(
            classes=tuple(ClassRecord(id=item.id, name=item.name) for item in classes),
            students_by_class={
                class_id: frozenset(ids) for class_id, ids in students_by_class.items()
            },
            lesson_sessions=tuple(_session_record(item) for item in lesson_sessions),
            signal_events=tuple(_event_record(item) for item in signal_events),
            completed_lessons=completed,
            open_flags=open_flags,
            assignments=assignments,
            window_start=since,
            window_end=until,
        )

    async def _teacher_recent_activity(
        self,
        session: AsyncSession,
        *,
        school_id: UUID,
        class_ids: list[UUID],
        student_ids: set[UUID],
    ) -> tuple[
        tuple[CompletedLessonActivity, ...],
        tuple[OpenAttentionFlagActivity, ...],
        tuple[LessonAssignmentActivity, ...],
    ]:
        # From lesson_progress, not from ended sittings - see the history on
        # this read in the former router module: a sitting ends on any pause,
        # so counting ended sittings as completions double- and triple-counts
        # a lesson a child merely left and returned to.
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
                    # Open ones only - acknowledged_at/resolved_at both null.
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
        completed = tuple(
            CompletedLessonActivity(
                progress_id=progress.id,
                completed_at=progress.completed_at,
                student_id=student.id,
                student_first_name=student.first_name,
                lesson_id=lesson.id if lesson else None,
                lesson_title=lesson.title if lesson else None,
            )
            for progress, student, lesson in completed_rows
        )
        open_flags = tuple(
            OpenAttentionFlagActivity(
                flag_id=flag.id,
                generated_at=flag.generated_at,
                student_id=student.id,
                student_first_name=student.first_name,
                description=flag.description,
            )
            for flag, student in flag_rows
        )
        assignments: list[LessonAssignmentActivity] = []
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
                        func.count(LessonAssignment.id).filter(
                            LessonAssignment.status == "completed"
                        ),
                    ).where(
                        LessonAssignment.class_id == assignment.class_id,
                        LessonAssignment.lesson_id == lesson.id,
                        LessonAssignment.status != "cancelled",
                    )
                )
            ).one()
            assignments.append(
                LessonAssignmentActivity(
                    assignment_id=assignment.id,
                    assigned_at=assignment.assigned_at,
                    class_id=assignment.class_id,
                    lesson_id=lesson.id,
                    lesson_title=lesson.title,
                    completed_count=int(completion_counts[1] or 0),
                    total_count=int(completion_counts[0] or 0),
                )
            )
        return completed, open_flags, tuple(assignments)

    async def class_lesson_progress(
        self, *, lesson_id: UUID, class_id: UUID
    ) -> ClassLessonProgressData | None:
        async with self._sessions() as session:
            lesson = await session.get(Lesson, lesson_id)
            if lesson is None:
                return None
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
            opened_at = await session.scalar(
                select(
                    func.min(
                        func.coalesce(LessonAssignment.available_from, LessonAssignment.assigned_at)
                    )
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
                await session.scalars(
                    select(SignalEvent).where(SignalEvent.session_id.in_(session_ids))
                )
            ).all()
        return ClassLessonProgressData(
            lesson_school_id=lesson.school_id,
            student_ids=frozenset(student_ids),
            opened_at=opened_at,
            finished_count=finished,
            segments=tuple(_segment_record(item) for item in segments),
            events=tuple(_event_record(item) for item in events),
        )

    async def student_sessions_page(
        self, *, student_id: UUID, limit: int, offset: int
    ) -> StudentSessionsPage:
        async with self._sessions() as session:
            total = int(
                await session.scalar(
                    select(func.count(LessonSession.id)).where(
                        LessonSession.student_id == student_id
                    )
                )
                or 0
            )
            rows = (
                await session.execute(
                    select(LessonSession, Lesson)
                    .join(Lesson, Lesson.id == LessonSession.lesson_id)
                    .where(LessonSession.student_id == student_id)
                    .order_by(LessonSession.started_at.desc(), LessonSession.id.desc())
                    .limit(limit)
                    .offset(offset)
                )
            ).all()
            signal_counts: dict[UUID, int] = {
                session_id: int(count)
                for session_id, count in (
                    await session.execute(
                        select(SignalEvent.session_id, func.count(SignalEvent.id))
                        .where(
                            SignalEvent.session_id.in_(
                                [lesson_session.id for lesson_session, _ in rows]
                            )
                        )
                        .group_by(SignalEvent.session_id)
                    )
                ).all()
            }
            page_rows: list[StudentSessionRow] = []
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
                page_rows.append(
                    StudentSessionRow(
                        session=_session_record(lesson_session),
                        lesson_title=lesson.title,
                        sitting=sitting,
                        signal_count=int(signal_counts.get(lesson_session.id, 0)),
                    )
                )
        return StudentSessionsPage(total=total, rows=tuple(page_rows))

    async def student_session_detail(
        self, *, student_id: UUID, session_id: UUID
    ) -> StudentSessionDetailResult:
        async with self._sessions() as session:
            lesson_session = await session.get(LessonSession, session_id)
            if lesson_session is None or lesson_session.student_id != student_id:
                return StudentSessionDetailResult(status="session_not_found")
            lesson = (
                await session.get(Lesson, lesson_session.lesson_id)
                if lesson_session.lesson_id is not None
                else None
            )
            if lesson is None:
                return StudentSessionDetailResult(status="lesson_not_found")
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
        return StudentSessionDetailResult(
            status="ok",
            detail=StudentSessionDetail(
                session=_session_record(lesson_session),
                lesson_title=lesson.title,
                sittings=sittings,
                segments=tuple(_segment_record(item) for item in segments),
                events=tuple(_event_record(item) for item in events),
            ),
        )

    async def class_insights_data(self, *, class_id: UUID) -> ClassInsightsData | None:
        async with self._sessions() as session:
            school_class = await session.get(Class, class_id)
            if school_class is None:
                return None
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
                await session.scalars(
                    select(SignalEvent).where(SignalEvent.session_id.in_(session_ids))
                )
            ).all()
        return ClassInsightsData(
            class_record=ClassRecord(id=school_class.id, name=school_class.name),
            sessions=tuple(_session_record(item) for item in sessions),
            events=tuple(_event_record(item) for item in events),
        )

    async def student_adaptations(
        self, *, student_id: UUID, adaptation_events: set[SignalEventType], limit: int
    ) -> tuple[AdaptationEventRow, ...]:
        async with self._sessions() as session:
            rows = (
                await session.execute(
                    select(SignalEvent, LessonSession.lesson_id, Lesson.title)
                    .join(LessonSession, LessonSession.id == SignalEvent.session_id)
                    .outerjoin(Lesson, Lesson.id == LessonSession.lesson_id)
                    .where(
                        SignalEvent.student_id == student_id,
                        SignalEvent.event_type.in_(adaptation_events),
                    )
                    .order_by(SignalEvent.timestamp.desc())
                    .limit(limit)
                )
            ).all()
        return tuple(
            AdaptationEventRow(event=_event_record(event), lesson_id=lesson_id, lesson_title=title)
            for event, lesson_id, title in rows
        )

    async def conversation_evidence(
        self, *, student_id: UUID, since: datetime
    ) -> tuple[tuple[str, bool | None], ...]:
        async with self._sessions() as session:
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
        return tuple((item.question_category.value, item.response_helpful) for item in interactions)

    async def class_misconceptions(
        self, *, class_id: UUID, minimum_students: int
    ) -> tuple[MisconceptionRow, ...]:
        async with self._sessions() as session:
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
                    .having(
                        func.count(func.distinct(StudentConceptMastery.student_id))
                        >= minimum_students
                    )
                    .order_by(func.count(func.distinct(StudentConceptMastery.student_id)).desc())
                )
            ).all()
        return tuple(
            MisconceptionRow(
                concept_id=concept_id,
                concept_name=name,
                attribution=attribution.value,
                student_count=count,
            )
            for concept_id, name, attribution, count in rows
        )

    async def cohort_student_ids(self, *, class_id: UUID) -> tuple[UUID, ...]:
        async with self._sessions() as session:
            return tuple(
                (
                    await session.scalars(
                        select(StudentClassEnrollment.student_id).where(
                            StudentClassEnrollment.class_id == class_id
                        )
                    )
                ).all()
            )

    async def student_count(self, *, school_id: UUID) -> int:
        async with self._sessions() as session:
            return int(
                await session.scalar(
                    select(func.count(User.id)).where(
                        User.school_id == school_id, User.role == UserRole.STUDENT
                    )
                )
                or 0
            )

    async def transformation_counts(
        self, *, school_id: UUID, student_ids: frozenset[UUID] | None, adaptation_events: set[Any]
    ) -> tuple[int, int, int, int]:
        """(lessons, parse_runs, lesson_sessions, adaptations)."""

        async with self._sessions() as session:
            lesson_filter = select(Lesson.id).where(Lesson.school_id == school_id)
            lessons = (
                await session.scalar(
                    select(func.count(Lesson.id)).where(Lesson.school_id == school_id)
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
                SignalEvent.event_type.in_(adaptation_events)
            )
            if student_ids is not None:
                session_query = session_query.where(LessonSession.student_id.in_(student_ids))
                adaptation_query = adaptation_query.where(SignalEvent.student_id.in_(student_ids))
            lesson_sessions = await session.scalar(session_query) or 0
            adaptations = await session.scalar(adaptation_query) or 0
        return int(lessons), int(parse_runs), int(lesson_sessions), int(adaptations)

    async def student_progress_data(
        self, *, student_id: UUID, subject: str | None
    ) -> StudentProgressData:
        async with self._sessions() as session:
            mastery_query = (
                select(StudentConceptMastery, Concept)
                .outerjoin(Concept, Concept.id == StudentConceptMastery.concept_id)
                .where(StudentConceptMastery.student_id == student_id)
            )
            if subject:
                mastery_query = mastery_query.where(
                    func.lower(Concept.subject) == subject.casefold()
                )
            mastery = (await session.execute(mastery_query)).all()
            lesson_rows = (
                await session.execute(
                    select(LessonProgress, Lesson)
                    .join(Lesson, Lesson.id == LessonProgress.lesson_id)
                    .where(LessonProgress.student_id == student_id)
                    .order_by(LessonProgress.updated_at.desc())
                )
            ).all()
        return StudentProgressData(
            mastery=tuple(
                MasteryRow(
                    concept_id=item.concept_id,
                    concept_name=concept.name if concept else None,
                    subject=concept.subject if concept else None,
                    lesson_id=concept.lesson_id if concept else None,
                    mastery_probability_concept=item.mastery_probability_concept,
                    mastery_probability_reading=item.mastery_probability_reading,
                    practice_count=item.practice_count,
                )
                for item, concept in mastery
            ),
            lessons=tuple(
                LessonProgressRow(
                    lesson_id=lesson.id,
                    lesson_title=lesson.title,
                    subject=str((lesson.source_reference or {}).get("subject", "")) or None,
                    status=progress.status,
                    module_position=progress.module_position,
                    segment_position=progress.segment_position,
                    updated_at=progress.updated_at,
                )
                for progress, lesson in lesson_rows
            ),
        )

    async def engine_config_snapshot(self, *, student_id: UUID) -> EngineConfigSnapshot | None:
        from nevo.intelligence.session_delivery import delivery_snapshot

        async with self._sessions() as session:
            student = await session.get(User, student_id)
            if student is None:
                return None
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
            return EngineConfigSnapshot(
                configured=bool(student.engine_config),
                engine_config=dict(snapshot["engineConfig"]),
                # Not defended with `or {}` here, matching the original
                # handler exactly: session_state (below) is the one that
                # guards against a null baseline_profile.
                baseline_version=student.baseline_profile.get("version"),
            )

    async def session_state_result(
        self, *, student_id: UUID, session_id: UUID | None
    ) -> SessionStateResult:
        from nevo.consent.guardian import consent_view
        from nevo.intelligence.learner_scope import is_individual
        from nevo.intelligence.session_delivery import delivery_snapshot

        async with self._sessions() as session:
            student = await session.get(User, student_id)
            if student is None:
                return SessionStateResult(status="student_not_found")
            query = select(LessonSession).where(
                LessonSession.student_id == student_id,
                LessonSession.completion_status == LessonCompletionStatus.IN_PROGRESS,
                LessonSession.ended_at.is_(None),
            )
            if session_id is not None:
                query = query.where(LessonSession.id == session_id)
            sitting = await session.scalar(query.order_by(LessonSession.started_at.desc()).limit(1))
            if session_id is not None and sitting is None:
                return SessionStateResult(status="session_not_found")
            snapshot = await delivery_snapshot(session, student, sitting)
            if sitting is not None:
                await session.commit()
            consent_status = await session.scalar(
                select(ConsentRecord.status).where(
                    ConsentRecord.subject_user_id == student_id,
                    ConsentRecord.consent_type == REQUIRED_LEARNING_CONSENT,
                )
            )
            if is_individual(student):
                # /me: no school record exists, so it would read "pending" for
                # good. Their own answer, as the consent gate gives it.
                view = await consent_view(session, student)
                consent_status = (
                    ConsentStatus.CONFIRMED
                    if view.state in {"not_required", "granted"}
                    else ConsentStatus.PENDING
                )
            return SessionStateResult(
                status="ok",
                snapshot=SessionStateSnapshot(
                    configured=bool(student.engine_config),
                    engine_config=dict(snapshot["engineConfig"]),
                    accommodations=tuple(snapshot["accommodations"]),
                    baseline_version=(student.baseline_profile or {}).get("version"),
                    consent_status=consent_status.value if consent_status is not None else None,
                ),
            )

    async def correct_a_mark(
        self,
        *,
        student_id: UUID,
        attempt_id: UUID,
        correct: bool,
        reason: str,
        teacher_id: UUID,
        teacher_name: str | None,
    ) -> MarkOverrideOutcome:
        async with self._sessions() as session:
            attempt = await session.get(LessonQuestionAttempt, attempt_id)
            # The student in the path is the one access was checked against,
            # so an attempt belonging to another child must read as absent
            # rather than forbidden - otherwise the 404 would confirm it exists.
            if attempt is None or attempt.student_id != student_id:
                return MarkOverrideOutcome(status="attempt_not_found")
            if attempt.correct is correct:
                return MarkOverrideOutcome(status="mark_unchanged")
            previous = attempt.correct
            override = LessonMarkOverride(
                attempt_id=attempt.id,
                student_id=attempt.student_id,
                lesson_id=attempt.lesson_id,
                teacher_id=teacher_id,
                previous_correct=previous,
                corrected_to=correct,
                reason=reason,
            )
            session.add(override)
            # The attempt itself carries the corrected mark, because
            # everything downstream reads `correct` and must not have to know
            # about overrides to be right.
            attempt.correct = correct
            await session.commit()
            await session.refresh(override)
            return MarkOverrideOutcome(
                status="ok",
                record=MarkOverrideRecord(
                    attempt_id=attempt.id,
                    previous_correct=previous,
                    corrected_to=override.corrected_to,
                    reason=override.reason,
                    corrected_by_id=teacher_id,
                    corrected_by_name=teacher_name,
                    occurred_at=override.occurred_at,
                ),
            )

    async def staff_session_attempts(
        self, *, student_id: UUID, session_id: UUID
    ) -> SessionAttemptsData | None:
        async with self._sessions() as session:
            sitting = await session.get(LessonSession, session_id)
            if sitting is None or sitting.student_id != student_id:
                return None
            attempts = list(
                await session.scalars(
                    select(LessonQuestionAttempt)
                    .where(
                        LessonQuestionAttempt.session_id == session_id,
                        LessonQuestionAttempt.student_id == student_id,
                    )
                    .order_by(
                        LessonQuestionAttempt.submitted_at,
                        LessonQuestionAttempt.attempt_number,
                    )
                )
            )
            overrides_by_attempt: dict[UUID, list[LessonMarkOverride]] = {}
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
                    overrides_by_attempt.setdefault(row.attempt_id, []).append(row)
                teacher_ids = {row.teacher_id for row in rows}
                if teacher_ids:
                    teachers = {
                        user.id: user
                        for user in await session.scalars(
                            select(User).where(User.id.in_(teacher_ids))
                        )
                    }
            override_records: list[AttemptOverrideRecord] = []
            for attempt_id, history in overrides_by_attempt.items():
                for row in history:
                    teacher = teachers.get(row.teacher_id)
                    name = (
                        " ".join(part for part in (teacher.first_name, teacher.last_name) if part)
                        if teacher
                        else None
                    )
                    override_records.append(
                        AttemptOverrideRecord(
                            attempt_id=attempt_id,
                            previous_correct=row.previous_correct,
                            corrected_to=row.corrected_to,
                            reason=row.reason,
                            teacher_id=row.teacher_id,
                            teacher_name=name or None,
                            occurred_at=row.occurred_at,
                        )
                    )
        return SessionAttemptsData(
            lesson_id=sitting.lesson_id,
            attempts=tuple(
                AttemptRecord(
                    id=item.id,
                    question_id=item.question_id,
                    segment_id=item.segment_id,
                    source=item.source,
                    attempt_number=item.attempt_number,
                    question_snapshot=item.question_snapshot,
                    answer=item.answer,
                    correct=item.correct,
                    server_verified=item.server_verified_at is not None,
                    submitted_at=item.submitted_at,
                )
                for item in attempts
            ),
            overrides=tuple(override_records),
        )
