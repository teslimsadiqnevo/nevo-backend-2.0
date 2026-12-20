"""A finished lesson changes how the next one starts."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from nevo.api.response_models import EngineConfig
from nevo.db.models.account import User
from nevo.db.models.learner_profile import LearnerProfile, LearnerProfileHistory
from nevo.domain.intelligence.entities import LearnerProfileSnapshot, RuntimeSignals
from nevo.domain.intelligence.vocabulary import BreakThreshold, ScaffoldingLevel
from nevo.intelligence.breaks import monitor_break_thresholds
from nevo.intelligence.learner_state import learner_state, moved_by_lessons, window_minutes
from nevo.intelligence.session_delivery import apply_learner_state, delivery_snapshot
from nevo.learner_profiles.profile_updates import (
    ProfileUpdateResponseError,
    parse_profile_update_response,
)
from tests.intelligence.test_learning_runtime_endpoints import run
from tests.intelligence.test_learning_runtime_endpoints import runtime as runtime


def test_a_rating_is_not_a_number_of_minutes():
    assert [window_minutes(rating) for rating in (1, 3, 5)] == [5, 12.5, 20]


def test_one_lesson_nudges_and_a_run_of_them_outweighs_onboarding():
    moves = [moved_by_lessons(4, 2, lessons) for lessons in range(8)]
    assert moves[0] == 4 and round(moves[1]) == 3
    assert moves[2] == 3  # half way: two lessons are worth what onboarding is
    assert round(moves[5]) == 3 and moves[5] < 3
    assert moves == sorted(moves, reverse=True) and moves[5] == moves[7]
    assert min(moves) > 2


def test_a_lesson_starts_with_the_support_its_learner_has_come_to_need():
    def start(memory, accuracy=0.9):
        config = EngineConfig.model_validate({})
        state = LearnerProfileSnapshot(
            working_memory_capacity=memory, attention_span=9, from_lessons=True
        )
        apply_learner_state(config, state, {"comprehension_accuracy": accuracy})
        assert config.pacing.attention_window_minutes == 9
        return config.support.initial_scaffold_level, config.support.comprehension_check_interval

    assert start(2) == (ScaffoldingLevel.STRONG, 2)
    assert start(4) == (ScaffoldingLevel.STANDARD, 3)
    # Onboarding accuracy still asks for support by itself, as it did.
    assert start(4, accuracy=0.5) == (ScaffoldingLevel.STRONG, 3)


def test_an_attention_rating_outside_its_scale_is_refused():
    with pytest.raises(ProfileUpdateResponseError):
        parse_profile_update_response(
            '{"updates": [{"dimension": "attention_span", "value": 20, "confidence": "medium"}]}'
        )


def _learner(runtime, *, baseline, confidence, lessons, memory=2, attention=3):
    """The student after this many lessons, each ending at these ratings."""

    async def seed_and_read():
        async with runtime.sessions.begin() as session:
            student = await session.get(User, runtime.ids["student"])
            student.baseline_profile = baseline
            student.engine_config = {}
            ratings = {
                "working_memory_capacity": memory,
                "working_memory_capacity_confidence": confidence,
                "attention_span": attention,
                "attention_span_confidence": confidence,
            }
            profile = LearnerProfile(
                learner_id=student.id, version=max(1, lessons), observed_event_count=1, **ratings
            )
            session.add(profile)
            await session.flush()
            for version in range(1, lessons + 1):
                session.add(
                    LearnerProfileHistory(
                        learner_profile_id=profile.id,
                        learner_id=student.id,
                        version=version,
                        observed_event_count=1,
                        change_source="system_inference",
                        changed_by=student.id,
                        change_reason="test",
                        **ratings,
                    )
                )
        async with runtime.sessions() as session:
            student = await session.get(User, runtime.ids["student"])
            state = await learner_state(session, student)
            return state, SimpleNamespace(**await delivery_snapshot(session, student))

    return run(seed_and_read())


def test_five_lessons_change_where_the_next_one_starts(runtime):
    state, snapshot = _learner(
        runtime,
        baseline={
            "working_memory_capacity": 3,
            "attention_span_minutes": 18.0,
            "comprehension_accuracy": 0.9,
        },
        confidence="medium",
        lessons=5,
    )

    assert state == LearnerProfileSnapshot(2, 14, from_lessons=True)
    assert snapshot.engineConfig["support"]["initialScaffoldLevel"] == "strong"
    assert snapshot.engineConfig["pacing"]["attentionWindowMinutes"] == 14


def test_a_learner_with_no_onboarding_is_not_due_a_break_after_five_minutes(runtime):
    state, _ = _learner(runtime, baseline={}, confidence="medium", lessons=1)

    assert state.attention_span == 18
    at_ten = monitor_break_thresholds(signals=RuntimeSignals(continuous_minutes=10), profile=state)
    assert BreakThreshold.TIME_THRESHOLD not in at_ten.triggered_thresholds


def test_a_low_confidence_rating_moves_nothing(runtime):
    baseline = {"working_memory_capacity": 4, "attention_span_minutes": 18.0}
    state, _ = _learner(runtime, baseline=baseline, confidence="low", lessons=3)

    assert state == LearnerProfileSnapshot(4, 18)
