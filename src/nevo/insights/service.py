"""Application logic behind the teacher- and student-facing insight reads.

Every function here used to live as a route handler or a module-level
helper in nevo.api.insights, touching SQLAlchemy and nevo.db.models
directly. The persistence has moved to repositories.py; this module keeps
the actual business and presentation logic - pulse scores, narratives,
misconception descriptions, progress rollups - working from the plain
dataclasses the repository hands back.
"""

from datetime import UTC, datetime, timedelta
from typing import Any, Literal, Protocol
from uuid import UUID

from nevo.content_parsing.concept_names import readable_concept_name
from nevo.domain.ask_nevo.vocabulary import AskNevoQuestionCategory
from nevo.domain.insights.entities import (
    AdaptationEventRow,
    AttemptOverrideRecord,
    ClassInsightsData,
    ClassLessonProgressData,
    EngineConfigSnapshot,
    LessonSegmentRecord,
    MarkOverrideOutcome,
    MisconceptionRow,
    SessionStateResult,
    SignalEventRecord,
    StudentProgressData,
    StudentSessionDetailResult,
    StudentSessionsPage,
    TeacherHomeSnapshot,
)
from nevo.domain.intelligence.pulse import pulse_label
from nevo.domain.intelligence.vocabulary import AccommodationType, ClassInsightState
from nevo.domain.signal_events.vocabulary import LessonCompletionStatus, SignalEventType

#: What the engine needs before it will call a week settled rather than
#: unexamined. One learner's quiet week says nothing about a class, and a
#: single session says nothing about anybody - so below either of these the
#: honest answer is that it does not know yet.
SESSIONS_FOR_A_PATTERN = 3
LEARNERS_FOR_A_PATTERN = 2

#: Below this many interactions, in the period or in one topic, nothing is
#: shown: few enough questions could identify what a child asked.
MINIMUM_HELP_SEEKING_INTERACTIONS = 3

#: Understanding at or above this counts as a topic done. The same number the
#: engine treats as learned, so a card and the engine cannot disagree about
#: whether a child has got something.
TOPIC_DONE_AT = 0.8

ADAPTATION_EVENTS = {
    SignalEventType.SIMPLIFY_TRIGGER,
    SignalEventType.EXPAND_TRIGGER,
    SignalEventType.SLOWER_TRIGGER,
    SignalEventType.MODALITY_SUGGESTION_ACCEPTED,
    SignalEventType.MODALITY_MANUAL_SWITCH,
    SignalEventType.MODALITY_SWITCH_OUTCOME,
    SignalEventType.ADAPTATION_SUPPRESSED,
}

HELP_SEEKING_CATEGORY_LABELS = {
    AskNevoQuestionCategory.LESSON_HELP.value: "Lesson help",
    AskNevoQuestionCategory.PROFILE_PATTERN.value: "Learning patterns",
    AskNevoQuestionCategory.CLASS_PLANNING.value: "Class planning",
    AskNevoQuestionCategory.FAMILY_MESSAGE.value: "Family communication",
    AskNevoQuestionCategory.FLAG_REVIEW.value: "Recent changes",
    AskNevoQuestionCategory.GENERAL.value: "General help",
}


class InsightsRepository(Protocol):
    async def teacher_home_snapshot(
        self, *, school_id: UUID, teacher_id: UUID
    ) -> TeacherHomeSnapshot: ...

    async def class_lesson_progress(
        self, *, lesson_id: UUID, class_id: UUID
    ) -> ClassLessonProgressData | None: ...

    async def student_sessions_page(
        self, *, student_id: UUID, limit: int, offset: int
    ) -> StudentSessionsPage: ...

    async def student_session_detail(
        self, *, student_id: UUID, session_id: UUID
    ) -> StudentSessionDetailResult: ...

    async def class_insights_data(self, *, class_id: UUID) -> ClassInsightsData | None: ...

    async def student_adaptations(
        self, *, student_id: UUID, adaptation_events: set[Any], limit: int
    ) -> tuple[AdaptationEventRow, ...]: ...

    async def conversation_evidence(
        self, *, student_id: UUID, since: datetime
    ) -> tuple[tuple[str, bool | None], ...]: ...

    async def class_misconceptions(
        self, *, class_id: UUID, minimum_students: int
    ) -> tuple[MisconceptionRow, ...]: ...

    async def cohort_student_ids(self, *, class_id: UUID) -> tuple[UUID, ...]: ...

    async def student_count(self, *, school_id: UUID) -> int: ...

    async def transformation_counts(
        self, *, school_id: UUID, student_ids: frozenset[UUID] | None, adaptation_events: set[Any]
    ) -> tuple[int, int, int, int]: ...

    async def student_progress_data(
        self, *, student_id: UUID, subject: str | None
    ) -> StudentProgressData: ...

    async def engine_config_snapshot(self, *, student_id: UUID) -> EngineConfigSnapshot | None: ...

    async def session_state_result(
        self, *, student_id: UUID, session_id: UUID | None
    ) -> SessionStateResult: ...

    async def correct_a_mark(
        self,
        *,
        student_id: UUID,
        attempt_id: UUID,
        correct: bool,
        reason: str,
        teacher_id: UUID,
        teacher_name: str | None,
    ) -> MarkOverrideOutcome: ...

    async def staff_session_attempts(
        self, *, student_id: UUID, session_id: UUID
    ) -> object | None: ...


#: S109. The reading-path estimate has to trail understanding by this much,
#: on at least this many practices, before the engine says reading may be
#: what is holding a concept's results down.
READING_GAP = 0.25
READING_GAP_MIN_PRACTICE = 3


def reading_may_affect(concept: float, reading: float, practice_count: int) -> bool:
    """Whether reading may be affecting results in a concept (S109).

    The engine's call, not the device's: true when the child does
    noticeably worse where the concept reaches them through reading than
    their understanding of it says they should.
    """

    return practice_count >= READING_GAP_MIN_PRACTICE and concept - reading >= READING_GAP


class InsightsService:
    def __init__(self, repository: InsightsRepository) -> None:
        self._repository = repository

    async def teacher_home(self, *, school_id: UUID, teacher_id: UUID) -> dict[str, object]:
        snapshot = await self._repository.teacher_home_snapshot(
            school_id=school_id, teacher_id=teacher_id
        )
        pulse = [
            _class_pulse(
                class_record,
                snapshot.students_by_class[class_record.id],
                snapshot.lesson_sessions,
                snapshot.signal_events,
            )
            for class_record in snapshot.classes
        ]
        for tile in pulse:
            tile["windowStart"] = snapshot.window_start
            tile["windowEnd"] = snapshot.window_end
        return {
            "classLearningPulse": pulse,
            "recentActivity": _teacher_recent_activity(snapshot),
        }

    async def lesson_class_progress(
        self, *, lesson_id: UUID, class_id: UUID, school_id: UUID
    ) -> dict[str, object] | None:
        data = await self._repository.class_lesson_progress(lesson_id=lesson_id, class_id=class_id)
        if data is None or data.lesson_school_id != school_id:
            return None
        rows = _segment_progress_rows(data.segments, data.events, len(data.student_ids))
        timed_rows = [item for item in rows if item["averageTimeSeconds"] is not None]
        slowest = (
            max(timed_rows, key=lambda item: item["averageTimeSeconds"]) if timed_rows else None
        )
        return {
            "lessonId": str(lesson_id),
            "classId": str(class_id),
            "assignedStudentCount": len(data.student_ids),
            "finishedStudentCount": data.finished_count,
            "openedAt": data.opened_at,
            "segments": rows,
            "slowestSegmentId": slowest["segmentId"] if slowest else None,
            "slowdownNote": slowest["note"] if slowest else None,
        }

    async def student_sessions(
        self, *, student_id: UUID, limit: int, offset: int
    ) -> dict[str, object]:
        bounded_limit = min(max(limit, 1), 100)
        bounded_offset = max(offset, 0)
        page = await self._repository.student_sessions_page(
            student_id=student_id, limit=bounded_limit, offset=bounded_offset
        )
        sessions = [
            {
                "sessionId": str(row.session.id),
                "lessonId": str(row.session.lesson_id),
                "lessonTitle": row.lesson_title,
                "occurredAt": row.session.started_at,
                "endedAt": row.session.ended_at,
                "completionStatus": row.session.completion_status,
                "exitPosition": row.session.exit_position,
                "sitting": row.sitting,
                "signalCount": row.signal_count,
            }
            for row in page.rows
        ]
        return {
            "studentId": str(student_id),
            "sessions": sessions,
            "total": page.total,
            "limit": bounded_limit,
            "offset": bounded_offset,
        }

    async def student_session_detail(
        self, *, student_id: UUID, session_id: UUID
    ) -> tuple[Literal["ok", "session_not_found", "lesson_not_found"], dict[str, object] | None]:
        result = await self._repository.student_session_detail(
            student_id=student_id, session_id=session_id
        )
        if result.status != "ok" or result.detail is None:
            return result.status, None
        detail = result.detail
        return "ok", {
            "sessionId": str(detail.session.id),
            "lessonId": str(detail.session.lesson_id),
            "lessonTitle": detail.lesson_title,
            "occurredAt": detail.session.started_at,
            "sittings": detail.sittings,
            "narrative": _session_narrative(detail.session, detail.sittings),
            "sections": _student_session_sections(detail.segments, detail.events, detail.sittings),
        }

    async def class_insights_narrative(self, *, class_id: UUID) -> dict[str, object] | None:
        data = await self._repository.class_insights_data(class_id=class_id)
        if data is None:
            return None
        school_class = data.class_record
        sessions = data.sessions
        events = data.events
        completed = sum(
            item.completion_status is LessonCompletionStatus.COMPLETED for item in sessions
        )
        replays = sum(item.event_type is SignalEventType.REPLAY for item in events)
        exits = sum(item.event_type is SignalEventType.EXIT_ATTEMPT for item in events)
        learners = len({item.student_id for item in sessions})

        if len(sessions) < SESSIONS_FOR_A_PATTERN or learners < LEARNERS_FOR_A_PATTERN:
            # Not enough to say anything either way. Distinct from a quiet
            # week, which is a finding.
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
            ahead = (
                "Several parts were replayed; revisiting those explanations together may help next."
            )
        else:
            # The engine looked and found nothing needing attention. That is
            # a finding, and it must not read like an absence of one.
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
            "classId": str(school_class.id),
            "className": school_class.name,
            "state": state,
            "weeklySummary": summary,
            "lookingAhead": ahead,
            "generatedAt": datetime.now(UTC),
        }

    async def student_adaptations(self, *, student_id: UUID, limit: int) -> list[dict[str, object]]:
        rows = await self._repository.student_adaptations(
            student_id=student_id, adaptation_events=ADAPTATION_EVENTS, limit=limit
        )
        return [
            {
                "id": str(row.event.id),
                "studentId": str(student_id),
                "lessonId": str(row.lesson_id),
                "lessonTitle": row.lesson_title or "Lesson",
                "timestamp": row.event.timestamp,
                "eventType": row.event.event_type.value,
                "trigger": _plain_trigger(row.event),
                "adaptation": _plain_adaptation(row.event),
                "suppressed": row.event.event_type is SignalEventType.ADAPTATION_SUPPRESSED,
            }
            for row in rows
        ]

    async def conversation_evidence(self, *, student_id: UUID, days: int) -> dict[str, object]:
        since = datetime.now(UTC) - timedelta(days=days)
        interactions = await self._repository.conversation_evidence(
            student_id=student_id, since=since
        )
        category_counts: dict[str, int] = {}
        helpful = 0
        rated = 0
        for category, response_helpful in interactions:
            category_counts[category] = category_counts.get(category, 0) + 1
            if response_helpful is not None:
                rated += 1
                helpful += int(response_helpful)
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
        # The floor applies per topic, not only for the whole period: a topic
        # asked about once must not be listed, so dropping it here keeps the
        # counting off the device.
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

    async def class_misconceptions(
        self, *, class_id: UUID, minimum_students: int
    ) -> list[dict[str, object]]:
        rows = await self._repository.class_misconceptions(
            class_id=class_id, minimum_students=minimum_students
        )
        return [
            {
                "conceptId": str(row.concept_id),
                "conceptName": readable_concept_name(row.concept_name) or "Concept",
                "pattern": row.attribution,
                "studentCount": row.student_count,
                "description": _misconception_description(
                    row.concept_name, row.attribution, row.student_count
                ),
            }
            for row in rows
        ]

    async def cohort_student_ids(self, *, class_id: UUID) -> list[UUID]:
        return list(await self._repository.cohort_student_ids(class_id=class_id))

    async def transformation_metrics(
        self,
        *,
        school_id: UUID,
        scope: Literal["student", "cohort", "school"],
        student_ids: list[UUID] | None,
    ) -> dict[str, object]:
        frozen_ids = frozenset(student_ids) if student_ids is not None else None
        (
            lessons,
            parse_runs,
            lesson_sessions,
            adaptations,
        ) = await self._repository.transformation_counts(
            school_id=school_id,
            student_ids=frozen_ids,
            adaptation_events=ADAPTATION_EVENTS,
        )
        student_count = (
            len(student_ids)
            if student_ids is not None
            else await self._repository.student_count(school_id=school_id)
        )
        return {
            "scope": scope,
            "studentCount": student_count,
            "lessonsTransformed": lessons,
            "transformationRuns": parse_runs,
            "lessonSessions": lesson_sessions,
            "adaptationsApplied": adaptations,
            "adaptationsPerSession": round(adaptations / lesson_sessions, 3)
            if lesson_sessions
            else 0.0,
        }

    async def student_progress(
        self, *, student_id: UUID, subject: str | None, student_view: bool
    ) -> dict[str, object]:
        data = await self._repository.student_progress_data(student_id=student_id, subject=subject)
        lesson_rows = data.lessons
        if subject:
            lesson_rows = tuple(
                row for row in lesson_rows if (row.subject or "").casefold() == subject.casefold()
            )
        probabilities = [item.mastery_probability_concept for item in data.mastery]
        mastery_average = sum(probabilities) / len(probabilities) if probabilities else None
        reflection, highlights, note = _progress_narrative(
            mastery_average=mastery_average,
            concept_count=len(data.mastery),
            practice_count=sum(item.practice_count for item in data.mastery),
            lesson_count=len(lesson_rows),
            subject=subject,
        )
        return {
            "studentId": str(student_id),
            "subject": subject,
            "masteryAverage": round(mastery_average, 4)
            if mastery_average is not None and not student_view
            else None,
            **_topic_counts(data.mastery),
            "concepts": [
                {
                    "conceptId": str(item.concept_id),
                    "lessonId": item.lesson_id,
                    "name": (
                        readable_concept_name(item.concept_name) if item.concept_name else "Concept"
                    ),
                    "subject": item.subject,
                    "understanding": round(item.mastery_probability_concept, 4)
                    if not student_view
                    else None,
                    "reading": round(item.mastery_probability_reading, 4)
                    if not student_view
                    else None,
                    "practiceCount": item.practice_count,
                    "readingMayAffect": (
                        True
                        if not student_view
                        and reading_may_affect(
                            item.mastery_probability_concept,
                            item.mastery_probability_reading,
                            item.practice_count,
                        )
                        else None
                    ),
                }
                for item in data.mastery
            ],
            "lessons": [
                {
                    "lessonId": str(row.lesson_id),
                    "title": row.lesson_title,
                    "status": row.status,
                    "modulePosition": row.module_position,
                    "segmentPosition": row.segment_position,
                    "positionBase": 0,
                    "moduleNumber": row.module_position + 1,
                    "segmentNumber": row.segment_position + 1,
                    "updatedAt": row.updated_at,
                }
                for row in lesson_rows
            ],
            "reflection": reflection,
            "note": note,
            "highlights": highlights,
        }

    async def engine_config(self, *, student_id: UUID) -> dict[str, object] | None:
        snapshot = await self._repository.engine_config_snapshot(student_id=student_id)
        if snapshot is None:
            return None
        return {
            "studentId": str(student_id),
            "configured": snapshot.configured,
            "engineConfig": snapshot.engine_config,
            "baselineVersion": snapshot.baseline_version,
        }

    async def session_state(
        self, *, student_id: UUID, session_id: UUID | None
    ) -> tuple[Literal["ok", "student_not_found", "session_not_found"], dict[str, object] | None]:
        from nevo.api.response_models import EngineConfig
        from nevo.domain.accounts.vocabulary import ConsentStatus

        result = await self._repository.session_state_result(
            student_id=student_id, session_id=session_id
        )
        if result.status != "ok" or result.snapshot is None:
            return result.status, None
        snapshot = result.snapshot
        stored = dict(snapshot.engine_config)
        if snapshot.consent_status == ConsentStatus.CONFIRMED.value:
            consent_state: Literal["given", "pending", "withdrawn"] = "given"
        elif snapshot.consent_status == ConsentStatus.WITHDRAWN.value:
            consent_state = "withdrawn"
        else:
            consent_state = "pending"
        active = sorted(
            {
                accommodation
                for name in snapshot.accommodations
                if (accommodation := _known_accommodation(str(name))) is not None
            }
        )
        engine_config = EngineConfig.model_validate(stored) if stored else EngineConfig()
        return "ok", {
            "student_id": student_id,
            "configured": snapshot.configured,
            "engine_config": engine_config,
            "baseline_version": (
                version if isinstance(version := snapshot.baseline_version, int) else None
            ),
            "accommodations": active,
            "consent_state": consent_state,
        }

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
        return await self._repository.correct_a_mark(
            student_id=student_id,
            attempt_id=attempt_id,
            correct=correct,
            reason=reason.strip(),
            teacher_id=teacher_id,
            teacher_name=teacher_name,
        )

    async def staff_session_attempts(
        self, *, student_id: UUID, session_id: UUID
    ) -> dict[str, object] | None:
        from nevo.api.lesson_contracts import without_held_answers

        data = await self._repository.staff_session_attempts(
            student_id=student_id, session_id=session_id
        )
        if data is None:
            return None
        overrides_by_attempt: dict[UUID, list[AttemptOverrideRecord]] = {}
        for override in data.overrides:
            overrides_by_attempt.setdefault(override.attempt_id, []).append(override)

        def latest_override(attempt_id: UUID) -> dict[str, object] | None:
            history = overrides_by_attempt.get(attempt_id)
            if not history:
                return None
            row = history[-1]
            return {
                "attempt_id": attempt_id,
                "previous_correct": row.previous_correct,
                "corrected_to": row.corrected_to,
                "reason": row.reason,
                "corrected_by_id": row.teacher_id,
                "corrected_by_name": row.teacher_name,
                "occurred_at": row.occurred_at,
            }

        attempts = [
            {
                "id": item.id,
                "question_id": item.question_id,
                "segment_id": item.segment_id,
                "source": item.source,
                "attempt_number": item.attempt_number,
                "question": without_held_answers(item.question_snapshot),
                "answer_key": (item.question_snapshot or {}).get("answerKey"),
                "answer": item.answer,
                "nevo_correct": (
                    overrides_by_attempt[item.id][0].previous_correct
                    if overrides_by_attempt.get(item.id)
                    else item.correct
                ),
                "correct": item.correct,
                "verification_status": (
                    "server_verified" if item.server_verified else "unverified"
                ),
                "submitted_at": item.submitted_at,
                "latest_override": latest_override(item.id),
            }
            for item in data.attempts
        ]
        return {
            "lesson_id": data.lesson_id,
            "attempts": attempts,
        }


def _class_pulse(
    school_class,
    student_ids: frozenset[UUID],
    lesson_sessions,
    events,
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
        "engagementLabel": pulse_label(engagement),
        "comprehensionLabel": pulse_label(comprehension),
        "focusLabel": pulse_label(focus),
    }


def _teacher_recent_activity(snapshot: TeacherHomeSnapshot) -> list[dict[str, object]]:
    activity: list[dict[str, object]] = []
    for progress in snapshot.completed_lessons:
        student_name = progress.student_first_name or "A student"
        activity.append(
            {
                # Keyed on the lesson rather than the sitting, so a child who
                # finished over two sittings appears once.
                "id": f"lesson-completed:{progress.progress_id}",
                "activityType": "lesson_completed",
                "occurredAt": progress.completed_at,
                "title": f"{student_name} completed a lesson",
                "detail": progress.lesson_title or "Lesson activity",
                "studentId": str(progress.student_id),
                "lessonId": str(progress.lesson_id) if progress.lesson_id else None,
                "actionTarget": f"/teacher/students/{progress.student_id}",
                "completedCount": 1,
                "totalCount": 1,
            }
        )
    for flag in snapshot.open_flags:
        student_name = flag.student_first_name or "A student"
        activity.append(
            {
                "id": f"flag:{flag.flag_id}",
                "activityType": "attention_flag",
                "occurredAt": flag.generated_at,
                "title": f"Review {student_name}'s recent pattern",
                "detail": flag.description,
                "studentId": str(flag.student_id),
                "actionTarget": f"/teacher/students/{flag.student_id}",
            }
        )
    for assignment in snapshot.assignments:
        activity.append(
            {
                "id": f"assignment:{assignment.assignment_id}",
                "activityType": "lesson_assigned",
                "occurredAt": assignment.assigned_at,
                "title": "Lesson assigned",
                "detail": assignment.lesson_title,
                "classId": str(assignment.class_id) if assignment.class_id else None,
                "lessonId": str(assignment.lesson_id),
                "actionTarget": f"/teacher/lessons/{assignment.lesson_id}",
                "completedCount": assignment.completed_count,
                "totalCount": assignment.total_count,
            }
        )
    return sorted(activity, key=lambda item: item["occurredAt"], reverse=True)[:20]


def _segment_progress_rows(
    segments: tuple[LessonSegmentRecord, ...],
    events: tuple[SignalEventRecord, ...],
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


def _chunk_rereads(events: list[SignalEventRecord]) -> list[dict[str, object]]:
    """Count only re-entry after a chunk was passed, independently per learner."""

    passed: set[tuple[UUID, UUID | None, str, str]] = set()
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


def _session_narrative(lesson_session, sittings: int) -> str:
    if lesson_session.completion_status is LessonCompletionStatus.COMPLETED:
        if sittings > 1:
            return f"Completed this lesson across {sittings} sittings, returning when ready."
        return "Completed this lesson in one sitting."
    if lesson_session.completion_status is LessonCompletionStatus.EXITED:
        return "Paused this lesson before the end; the saved position is ready for a return."
    return "This lesson sitting is still in progress."


def _student_session_sections(
    segments: tuple[LessonSegmentRecord, ...],
    events: tuple[SignalEventRecord, ...],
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


def _plain_trigger(event: SignalEventRecord) -> str:
    data = event.event_data
    signals = data.get("triggerSignals") or data.get("signals")
    if isinstance(signals, list) and signals:
        return " + ".join(str(item).replace("_", " ") for item in signals)
    return event.event_type.value.replace("_", " ").capitalize()


def _plain_adaptation(event: SignalEventRecord) -> str:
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


def _topic_counts(mastery) -> dict[str, object]:
    """The three fields the Progress card draws. Ask B53.

    "N of M topics done" and "Working on X". M is the topics this child has
    met, not the curriculum: a denominator a child has never seen makes early
    progress read as failure.

    "Working on" is the unfinished topic with the most practice behind it -
    the one they are actually in, rather than the first alphabetically.
    """

    rows = list(mastery)
    done = 0
    unfinished: list[tuple[int, str]] = []
    for item in rows:
        name = readable_concept_name(item.concept_name) if item.concept_name else "Concept"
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
