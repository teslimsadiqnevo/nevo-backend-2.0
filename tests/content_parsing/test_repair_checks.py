"""What a repair must pass before anybody sees it."""

import pytest

from nevo.content_parsing.repair import (
    agrees,
    cause_of,
    ends_at_answer,
    faithful,
    with_parts,
    without_parts,
)
from nevo.ops.dashboard.lesson_repairs import render
from nevo.ops.dashboard.shell import Period

SOURCE = "Water boils at 100 degrees. It freezes at 0 degrees, and ice floats on water."


@pytest.mark.parametrize(
    "said,answer,expected",
    [
        (0.6, 0.6, True),
        ("0.60", 0.6, True),
        (16.67, 16.666, True),
        (17, 16.666, False),
        (0, 0, True),
        ("3.01e23", "3.01 \u00d7 10\u00b2\u00b3", True),
        ("3.01e22", "3.01 \u00d7 10\u00b2\u00b3", False),
        (None, 0.6, False),
        ("mass", "mass", True),
        ("The mass", "mass", True),
        ("The volume", "mass", False),
    ],
)
def test_the_second_answer_must_agree(said, answer, expected):
    options = [{"value": "mass", "label": "The mass"}, {"value": "vol", "label": "The volume"}]
    step = {"answer": answer, "options": options if isinstance(answer, str) else []}
    assert agrees(said, step) is expected


@pytest.mark.parametrize(
    "bodies,why",
    [
        ([SOURCE], None),
        (["Water boils at 100 degrees.", "It freezes at 0 degrees. Ice floats on water."], None),
        (["Water boils."], "text_not_kept"),
        ([SOURCE + " Salt raises this to 104."], "figures_made_up"),
        (
            [SOURCE + " Penguins, volcanoes, trumpets, bicycles and orchestras enjoy theatre."],
            "text_made_up",
        ),
        ([""], "text_not_kept"),
    ],
)
def test_rewritten_text_is_the_source_said_again(bodies, why):
    assert faithful(SOURCE, bodies) == why


def test_the_cause_kept_is_the_parsers_own_and_not_its_consequence():
    lost = "calculation_segment_has_no_interactive_delivery"
    assert cause_of("calculation_steps", [lost, "calculation_variant_missing_answer"]) == (
        "calculation_variant_missing_answer"
    )
    assert cause_of("calculation_steps", []) == lost
    assert cause_of("raw_text", [lost]) == "deterministic_parse_used"


def test_an_upload_names_the_new_parts_and_forgets_them_on_undo():
    before = {
        "segments": [{"segmentKey": "a", "title": "Old"}],
        "lessons": [{"modules": [{"segmentIds": ["a", "b"]}]}],
    }
    after = with_parts(before, "a", "New", ["a-2"])
    assert after["lessons"][0]["modules"][0]["segmentIds"] == ["a", "a-2", "b"]
    assert with_parts(without_parts(after, {"a-2"}), "a", "Old", []) == before


def test_the_ops_page_shows_each_result_and_escapes_it():
    from datetime import date

    from nevo.db.models.lesson_repair import STATUSES

    body = render(
        {
            "found": 1,
            "counts": dict.fromkeys(STATUSES, 0) | {"failed": 1},
            "lastRun": {
                "finishedAt": "2027-01-01T06:00:00",
                "status": "succeeded",
                "summary": "<b>",
            },
            "recurring": [{"cause": "deterministic_parse_used", "lessons": 3, "sections": 9}],
            "repairs": [
                {
                    "foundAt": "2027-01-01T06:00:00",
                    "route": "individual",
                    "lessonId": "abc",
                    "section": 4,
                    "kind": "raw_text",
                    "cause": "deterministic_parse_used",
                    "status": "failed",
                    "note": "figures_made_up",
                }
            ],
            "rowLimit": 200,
        },
        Period(date(2026, 12, 1), date(2027, 1, 1)),
    )
    assert "Figures made up" in body and "Deterministic parse used" in body
    assert "&lt;b&gt;" in body and "<b>." not in body


@pytest.mark.parametrize(
    "answer,typed,expected",
    [
        ("24", [6, 24], True),
        ("1145.19", [1145.19, 733.81], False),
        ("3.01 \u00d7 10\u00b2\u00b3", [3.01, 23], True),
    ],
)
def test_the_steps_stop_at_the_answer(answer, typed, expected):
    variant = {"answer": answer, "steps": [{"answer": item, "options": []} for item in typed]}
    assert ends_at_answer(variant) is expected


def test_a_last_choice_after_the_answer_is_fine():
    steps = [{"answer": 220000, "options": []}, {"answer": "D", "options": [{"value": "D"}]}]
    assert ends_at_answer({"answer": "220000", "steps": steps})
