from uuid import uuid4

from nevo.domain.intelligence.vocabulary import ScaffoldIntensity, ScaffoldOutcome
from nevo.domain.intelligence.entities import ScaffoldProblemAttempt
from nevo.intelligence.scaffolds import ProgressiveScaffoldFadingEngine


def test_repeated_hint_dependence_never_fades_support():
    engine = ProgressiveScaffoldFadingEngine()
    student, concept = uuid4(), uuid4()
    state = engine.initial_state(student_id=student, concept_id=concept)
    for index in range(6):
        state = engine.record_attempt(
            state=state,
            attempt=ScaffoldProblemAttempt(
                student_id=student,
                concept_id=concept,
                problem_id=str(index),
                response_correct=True,
                hint_count=2,
            ),
        ).state
    assert state.current_intensity is ScaffoldIntensity.FULL_SUPPORT
    assert state.consecutive_correct == 0


def test_methodical_correct_work_is_not_a_struggle():
    engine = ProgressiveScaffoldFadingEngine()
    student, concept = uuid4(), uuid4()
    state = engine.initial_state(student_id=student, concept_id=concept)
    decision = engine.record_attempt(
        state=state,
        attempt=ScaffoldProblemAttempt(
            student_id=student,
            concept_id=concept,
            problem_id="slow",
            response_correct=True,
            response_time_ms=60_000,
            expected_response_time_ms=2_000,
            hint_count=0,
        ),
    )
    assert decision.outcome is ScaffoldOutcome.CORRECT


def test_three_correct_full_support_problems_fade_to_partial_on_problem_four() -> None:
    engine = ProgressiveScaffoldFadingEngine()
    student_id = uuid4()
    concept_id = uuid4()
    state = engine.initial_state(student_id=student_id, concept_id=concept_id)

    for index in range(3):
        decision = engine.record_attempt(
            state=state,
            attempt=ScaffoldProblemAttempt(
                student_id=student_id,
                concept_id=concept_id,
                problem_id=f"p{index + 1}",
                response_correct=True,
                response_time_ms=2_000 - index * 100,
                expected_response_time_ms=2_000,
                hint_count=0,
            ),
        )
        state = decision.state

    assert decision.previous_intensity is ScaffoldIntensity.FULL_SUPPORT
    assert decision.next_intensity is ScaffoldIntensity.PARTIAL_SUPPORT
    assert decision.level_changed is True
    assert decision.change_reason == "mastery_signals_accumulated"
    assert state.current_intensity is ScaffoldIntensity.PARTIAL_SUPPORT


def test_struggle_after_fade_reengages_support_without_negative_message() -> None:
    engine = ProgressiveScaffoldFadingEngine()
    student_id = uuid4()
    concept_id = uuid4()
    state = engine.initial_state(student_id=student_id, concept_id=concept_id)
    state = state.__class__(
        student_id=student_id,
        concept_id=concept_id,
        current_intensity=ScaffoldIntensity.PARTIAL_SUPPORT,
    )

    decision = engine.record_attempt(
        state=state,
        attempt=ScaffoldProblemAttempt(
            student_id=student_id,
            concept_id=concept_id,
            problem_id="p4",
            response_correct=False,
            hint_count=2,
        ),
    )

    assert decision.outcome is ScaffoldOutcome.STRUGGLED
    assert decision.next_intensity is ScaffoldIntensity.FULL_SUPPORT
    assert decision.change_reason == "support_reengaged"
    assert "fail" not in decision.student_message.casefold()
    assert "wrong" not in decision.student_message.casefold()


def test_a_correct_answer_that_needed_hints_holds_the_support_level() -> None:
    """Right with help is a supported pass: hold, do not fade, do not pile on.

    This asserted STRUGGLED and a step up to PARTIAL_SUPPORT - more support
    for a child who had just got the answer right. The engine now names this
    case supported_pass and holds the level where it is, resetting the
    streaks that would have faded support. The child answered, so treating it
    as a failure overstated it; they needed hints to do it, so fading would
    have understated it.
    """

    engine = ProgressiveScaffoldFadingEngine()
    student_id = uuid4()
    concept_id = uuid4()
    state = engine.initial_state(student_id=student_id, concept_id=concept_id)
    state = state.__class__(
        student_id=student_id,
        concept_id=concept_id,
        current_intensity=ScaffoldIntensity.HINTS_ONLY,
        last_hint_count=1,
    )

    decision = engine.record_attempt(
        state=state,
        attempt=ScaffoldProblemAttempt(
            student_id=student_id,
            concept_id=concept_id,
            problem_id="p5",
            response_correct=True,
            hint_count=3,
        ),
    )

    assert decision.outcome is ScaffoldOutcome.CORRECT
    assert decision.change_reason == "supported_pass"
    assert decision.next_intensity is ScaffoldIntensity.HINTS_ONLY
    assert decision.level_changed is False
    # The fade streak restarts, so three hinted passes in a row do not
    # quietly add up to readiness for less support.
    assert decision.state.consecutive_correct == 0
