"""S50: each calculation step says how it is laid out.

CalculationScaffold.kind names a drawing (bar, array, dots, place_value,
number_line), not how the working is set out. The player needed that per
step: table, vertical, equation, grid or formula.
"""

from __future__ import annotations

import pytest

from nevo.api.lesson_contracts import CalculationVariant


def _variant(assembles: str, *, scaffold=None, layout=None, answer=5):
    step = {
        "stepId": "s1",
        "stepNumber": 1,
        "prompt": "Work it out",
        "expectedInput": "numeric",
        "hint": "Go step by step",
        "answer": answer,
        "confirmationText": "Yes",
        "visualUpdate": "Show it",
        "equationState": assembles,
        "assembles": assembles,
        "input": "number",
    }
    if layout:
        step["layout"] = layout
    variant = {
        "fullEquation": assembles,
        "answer": answer,
        "completionStatement": "Done",
        "steps": [step],
    }
    if scaffold:
        variant["scaffold"] = scaffold
    return CalculationVariant.model_validate(variant).model_dump(by_alias=True, mode="json")


@pytest.mark.parametrize(
    ("assembles", "scaffold", "layout"),
    [
        ("I = (P x R x T) / 100", None, "formula"),
        ("245 + 378 = 623", None, "vertical"),
        ("3 + 2 = 5", None, "equation"),
        ("3 x 4 = 12", {"kind": "array", "parts": 4, "rows": 3}, "grid"),
        ("300 + 40 + 5 = 345", {"kind": "place_value", "parts": 3}, "table"),
    ],
)
def test_every_step_has_a_layout(assembles, scaffold, layout) -> None:
    (step,) = _variant(assembles, scaffold=scaffold)["steps"]
    assert step["layout"] == layout


def test_an_authored_layout_is_kept() -> None:
    (step,) = _variant("3 + 2 = 5", layout="table")["steps"]
    assert step["layout"] == "table"
