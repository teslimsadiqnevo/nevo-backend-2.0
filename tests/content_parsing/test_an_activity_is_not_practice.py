"""Lydia, 24 Dec: an activity stays in the lesson and is never offered as Practice."""

from types import SimpleNamespace

import pytest

from nevo.api.lesson_contracts import student_activity, student_modalities

STEPS = [{"id": "1", "instruction": "Fill the beaker."}, {"id": "2", "instruction": "Record it."}]


def _segment(**extra):
    return SimpleNamespace(
        **{
            "id": "s",
            "body": "Fill the beaker. Record it.",
            "content_type": "worked_example",
            "title": "Water",
            "available_modalities": ["text", "interactive"],
            "audio_variant": None,
            "visual_variant": None,
            "calculation_variant": None,
            "interactive_variant": None,
            "comprehension_checkpoints": [],
            **extra,
        }
    )


@pytest.mark.parametrize("materials", [["A beaker"], []])
def test_an_activity_is_sent_but_not_offered(materials) -> None:
    # An empty list proves nothing: two real experiments carry one.
    segment = _segment(
        interactive_variant={"type": "activity", "materials": materials, "steps": STEPS}
    )
    assert "interactive" not in student_modalities(segment)
    assert "text" in student_modalities(segment)
    assert student_activity(segment)["steps"] == STEPS


def test_a_calculation_still_offers_its_solver() -> None:
    segment = _segment(
        content_type="calculation", calculation_variant={"steps": [{"id": "1", "prompt": "2 + 2"}]}
    )
    assert "interactive" in student_modalities(segment)
