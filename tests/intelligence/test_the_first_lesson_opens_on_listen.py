"""Lydia, 21 Dec: onboarding sets where a learner starts, and the adaptation
owns it from there.

A learner who used the read-aloud, Not sure answers included, starts on
Listen; everyone else on reading. Audio does not expire: it stays the default
until the learner's own results show another format carrying them further,
and the default moves back when that stops being true. No lesson count, no
tally of taps. A section without the format opens as it always did."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from nevo.intelligence.delivery_preferences import opening_format


def _segment(*, audio: bool):
    return SimpleNamespace(
        body="Text",
        audio_variant={"audioUrl": "https://example.invalid/a.mp3"} if audio else {},
        visual_variant=None,
        calculation_variant=None,
        content_type=SimpleNamespace(value="explanation"),
        available_modalities=["text", "audio"] if audio else ["text"],
        segment_key="s1",
        practice_question=None,
        interactive_variant=None,
    )


def _learner(state):
    profile = {"read_aloud": {"state": state, "source": "onboarding_read_aloud"}} if state else {}
    return SimpleNamespace(id=uuid4(), baseline_profile=profile)


def _db(*, earlier_lesson: bool):
    return SimpleNamespace(scalar=AsyncMock(return_value=uuid4() if earlier_lesson else None))


def test_a_section_with_no_recording_opens_on_reading(monkeypatch) -> None:
    from nevo.api import lesson_contracts

    monkeypatch.setattr(
        lesson_contracts,
        "student_modalities",
        lambda segment: ["text", "audio"] if segment.audio_variant else ["text"],
    )
    listening = SimpleNamespace(delivery_state={"openingFormat": "audio"})
    assert opening_format(listening, _segment(audio=True)) == "audio"
    assert opening_format(listening, _segment(audio=False)) is None
    assert opening_format(SimpleNamespace(delivery_state={}), _segment(audio=True)) is None


def test_not_sure_after_listening_still_counts_as_used() -> None:
    """The state comes from the control, never from the answer."""
    from datetime import UTC, datetime

    from nevo.intelligence.baseline import read_aloud_signal

    signal = read_aloud_signal(
        None, conditions=["sentence_heard"], reported=None, now=datetime.now(UTC)
    )
    assert signal is not None and signal["state"] == "used"


def test_a_read_with_no_sitting_opens_on_reading() -> None:
    """A lesson read before the learner starts has no sitting at all."""
    assert opening_format(None, _segment(audio=True)) is None


# The default, read from results (Lydia, 21 Dec).

from nevo.intelligence.format_memory import (  # noqa: E402
    DEFAULTS,
    Thresholds,
    Visit,
    decide,
    quit_sections,
    section_format,
    starting_format,
)


def _answers(fmt, right, wrong):
    return [(fmt, True)] * right + [(fmt, False)] * wrong


@pytest.mark.parametrize(
    ("state", "start"),
    [("used", "audio"), ("shown", "text"), ("not_shown", "text"), (None, "text")],
)
def test_onboarding_sets_where_a_learner_starts(state, start) -> None:
    assert starting_format(_learner(state).baseline_profile) == start


def test_audio_does_not_expire() -> None:
    """Many lessons on Listen, doing fine, and nothing else tried: still Listen."""
    read = decide("audio", _answers("audio", 30, 10))
    assert read.default == "audio"


def test_the_default_moves_to_the_format_that_carries_them_further() -> None:
    answers = _answers("text", 9, 1) + _answers("audio", 5, 5)
    read = decide("audio", answers)
    assert read.default == "text" and read.basis == "results"


def test_and_moves_back_when_that_stops_being_true() -> None:
    answers = _answers("text", 5, 5) + _answers("audio", 9, 1)
    assert decide("audio", answers).default == "audio"
    # Newest answers count first: text doing worse lately moves it back.
    newest_first = _answers("text", 0, 20) + _answers("text", 20, 0) + _answers("audio", 7, 3)
    assert decide("audio", newest_first).default == "audio"


def test_one_switch_because_the_room_was_loud_moves_nothing() -> None:
    answers = _answers("text", 2, 0) + _answers("audio", 6, 4)
    assert decide("audio", answers).default == "audio"
    assert DEFAULTS.min_answers > 2


def test_a_near_tie_leaves_the_default_where_it_is() -> None:
    answers = _answers("text", 8, 2) + _answers("audio", 7, 3)
    assert decide("audio", answers).default == "audio"


def test_it_moves_from_reading_to_listening_too() -> None:
    answers = _answers("audio", 10, 0) + _answers("text", 4, 6)
    assert decide("text", answers).default == "audio"


def test_an_answer_counts_for_the_format_its_section_was_in() -> None:
    delivery = {"openingFormat": "audio", "segmentChoices": {"a": {"modality": "text"}}}
    assert section_format(delivery, "a") == "text"
    assert section_format(delivery, "b") == "audio"
    assert section_format({}, "b") == "text"


def test_a_section_with_no_recording_counts_for_reading() -> None:
    """S180: Listen is never credited with an answer that was read."""
    listening = {"openingFormat": "audio"}
    assert section_format(listening, "b", ["text"]) == "text"
    assert section_format(listening, "b", ["text", "audio"]) == "audio"


def test_an_activity_counts_for_no_format() -> None:
    picked = {"segmentChoices": {"a": {"modality": "interactive"}}}
    assert section_format(picked, "a") is None
    assert section_format({"openingFormat": "audio"}, "c", ["interactive"]) is None


def test_pace_and_wording_are_never_read() -> None:
    import inspect

    from nevo.intelligence import format_memory

    code = inspect.getsource(format_memory).split('"""', 2)[2]
    assert "depth" not in code and "slower" not in code
    # Hints are left out on purpose (Lydia, 23 Dec).
    assert "hint_count" not in code and "HINT" not in code


# Quitting a section (Lydia, 23 Dec).

NOW = datetime(2026, 12, 23, 12, tzinfo=UTC)
LESSON = uuid4()


def _visit(segment="b", order=2, *, days=3, ms=60_000, fmt="audio", exited=True):
    return Visit(LESSON, segment, order, NOW - timedelta(days=days), ms, fmt, exited)


def _quit(*visits, finished=(), passed=(), last=4):
    return [
        fmt
        for _, fmt in quit_sections(
            visits,
            last_order={LESSON: last},
            finished_lessons=set(finished),
            passed=set(passed),
            now=NOW,
        )
    ]


def test_a_section_opened_and_quit_counts_once_against_its_format() -> None:
    earlier = _visit("a", 1, fmt="text")
    assert _quit(earlier, _visit()) == ["audio"]
    # Quitting the same place twice is one section, not two.
    assert _quit(_visit(days=5), _visit(days=3)) == ["audio"]


def test_what_is_not_quitting() -> None:
    assert _quit(_visit(), finished=[LESSON]) == []
    assert _quit(_visit(), passed=["b"]) == []
    # They came back and got past it, in whatever format.
    assert _quit(_visit(), _visit("c", 3, days=2, exited=False)) == []
    # The bell went today, a section opened and shut, the lesson still open,
    # and the last section, where leaving looks the same as being done.
    assert _quit(_visit(days=0)) == []
    assert _quit(_visit(ms=2_000)) == []
    assert _quit(_visit(exited=False)) == []
    assert _quit(_visit("d", 4)) == []


def test_a_learner_who_always_quits_on_audio_moves_without_answering_anything() -> None:
    evidence = [("audio", False)] * 8 + _answers("text", 6, 2)
    assert decide("audio", evidence).default == "text"


def test_the_numbers_move_the_decision() -> None:
    evidence = _answers("text", 4, 0) + _answers("audio", 3, 1)
    assert decide("audio", evidence).default == "audio"
    moved = decide("audio", evidence, Thresholds(min_answers=4, margin_points=20))
    assert moved.default == "text"
    assert moved.record()["thresholds"]["minAnswers"] == 4


def test_exactly_the_margin_is_enough() -> None:
    evidence = _answers("text", 16, 4) + _answers("audio", 13, 7)
    assert decide("audio", evidence).default == "text"
