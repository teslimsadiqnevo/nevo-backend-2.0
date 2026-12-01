"""S47: numerical support needs the numbers in a text as data.

Quantity before numeral: a child with the numerical accommodation sees a
quantity (dots, blocks) drawn before a number. The player only had the text,
so it would have had to find the numbers itself, which is the engine's job
and would differ between screens. Each segment body, check prompt and
calculation step prompt now carries its numerals: the value, the text as
written, where it sits, and whether it is small enough to draw as a quantity.
"""

from __future__ import annotations

from nevo.api.lesson_contracts import CalculationStep, ComprehensionCheckpoint
from nevo.api.response_models import LessonSegmentResponse
from nevo.content_parsing.numerals import QUANTITY_LIMIT, numerals_in


def test_numerals_are_found_with_their_place() -> None:
    text = "Ada has 3 apples and buys 12 more, then 1,500 grams of rice at 2.5 kg."
    found = numerals_in(text)
    assert [item.value for item in found] == [3, 12, 1500, 2.5]
    assert [item.text for item in found] == ["3", "12", "1,500", "2.5"]
    for item in found:
        assert text[item.start : item.end] == item.text
    assert [item.quantifiable for item in found] == [True, True, False, False]
    assert QUANTITY_LIMIT == 20


def test_numbers_inside_words_are_not_numerals() -> None:
    assert numerals_in("H2O and CO2 are written with numbers") == []
    assert numerals_in("no numbers here") == []


def test_the_three_texts_carry_them() -> None:
    check = ComprehensionCheckpoint.model_validate(
        {"id": "q1", "prompt": "What is 4 + 5?", "answerType": "numeric", "answerKey": 9}
    ).model_dump(by_alias=True, mode="json")
    assert [n["value"] for n in check["numerals"]] == [4, 5]
    step = CalculationStep.model_validate(
        {
            "stepId": "s1",
            "stepNumber": 1,
            "prompt": "Add 7 to 6",
            "expectedInput": "numeric",
            "hint": "Count on",
            "confirmationText": "Yes",
            "visualUpdate": "Show it",
            "equationState": "7 + 6 = 13",
        }
    ).model_dump(by_alias=True, mode="json")
    assert [n["value"] for n in step["numerals"]] == [7, 6]
    assert "numerals" in LessonSegmentResponse.model_json_schema(mode="serialization")["properties"]
