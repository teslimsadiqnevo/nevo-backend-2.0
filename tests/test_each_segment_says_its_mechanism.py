"""S35: each segment says which mechanism teaches it.

The engine decides per block, when a lesson is prepared, whether it is a
co-construction (a worked calculation the child builds step by step), an
interactive activity, or an explanation. That decision was recorded in the
harness trace and never sent, so the player could not enter its
co-construction state. Now it is on every segment of the lesson payload.
"""

from __future__ import annotations

from nevo.api.response_models import LessonSegmentResponse
from nevo.harness import trace


def _segment(**extra):
    return {
        "id": "00000000-0000-0000-0000-000000000001",
        "segmentKey": "s1",
        "sequenceOrder": 1,
        "contentType": "explanatory_text",
        "title": "Fifths",
        "body": "Five fifths make a whole.",
        "availableModalities": ["text"],
        "comprehensionCheckpoints": [],
        **extra,
    }


CALCULATION = {
    "fullEquation": "2 + 3 = 5",
    "answer": 5,
    "completionStatement": "Done",
    "steps": [
        {
            "stepId": "s1",
            "stepNumber": 1,
            "prompt": "Add 2 and 3",
            "expectedInput": "numeric",
            "hint": "Count on",
            "answer": 5,
            "confirmationText": "Yes",
            "visualUpdate": "Show it",
            "equationState": "2 + 3 = 5",
            "assembles": "2 + 3 = 5",
            "input": "number",
        }
    ],
}


def test_a_worked_calculation_is_co_construction() -> None:
    body = LessonSegmentResponse.model_validate(
        _segment(contentType="calculation", calculationVariant=CALCULATION)
    ).model_dump(by_alias=True, mode="json")
    assert body["mechanism"] == "co_construction"


def test_plain_text_is_explanation() -> None:
    body = LessonSegmentResponse.model_validate(_segment()).model_dump(by_alias=True, mode="json")
    assert body["mechanism"] == "explanation"


def test_the_payload_and_the_trace_name_the_same_three() -> None:
    assert trace.CO_CONSTRUCTION == "co_construction"
    schema = LessonSegmentResponse.model_json_schema(mode="serialization")
    assert set(schema["properties"]["mechanism"]["enum"]) == {
        "co_construction",
        "interactive",
        "explanation",
    }


def test_the_offline_package_says_the_same() -> None:
    from nevo.api.response_models import OfflinePackageSegment

    body = OfflinePackageSegment.model_validate(
        {
            "id": "00000000-0000-0000-0000-000000000001",
            "key": "s1",
            "body": "Add 2 and 3",
            "contentType": "calculation",
            "sequenceOrder": 1,
            "modalityVariants": {"calculation": CALCULATION},
        }
    ).model_dump(by_alias=True, mode="json")
    assert body["mechanism"] == "co_construction"
    assert [n["value"] for n in body["numerals"]] == [2, 3]
