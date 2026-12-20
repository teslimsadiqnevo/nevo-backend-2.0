"""L193: a sentence a child chose to hear says nothing about how they read."""

from datetime import UTC, datetime

import pytest

from nevo.intelligence.baseline import build_baseline_profile, read_aloud_signal, reduce_trials


def _trial(condition, *, correct=True, words=None, ms=6_000):
    trial = {
        "dimension": "reading",
        "condition": condition,
        "correct": correct,
        "responseTimeMs": ms,
    }
    return trial if words is None else {**trial, "readingWordCount": words}


def _profile(*trials):
    return build_baseline_profile(session_id="s", features=reduce_trials(trials))


@pytest.mark.parametrize("condition", ["audio", "sentence_heard", "passage_heard"])
def test_a_heard_answer_is_listening_and_gives_no_reading_speed(condition):
    # A word count sent by mistake must not turn the voice into a reading speed.
    profile, config = _profile(_trial(condition, words=12))

    assert "reading" not in profile["measurements"]
    assert profile["measurements"]["listening"]["trial_count"] == 1
    assert "reading_wpm" not in profile
    assert config["reading"]["targetWordsPerMinute"] == 120


def test_heard_and_read_answers_in_one_run_stay_apart():
    profile, _ = _profile(
        _trial("sentence", correct=True, words=10),
        _trial("sentence_heard", correct=False, words=10, ms=1_000),
    )

    assert profile["measurements"]["reading"]["accuracy"] == 1.0
    assert profile["measurements"]["listening"]["accuracy"] == 0.0
    assert profile["reading_wpm"] == 100


NOW = datetime(2026, 12, 20, 12, tzinfo=UTC)


def _signal(previous=None, *, conditions=(), reported=None):
    return read_aloud_signal(previous, conditions=conditions, reported=reported, now=NOW)


@pytest.mark.parametrize("condition", ["sentence_heard", "passage_heard"])
def test_choosing_to_hear_is_kept_with_where_it_came_from(condition):
    assert _signal(conditions=[None, condition], reported="shown") == {
        "state": "used",
        "source": "onboarding_read_aloud",
        "recordedAt": NOW.isoformat(),
    }


def test_never_seeing_the_button_is_not_the_same_as_leaving_it():
    assert _signal(reported="shown")["state"] == "shown"
    assert _signal(reported="not_shown")["state"] == "not_shown"
    # Nobody said, and Primary 1 to 3, who always hear theirs: no signal.
    assert _signal(conditions=["sentence"]) is None
    assert _signal(conditions=["audio"]) is None


def test_a_later_part_of_onboarding_never_undoes_an_earlier_one():
    used = _signal(reported="used")
    assert _signal(used, reported="not_shown") == used
    assert _signal(used) == used
    assert _signal(_signal(reported="not_shown"), reported="shown")["state"] == "shown"
