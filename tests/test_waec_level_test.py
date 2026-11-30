"""The WAEC level test checks the parser's own words, and its cases stay whole."""

import importlib.util
import inspect
import json
from pathlib import Path

from nevo.content_parsing import service
from nevo.content_parsing.levels import LEVEL_RULE

ROOT = Path(__file__).resolve().parents[1]


def _script():
    spec = importlib.util.spec_from_file_location("waec", ROOT / "scripts" / "waec_level_test.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_parser_sends_the_rule_the_test_checks() -> None:
    assert "LEVEL_RULE" in inspect.getsource(service)
    assert LEVEL_RULE in _script().SYSTEM


def test_all_144_cases_are_there() -> None:
    cases = json.loads((ROOT / "evaluations" / "waec_level_cases.json").read_text())["cases"]
    assert len(cases) == 144
    assert {c["examinerLevel"] for c in cases} == {"knowledge", "application", "analysis"}
    assert sum(_script().usable(c) for c in cases) == 102


def test_an_unreadable_reply_counts_as_omitted() -> None:
    script = _script()
    assert script.parse_level('{"masteryLevel": "analysis"}') == "analysis"
    assert script.parse_level("{}") == script.UNCLEAR
    assert script.parse_level("no json") == script.UNCLEAR
