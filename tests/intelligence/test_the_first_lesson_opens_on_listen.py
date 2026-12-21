"""Lydia, 21 Dec: a learner who used the read-aloud in onboarding has their
first lesson open on Listen, Not sure answers included. Everyone else, and
every later lesson, opens on reading. A section with no recording opens on
reading too."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from nevo.intelligence import session_delivery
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


@pytest.mark.parametrize(
    ("state", "earlier", "opens"),
    [
        ("used", False, True),
        ("used", True, False),
        ("shown", False, False),
        ("not_shown", False, False),
        (None, False, False),
    ],
)
async def test_only_a_first_lesson_after_using_the_read_aloud_opens_on_listen(
    state, earlier, opens
) -> None:
    sitting = SimpleNamespace(id=uuid4())
    result = await session_delivery._first_lesson_opens_on_listen(
        _db(earlier_lesson=earlier), _learner(state), sitting
    )
    assert result is opens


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


# Format memory, Lydia 21 Dec: three of the last five finished lessons.

from nevo.intelligence.format_memory import lesson_format, pattern  # noqa: E402


def test_a_lesson_is_the_format_most_of_its_sections_were_in() -> None:
    choices = {"segmentChoices": {"a": {"modality": "audio"}, "b": {"modality": "audio"}}}
    assert lesson_format(choices, ["a", "b", "c"]) == "audio"
    assert lesson_format({"openingFormat": "audio"}, ["a", "b"]) == "audio"
    assert lesson_format({}, ["a", "b"]) == "text"
    tie = {"segmentChoices": {"a": {"modality": "audio"}}}
    assert lesson_format(tie, ["a", "b"]) is None


def test_three_of_the_last_five_is_a_pattern_and_it_follows_change() -> None:
    assert pattern(["audio", "text", "audio", "visual", "audio"]) == "audio"
    assert pattern(["audio", "audio", "text", "text"]) is None
    # Rolling: only the newest five count.
    assert pattern(["text", "text", "text", "audio", "audio", "audio", "audio"]) == "text"


def test_pace_and_wording_are_never_remembered() -> None:
    choices = {
        "segmentChoices": {
            "a": {"modality": "audio", "depth": "simplified", "slower": True},
        }
    }
    assert lesson_format(choices, ["a"]) == "audio"
    import inspect

    from nevo.intelligence import format_memory

    source = inspect.getsource(format_memory)
    code = source.split('"""', 2)[2]
    assert "depth" not in code and "slower" not in code
