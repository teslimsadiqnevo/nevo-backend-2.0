"""S78 a step's working as data, S130 one line per step, S153 unsure readings."""

from __future__ import annotations

import importlib.util
from pathlib import Path

from nevo.api.lesson_contracts import CalculationStep
from nevo.api.product_learning import _needs_look, _uncertainty
from nevo.content_parsing.service import _validated_calculation_variant, calculation_working


def test_a_table_step_carries_its_cells_and_the_asked_one() -> None:
    working = calculation_working(
        {
            "headers": ["Pens", "Cost"],
            "rows": [[1, 40], [3, 120], [5, "?"]],
            "asked": {"row": 2, "column": 1},
        },
        "table",
    )

    assert working == {
        "kind": "table",
        "headers": ["Pens", "Cost"],
        "rows": [["1", "40"], ["3", "120"], ["5", "?"]],
        "asked": {"row": 2, "column": 1},
    }


def test_a_vertical_step_and_a_grid_step() -> None:
    vertical = calculation_working(
        {"operands": ["347", "128"], "operator": "+", "askedPlace": "tens"}, "vertical"
    )
    grid = calculation_working(
        {
            "rowHeaders": ["20", "3"],
            "columnHeaders": ["10", "4"],
            "cells": [["200", "80"], ["30", "?"]],
            "asked": {"row": 1, "column": 1},
        },
        "grid",
    )

    assert vertical == {
        "kind": "vertical",
        "operands": ["347", "128"],
        "operator": "+",
        "askedPlace": "tens",
    }
    assert grid is not None and grid["cells"] == [["200", "80"], ["30", "?"]]


def test_working_that_does_not_fit_its_layout_is_dropped() -> None:
    ragged = {"headers": ["a", "b"], "rows": [["1"]], "asked": {"row": 0, "column": 0}}
    outside = {"headers": ["a"], "rows": [["1"]], "asked": {"row": 3, "column": 0}}

    assert calculation_working(ragged, "table") is None
    assert calculation_working(outside, "table") is None
    assert calculation_working({"operands": ["1", "2"]}, "vertical") is None
    assert calculation_working({"headers": ["a"]}, "equation") is None


def test_the_step_contract_carries_working_and_note() -> None:
    variant, refusal = _validated_calculation_variant(
        {
            "expression": "347 + 128",
            "answer": 475,
            "steps": [
                {
                    "stepId": "s1",
                    "prompt": "Add the tens.",
                    "expectedInput": "numeric",
                    "answer": 7,
                    "layout": "vertical",
                    "working": {"operands": ["347", "128"], "operator": "+", "askedPlace": "tens"},
                    "note": "add the tens column",
                    "assembles": "347 + 128 = ?",
                },
                {
                    "stepId": "s2",
                    "prompt": "And the total?",
                    "expectedInput": "numeric",
                    "answer": 475,
                    "assembles": "347 + 128 = 475",
                },
            ],
        }
    )

    assert refusal is None and variant is not None
    first = CalculationStep.model_validate(variant["steps"][0]).model_dump(by_alias=True)
    assert first["working"]["askedPlace"] == "tens"
    assert first["note"] == "add the tens column"
    assert CalculationStep.model_validate(variant["steps"][1]).working is None


def test_an_unsure_section_says_why_in_a_closed_code() -> None:
    assert _uncertainty(["boundary_unclear"]) == {
        "uncertain": True,
        "uncertainReason": "boundary_unclear",
    }
    assert _uncertainty(["deterministic_parse_used", "boundary_unclear"])["uncertainReason"] == (
        "section_not_formatted"
    )
    assert _uncertainty(["safety_hold"]) == {"uncertain": False, "uncertainReason": None}


def test_an_upload_needs_a_look_for_missing_pages_or_unsure_sections() -> None:
    structure = {
        "failedPages": [3],
        "segments": [
            {"uncertainReason": None},
            {"uncertainReason": "boundary_unclear"},
            {"uncertainReason": "boundary_unclear"},
        ],
    }

    assert _needs_look(structure) == {
        "needsLook": True,
        "needsLookReasons": ["pages_not_read", "boundary_unclear"],
    }
    assert _needs_look({}) == {"needsLook": False, "needsLookReasons": []}


def test_the_prompt_asks_for_all_three() -> None:
    path = next(Path("alembic/versions").glob("20261217_0192_*.py"))
    spec = importlib.util.spec_from_file_location("m0192", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    assert "askedPlace" in module.ADDITION
    assert "each line of working on its own line" in module.ADDITION
    assert "uncertain_boundary" in module.ADDITION
