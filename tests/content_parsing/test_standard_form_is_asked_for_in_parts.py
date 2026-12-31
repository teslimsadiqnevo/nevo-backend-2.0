# ruff: noqa: RUF001
"""S220: a step answered in standard form is asked for in parts a learner can type."""

import pytest
from pydantic import TypeAdapter

from nevo.api.lesson_contracts import CalculationVariant
from nevo.content_parsing.calculation_support import clean_support
from nevo.content_parsing.service import _validated_calculation_variant
from nevo.content_parsing.standard_form import read, written

FIRST = {"prompt": "What is half of 6.02?", "expectedInput": "numeric", "answer": 3.01}
OTHER = {"prompt": "How many moles?", "expectedInput": "numeric", "answer": 0.5}


def _checked(steps, **extra):
    variant, refused = _validated_calculation_variant({"steps": steps, **extra})
    assert refused is None and variant is not None
    TypeAdapter(CalculationVariant).validate_python(variant)
    return variant


def _last(answer, **extra):
    return {
        "stepId": "atoms",
        "prompt": "How many atoms is that?",
        "expectedInput": "numeric",
        "answer": answer,
        "unit": "atoms",
        **extra,
    }


@pytest.mark.parametrize(
    "answer",
    [
        3.01e23,
        "3.01e23",
        "3.01 x 10^23",
        "3.01 × 10²³",
        "3.01*10**23",
        "3.01 × 10^{23}",
        301 * 10**21,
    ],
)
def test_every_way_of_writing_it_becomes_two_typed_numbers(answer):
    variant = _checked([OTHER, _last(answer)])
    front, power = variant["steps"][1:]
    assert (front["answer"], power["answer"]) == (3.01, 23)
    assert [step["stepNumber"] for step in variant["steps"]] == [1, 2, 3]
    assert len({step["stepId"] for step in variant["steps"]}) == 3
    assert len({step["resultTargetId"] for step in variant["steps"]}) == 3
    assert front["requiredCharacters"] == ["."] and power["requiredCharacters"] == []
    assert front["unit"] is None and power["unit"] is None
    assert variant["answer"] == "3.01 × 10²³"


def test_a_single_standard_form_step_is_two_steps_and_enough():
    assert [step["answer"] for step in _checked([_last(3.01e23)])["steps"]] == [3.01, 23]


def test_the_front_is_not_asked_for_twice():
    variant = _checked([FIRST, _last(3.01e23)])
    assert [step["answer"] for step in variant["steps"]] == [3.01, 23]


def test_the_question_does_not_give_its_answer_away():
    variant = _checked(
        [
            {**OTHER, "answer": "6.02e23", "prompt": "One mole is 6.02 × 10²³. Write that."},
            _last(3.01e23, prompt="Write 3.01 × 10²³, from 6.02 × 10^23.", hint="It is 3.01e23."),
        ]
    )
    front = next(step for step in variant["steps"] if step["stepId"] == "atoms-front")
    assert front["prompt"].startswith("Write ?, from 6.02 × 10^23.")
    assert front["hint"] == "It is ?."


def test_a_negative_power_can_be_typed():
    variant = _checked([OTHER, _last("1.6 × 10⁻¹⁹")])
    assert [step["answer"] for step in variant["steps"][1:]] == [1.6, -19]
    assert variant["steps"][-1]["requiredCharacters"] == ["-"]
    assert variant["answer"] == "1.6 × 10⁻¹⁹"


def test_a_power_on_its_own_is_one_step():
    variant = _checked([OTHER, _last("10^6")])
    assert [step["answer"] for step in variant["steps"]] == [0.5, 6]


def test_a_small_decimal_stays_one_unless_the_lesson_uses_standard_form():
    assert _checked([OTHER, _last(0.00005)])["steps"][-1]["answer"] == "0.00005"
    asked = _checked([OTHER, _last(0.00005, prompt="Write it in standard form.")])
    assert [step["answer"] for step in asked["steps"][1:]] == [5, -5]


def test_a_stated_answer_is_written_as_a_person_writes_it():
    assert _checked([FIRST, OTHER], answer=3.01e23)["answer"] == "3.01 × 10²³"
    assert _checked([FIRST, OTHER], answer="0.6 mol")["answer"] == "0.6 mol"


@pytest.mark.parametrize(
    "answer", [98, 0.6, 1500000, "1,500", "3/4", "2x + 1", 10**12, True, "x10"]
)
def test_ordinary_answers_are_left_alone(answer):
    assert read(answer) is None
    assert written(answer) == answer
    assert _checked([OTHER, _last(answer)], answer="1")["steps"][-1]["answer"] == answer


def test_a_choice_of_standard_forms_is_still_a_choice():
    options = [{"value": item, "label": item} for item in ("3 × 10²", "3 × 10³")]
    step = _last("3 × 10²", expectedInput="selection", options=options)
    assert len(_checked([OTHER, step], answer="1")["steps"]) == 2


def test_fewer_steps_never_asks_for_one_to_be_typed():
    minis = [
        {"id": "a", "prompt": "Half of 6.02?", "input": "number", "answer": 3.01},
        {"id": "b", "prompt": "All of it?", "input": "number", "answer": "3.01 × 10²³"},
    ]
    cleaned = clean_support({"steps": [{"stepId": "atoms", "miniSteps": minis}]}, {"atoms"})
    assert [mini["id"] for mini in cleaned["atoms"]["miniSteps"]] == ["a"]
