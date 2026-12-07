"""Contracts raised from the student console on 26 September."""

from __future__ import annotations

import inspect

from nevo.api.auth import SessionResponse
from nevo.api.lesson_contracts import CalculationVariant
from nevo.api.product_learning import ProgressWrite, save_lesson_progress
from nevo.shared_devices.repositories import (
    SHARED_DEVICE_AVATARS,
    SHARED_DEVICE_COLOURWAYS,
    SHARED_DEVICE_SHAPES,
)
from nevo.api.response_models import (
    LessonProgressResponse,
    LessonSessionResponse,
    PinClearedResponse,
)
from nevo.content_parsing.service import _validated_calculation_variant
from nevo.db.base import Base


def calculation() -> dict[str, object]:
    return {
        "fullEquation": "3/5 + 1/5",
        "answer": "4/5",
        "scaffold": {
            "kind": "bar",
            "parts": 5,
            "rows": 1,
            "marks": [3, 1],
            "labels": ["3/5", "1/5"],
        },
        "steps": [
            {
                "stepId": "s1",
                "stepNumber": 1,
                "prompt": "How many fifths altogether?",
                "expectedInput": "numeric",
                "input": "number",
                "targets": [4],
                "answer": 4,
                "assembles": "3/5 + 1/5 = ?/5",
                "hint": "Add the pieces.",
                "confirmationText": "Four fifths.",
                "visualUpdate": "Shade four pieces.",
                "equationState": "3/5 + 1/5 = 4/5",
            },
            {
                "stepId": "s2",
                "stepNumber": 2,
                "prompt": "Choose the fraction.",
                "expectedInput": "selection",
                "input": "choice",
                "targets": ["4/5", "3/5"],
                "answer": "4/5",
                "options": [
                    {"value": "4/5", "label": "4/5"},
                    {"value": "3/5", "label": "3/5"},
                ],
                "assembles": "3/5 + 1/5 = 4/5",
                "hint": "Keep the denominator.",
                "confirmationText": "That is it.",
                "visualUpdate": "Hold four shaded pieces.",
                "equationState": "3/5 + 1/5 = 4/5",
            },
        ],
        "completionStatement": "You combined like fractions.",
        "scaffoldImage": {"imageUrl": "https://wrong.example/scaffold.png"},
    }


def test_calculation_payload_is_renderer_ready_and_drops_generated_scaffold_images() -> None:
    payload, review = _validated_calculation_variant(calculation())
    assert review is None
    assert payload is not None
    assert payload["expression"] == "3/5 + 1/5"
    assert payload["scaffold"]["kind"] == "bar"
    assert payload["scaffold"]["parts"] == 5
    assert payload["scaffold"]["rows"] == 1
    assert payload["scaffold"]["marks"] == [3, 1]
    assert payload["scaffold"]["labels"] == ["3/5", "1/5"]
    assert payload["scaffold"]["markIds"] == ["mark-1", "mark-2"]
    assert payload["steps"][0]["input"] == "number"
    assert payload["steps"][0]["assembles"] == "3/5 + 1/5 = ?/5"
    assert "scaffoldImage" not in payload
    CalculationVariant.model_validate(payload)


def test_the_result_is_typed_without_a_score_and_never_reroutes() -> None:
    session_fields = LessonSessionResponse.model_fields
    progress_fields = LessonProgressResponse.model_fields
    assert {"depth", "rerouted_from_session_id"} <= set(session_fields)
    assert {"result_state", "reroute"} <= set(progress_fields)
    assert not ({"score", "percentage", "correct_count"} & set(progress_fields))
    payload = ProgressWrite.model_validate(
        {
            "sessionId": "00000000-0000-0000-0000-000000000001",
            "status": "completed",
            "resultState": "nothing_landed",
        }
    )
    assert payload.result_state == "nothing_landed"
    # Since the comprehension gates (f15134d, 23 October): assessment
    # answers do not reopen or reroute a completed lesson, so "nothing
    # landed" no longer starts a lower-depth sitting behind the child's back.
    source = inspect.getsource(save_lesson_progress)
    assert 'delivery_depth="lower"' not in source
    assert "rerouted_from_session_id=lesson_session.id" not in source


def test_pin_delivery_responses_carry_the_length() -> None:
    # PinIssueResponse is gone with the endpoint that issued a PIN to an
    # adult. The length still travels, now on the clear. SCRUM-216.
    assert PinClearedResponse.model_fields["pin_length"].default == 4
    assert "pin" not in PinClearedResponse.model_fields
    assert "pin_length" in SessionResponse.model_fields
    assert "pin_change_required" in SessionResponse.model_fields


def test_shared_device_identity_has_eighteen_unique_combinations() -> None:
    """Eighteen to choose from, and the choice is the child's own.

    The per-device unique constraint was the guard here, and SCRUM-314
    removed it: the avatar belongs to the child, so a child who already owns
    one keeps it on a tablet where another child owns the same one. Kept as
    a constraint it would have refused to provision them at all, which is
    the identity changing per device that the ruling removes.

    Eighteen combinations against a maximum of six tiles a device, so
    avoiding a collision at selection has room to work.
    """

    assert len(SHARED_DEVICE_SHAPES) == 6
    assert len(SHARED_DEVICE_COLOURWAYS) == 3
    assert len(SHARED_DEVICE_AVATARS) == len(set(SHARED_DEVICE_AVATARS)) == 18
    table = Base.metadata.tables["shared_device_profiles"]
    unique_columns = {
        tuple(column.name for column in constraint.columns)
        for constraint in table.constraints
        if constraint.__class__.__name__ == "UniqueConstraint"
    }
    assert ("device_id", "avatar_shape", "avatar_colourway") not in unique_columns
    # One tile per child per device still holds.
    assert ("device_id", "student_id") in unique_columns
