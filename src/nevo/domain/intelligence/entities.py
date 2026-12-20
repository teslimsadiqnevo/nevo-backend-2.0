from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID

from nevo.domain.intelligence.vocabulary import (
    AccommodationType,
    AdaptationMode,
    BreakSeverity,
    BreakThreshold,
    BreakType,
    ContentModality,
    ContentSegmentType,
    DensityLevel,
    ScaffoldingLevel,
    ScaffoldIntensity,
    ScaffoldOutcome,
)
from nevo.domain.learner_profiles.vocabulary import ConfidenceLevel


@dataclass(frozen=True, slots=True)
class LearnerProfileSnapshot:
    #: 1 to 5.
    working_memory_capacity: int | None = None
    #: Minutes before a break is offered, never the profile's 1 to 5 rating.
    attention_span: int | None = None
    #: Whether finished lessons have moved either from where onboarding put it.
    from_lessons: bool = False


@dataclass(frozen=True, slots=True)
class ContentSegment:
    id: str
    segment_type: ContentSegmentType
    available_modalities: tuple[ContentModality, ...]
    concept_id: str | None = None
    estimated_minutes: float | None = None
    passive: bool = False
    title: str | None = None
    #: Which of the parse-time rewrites this segment actually has:
    #: ``("simplified", "expanded")``, either, or neither.
    #:
    #: ``None`` and ``()`` are different answers. ``None`` means the client
    #: did not say, which is every client written before the rewrites
    #: existed, and the engine then behaves exactly as it did before.
    #: ``()`` means the client looked and there is nothing to serve, and the
    #: engine will not return an action it knows would arrive as an
    #: instruction the client cannot carry out.
    available_depths: tuple[str, ...] | None = None
    #: Help this segment can actually offer, in the order it should be given.
    #:
    #: Today these come from a calculation's steps, which are the only place
    #: in the product that holds hint text and a sequence of questions leading
    #: to an answer. Empty for an ordinary explanatory segment, and the engine
    #: will not return offer_hint or show_socratic_panel for one - an action
    #: whose payload the client cannot render is an instruction it cannot
    #: carry out. Ask B18.
    hints: tuple[str, ...] = ()
    guided_questions: tuple[str, ...] = ()
    scaffold_intensity: ScaffoldIntensity | None = None
    primary_modality: ContentModality | None = None


@dataclass(frozen=True, slots=True)
class RuntimeSignals:
    current_segment_id: str | None = None
    current_modality: ContentModality | None = None
    current_depth: str | None = None
    available_modalities: tuple[ContentModality, ...] = ()
    continuous_minutes: float = 0
    engagement_score: float | None = None
    engagement_baseline: float | None = None
    engagement_below_baseline_seconds: int = 0
    comprehension_score: float | None = None
    session_average_comprehension: float | None = None
    consecutive_errors: int = 0
    replay_count_on_segment: int = 0
    same_segment_suggestion_shown: bool = False
    segments_since_last_suggestion: int | None = None
    declined_modalities: tuple[ContentModality, ...] = ()
    session_decline_count: int = 0
    accuracy_below_baseline: bool = False
    response_time_below_baseline: bool = False
    midpoint_reached: bool = False
    current_segment_elapsed_seconds: int | None = None
    seconds_since_last_adaptation: int | None = None
    session_modality_shift_count: int | None = None
    session_adaptation_count: int = 0
    session_break_count: int = 0
    misconception_confirmed: bool = False
    question_support_ready: bool = True
    support_grace_until: datetime | None = None
    break_declined_seconds_ago: int | None = None
    #: Seconds since the last break pill was offered, declined or not.
    #:
    #: Lydia, 10 November: at least ten minutes between offers. Declining was
    #: the only thing that held one back before, so a child who ignored the
    #: pill could be offered again immediately.
    break_offered_seconds_ago: int | None = None
    #: Engagement decline with app and tab switching taken out.
    #:
    #: engagement_below_baseline_seconds counts focus_drop events, which is
    #: what the page emits when a child switches away. That made switching
    #: tabs a reason to offer a break, which Lydia ruled out. The adaptation
    #: engine still reads the full figure; only break offers use this one.
    engagement_decline_seconds_excluding_away: int = 0
    #: Misses in a row on the same concept, and on the same step.
    #:
    #: consecutive_errors counts across the whole sitting, so two misses on
    #: unrelated ideas read as a struggle with one. Frustration is now three
    #: in a row on one concept, or two on one step with a replay or a Slower
    #: in between.
    consecutive_errors_same_concept: int = 0
    consecutive_errors_same_step: int = 0
    support_used_between_errors: bool = False
    break_in_progress: bool = False
    #: Device-derived transient cue; never stored on the learner or in signal events.
    frustration_detected: bool = False
    reteaching_exhausted: bool = False
    check_miss_pending: bool = False


@dataclass(frozen=True, slots=True)
class BreakThresholdResult:
    triggered_thresholds: tuple[BreakThreshold, ...]
    severity: BreakSeverity
    break_type: BreakType | None
    reason: str | None


@dataclass(frozen=True, slots=True)
class SegmentAdaptation:
    segment_id: str
    modality: ContentModality
    density: DensityLevel
    scaffolding: ScaffoldingLevel
    priority: int


@dataclass(frozen=True, slots=True)
class TriggerSignal:
    category: str
    name: str
    confidence: float


@dataclass(frozen=True, slots=True)
class ProactiveAdjustment:
    action: str
    reason: str
    confidence: float = 0
    trigger_signals: tuple[TriggerSignal, ...] = ()
    #: Present only on the actions that need them. offer_hint without hint
    #: text, or a socratic panel without questions, is an instruction a client
    #: cannot carry out.
    hint: str | None = None
    guided_questions: tuple[str, ...] = ()
    #: The segment this adjustment is about - always the one the request
    #: named. Carried so a client stops inferring it from the request it
    #: happened to send. Ask B46.
    segment_id: str | None = None
    #: The suggested modality when action is offer_modality_shift
    suggested_modality: ContentModality | None = None


@dataclass(frozen=True, slots=True)
class ModalitySuggestion:
    suggested: ContentModality
    trigger_reason: str
    confidence: ConfidenceLevel
    adaptation_confidence: float = 0
    trigger_signals: tuple[TriggerSignal, ...] = ()


@dataclass(frozen=True, slots=True)
class SuppressedAdaptationAttempt:
    attempted_type: str
    reason: str
    current_segment_id: str | None
    current_modality: ContentModality | None
    suggested_modality: ContentModality | None
    confidence: float
    trigger_signals: tuple[TriggerSignal, ...]


@dataclass(frozen=True, slots=True)
class AdaptationRequest:
    student_id: UUID
    lesson_id: UUID
    mode: AdaptationMode
    segments: tuple[ContentSegment, ...]
    signals: RuntimeSignals = field(default_factory=RuntimeSignals)
    session_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class AdaptationPlan:
    lesson_id: UUID
    segments: tuple[SegmentAdaptation, ...]
    break_suggestion: BreakThresholdResult
    proactive_adjustment: ProactiveAdjustment | None
    modality_suggestion: ModalitySuggestion | None
    source: str
    suppressed_attempt: SuppressedAdaptationAttempt | None = None
    #: The engine judged this child under-challenged on this part (its expand
    #: judgement), whether or not expand itself could be served: a part with
    #: no longer text withholds expand, but the judgement stands (S75).
    under_challenged: bool = False


@dataclass(frozen=True, slots=True)
class AccommodationSignal:
    accommodation: AccommodationType
    frontend_signal: str
    evidence: tuple[str, ...]
    lesson_count: int


@dataclass(frozen=True, slots=True)
class AccommodationAnalysis:
    student_id: UUID
    active: tuple[AccommodationSignal, ...]
    source: str


@dataclass(frozen=True, slots=True)
class BehaviourPatternAggregate:
    lesson_count: int
    reading_latency_lessons: int = 0
    backward_scroll_lessons: int = 0
    word_pause_lessons: int = 0
    low_text_completion_lessons: int = 0
    task_switch_lessons: int = 0
    erratic_navigation_lessons: int = 0
    focus_drop_lessons: int = 0
    fragmented_flow_lessons: int = 0
    maths_lesson_count: int = 0
    calculation_latency_lessons: int = 0
    numerical_correction_lessons: int = 0
    repeated_numeric_mistake_lessons: int = 0
    numeric_hesitation_lessons: int = 0


@dataclass(frozen=True, slots=True)
class ScaffoldConceptState:
    student_id: UUID
    concept_id: UUID
    current_intensity: ScaffoldIntensity
    consecutive_correct: int = 0
    response_time_improvement_streak: int = 0
    reduced_hint_streak: int = 0
    last_response_time_ms: int | None = None
    last_hint_count: int | None = None


@dataclass(frozen=True, slots=True)
class ScaffoldProblemAttempt:
    student_id: UUID
    concept_id: UUID
    problem_id: str
    response_correct: bool
    scaffold_intensity: ScaffoldIntensity | None = None
    response_time_ms: int | None = None
    expected_response_time_ms: int | None = None
    hint_count: int = 0
    #: True if this attempt was unaided (no hint, no re-teaching).
    #: False if the child was helped (panel, hint, modality shift, simplify, etc.).
    #: Supported successes do NOT count toward the 3 consecutive unaided successes
    #: needed to fade scaffolding.
    counts_as_independent: bool = True


@dataclass(frozen=True, slots=True)
class ScaffoldDecision:
    state: ScaffoldConceptState
    previous_intensity: ScaffoldIntensity
    next_intensity: ScaffoldIntensity
    outcome: ScaffoldOutcome
    level_changed: bool
    change_reason: str | None
    student_message: str


@dataclass(frozen=True, slots=True)
class ScaffoldProblemLogEntry:
    student_id: UUID
    concept_id: UUID
    problem_id: str
    scaffold_intensity: ScaffoldIntensity
    outcome: ScaffoldOutcome
    response_time_ms: int | None
    expected_response_time_ms: int | None
    hint_count: int
    next_scaffold_intensity: ScaffoldIntensity
    level_changed: bool
    change_reason: str | None


@dataclass(frozen=True, slots=True)
class AdaptationEventLogRecord:
    id: UUID
    student_id: UUID
    student_first_name: str
    lesson_id: UUID
    lesson_title: str
    timestamp: datetime
    trigger: str
    adaptation: str
    event_type: str
    before: str | None = None
    after: str | None = None
    #: S95: the section it happened in, what that section teaches, and the
    #: format the child was in afterwards (text, audio, visual, interactive).
    segment_id: UUID | None = None
    segment_title: str | None = None
    objective: str | None = None
    format: str | None = None
