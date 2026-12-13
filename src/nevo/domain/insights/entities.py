"""Plain data the insights service works with - never a SQLAlchemy model.

These mirror just the columns each read actually uses, carried across the
repository boundary as dataclasses rather than ORM instances so the service
layer (and anything that tests it) never has to open a session.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from nevo.domain.signal_events.vocabulary import LessonCompletionStatus, SignalEventType


@dataclass(frozen=True, slots=True)
class ClassRecord:
    id: UUID
    name: str


@dataclass(frozen=True, slots=True)
class LessonSessionRecord:
    id: UUID
    student_id: UUID
    lesson_id: UUID | None
    started_at: datetime
    ended_at: datetime | None
    completion_status: LessonCompletionStatus
    exit_position: object | None = None


@dataclass(frozen=True, slots=True)
class SignalEventRecord:
    id: UUID
    student_id: UUID
    session_id: UUID | None
    event_type: SignalEventType
    event_data: dict[str, Any]
    timestamp: datetime


@dataclass(frozen=True, slots=True)
class LessonSegmentRecord:
    id: UUID
    segment_key: str
    title: str | None
    sequence_order: int
    estimated_minutes: float | None


@dataclass(frozen=True, slots=True)
class LessonRecord:
    id: UUID
    title: str
    school_id: UUID


@dataclass(frozen=True, slots=True)
class CompletedLessonActivity:
    progress_id: UUID
    completed_at: datetime
    student_id: UUID
    student_first_name: str | None
    lesson_id: UUID | None
    lesson_title: str | None


@dataclass(frozen=True, slots=True)
class OpenAttentionFlagActivity:
    flag_id: UUID
    generated_at: datetime
    student_id: UUID
    student_first_name: str | None
    description: str


@dataclass(frozen=True, slots=True)
class LessonAssignmentActivity:
    assignment_id: UUID
    assigned_at: datetime
    class_id: UUID | None
    lesson_id: UUID
    lesson_title: str
    completed_count: int
    total_count: int


@dataclass(frozen=True, slots=True)
class TeacherHomeSnapshot:
    classes: tuple[ClassRecord, ...]
    students_by_class: dict[UUID, frozenset[UUID]]
    lesson_sessions: tuple[LessonSessionRecord, ...]
    signal_events: tuple[SignalEventRecord, ...]
    completed_lessons: tuple[CompletedLessonActivity, ...]
    open_flags: tuple[OpenAttentionFlagActivity, ...]
    assignments: tuple[LessonAssignmentActivity, ...]
    #: The period the pulse is read over (S105).
    window_start: datetime | None = None
    window_end: datetime | None = None


@dataclass(frozen=True, slots=True)
class ClassLessonProgressData:
    lesson_school_id: UUID
    student_ids: frozenset[UUID]
    opened_at: datetime | None
    finished_count: int
    segments: tuple[LessonSegmentRecord, ...]
    events: tuple[SignalEventRecord, ...]


@dataclass(frozen=True, slots=True)
class StudentSessionsPage:
    total: int
    rows: tuple["StudentSessionRow", ...]


@dataclass(frozen=True, slots=True)
class StudentSessionRow:
    session: LessonSessionRecord
    lesson_title: str
    sitting: int
    signal_count: int


@dataclass(frozen=True, slots=True)
class StudentSessionDetail:
    session: LessonSessionRecord
    lesson_title: str
    sittings: int
    segments: tuple[LessonSegmentRecord, ...]
    events: tuple[SignalEventRecord, ...]


@dataclass(frozen=True, slots=True)
class StudentSessionDetailResult:
    #: Distinguishes the two 404s the route can give: the sitting itself
    #: missing (or another child's), versus its lesson being gone.
    status: Literal["ok", "session_not_found", "lesson_not_found"]
    detail: StudentSessionDetail | None = None


@dataclass(frozen=True, slots=True)
class ClassInsightsData:
    class_record: ClassRecord
    sessions: tuple[LessonSessionRecord, ...]
    events: tuple[SignalEventRecord, ...]


@dataclass(frozen=True, slots=True)
class AdaptationEventRow:
    event: SignalEventRecord
    lesson_id: UUID | None
    lesson_title: str | None


@dataclass(frozen=True, slots=True)
class MisconceptionRow:
    concept_id: UUID
    concept_name: str | None
    attribution: str
    student_count: int


@dataclass(frozen=True, slots=True)
class MasteryRow:
    concept_id: UUID
    concept_name: str | None
    subject: str | None
    lesson_id: UUID | None
    mastery_probability_concept: float
    mastery_probability_reading: float
    practice_count: int


@dataclass(frozen=True, slots=True)
class LessonProgressRow:
    lesson_id: UUID
    lesson_title: str
    subject: str | None
    status: str
    module_position: int
    segment_position: int
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class StudentProgressData:
    mastery: tuple[MasteryRow, ...]
    lessons: tuple[LessonProgressRow, ...]


@dataclass(frozen=True, slots=True)
class EngineConfigSnapshot:
    configured: bool
    engine_config: dict[str, Any]
    baseline_version: object


@dataclass(frozen=True, slots=True)
class SessionStateSnapshot:
    configured: bool
    engine_config: dict[str, Any]
    accommodations: tuple[str, ...]
    baseline_version: object
    consent_status: str | None


@dataclass(frozen=True, slots=True)
class SessionStateResult:
    status: Literal["ok", "student_not_found", "session_not_found"]
    snapshot: SessionStateSnapshot | None = None


@dataclass(frozen=True, slots=True)
class MarkOverrideRecord:
    attempt_id: UUID
    previous_correct: bool | None
    corrected_to: bool
    reason: str
    corrected_by_id: UUID
    corrected_by_name: str | None
    occurred_at: datetime


@dataclass(frozen=True, slots=True)
class MarkOverrideOutcome:
    status: Literal["ok", "attempt_not_found", "mark_unchanged"]
    record: MarkOverrideRecord | None = None


@dataclass(frozen=True, slots=True)
class AttemptRecord:
    id: UUID
    question_id: str
    segment_id: UUID | None
    source: str
    attempt_number: int
    question_snapshot: dict[str, Any] | None
    answer: object
    correct: bool | None
    server_verified: bool
    submitted_at: datetime


@dataclass(frozen=True, slots=True)
class AttemptOverrideRecord:
    attempt_id: UUID
    previous_correct: bool | None
    corrected_to: bool
    reason: str
    teacher_id: UUID
    teacher_name: str | None
    occurred_at: datetime


@dataclass(frozen=True, slots=True)
class SessionAttemptsData:
    lesson_id: UUID | None
    attempts: tuple[AttemptRecord, ...]
    #: Every override for these attempts, oldest first, so the latest one
    #: per attempt is whichever appears last.
    overrides: tuple[AttemptOverrideRecord, ...]
