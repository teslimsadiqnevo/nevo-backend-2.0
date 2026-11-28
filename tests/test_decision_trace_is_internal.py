"""The decision trace is internal (harness spec section 2).

"No part of it is served to a learner, a teacher or a school." Routes may
write to it (nevo.harness.trace.record); none may read it or carry its
fields. Held here by the source, so a route added later that reads the table
fails this test rather than a review.
"""

import ast
from pathlib import Path

import pytest

API = Path(__file__).resolve().parents[1] / "src" / "nevo" / "api"
#: What reading the trace would have to mention.
READS = ("DecisionTrace", "decision_traces", "signals_missing", "signals_used")
#: The one name a route may use from the harness: writing a decision.
WRITES = {"record", "lesson_prepared", "check"}


@pytest.mark.parametrize("path", sorted(API.rglob("*.py")), ids=lambda p: p.name)
def test_no_route_reads_the_trace(path):
    source = path.read_text()
    for name in READS:
        assert name not in source, f"{path.name} mentions {name}"
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "nevo.db.models.decision_trace":
            raise AssertionError(f"{path.name} imports the trace model")
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "trace"
        ):
            assert node.attr in WRITES, f"{path.name} uses trace.{node.attr}"


def test_no_response_model_carries_a_trace_field():
    from nevo.main import app

    schema = str(app.openapi())
    for name in ("signalsUsed", "signalsMissing", "signals_used", "signals_missing"):
        assert name not in schema, name


def test_the_mechanism_of_a_block():
    from types import SimpleNamespace

    from nevo.harness.trace import mechanism

    assert mechanism(SimpleNamespace(calculation_variant={"type": "co_construction"})) == (
        "co_construction"
    )
    assert mechanism(SimpleNamespace(calculation_variant=None, interactive_variant={"x": 1})) == (
        "interactive"
    )
    assert mechanism(SimpleNamespace(calculation_variant=None, interactive_variant=None)) == (
        "explanation"
    )


def test_signals_split_into_used_and_missing():
    from nevo.harness.trace import signals

    assert signals(concept_mastery=False, placement=True) == (["placement"], ["concept_mastery"])
