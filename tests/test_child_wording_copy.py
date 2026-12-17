"""No wording written in the code names a child's difficulty (Lydia's checklist, 12).

Every string literal in src/nevo, docstrings aside, is checked against the
child-facing list, so a new break offer or feedback line cannot bring one
back. The guard at the edge (nevo.safety.child_wording) is the second line.
"""

import ast
from pathlib import Path

from nevo.safety.child_wording import NEUTRAL, clean, find

SRC = Path(__file__).resolve().parents[1] / "src" / "nevo"


def _docstrings(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                yield id(body[0].value)


def test_no_listed_phrase_in_any_wording_in_the_code():
    hits = []
    for path in SRC.rglob("*.py"):
        if path.name == "child_wording.py":
            continue
        tree = ast.parse(path.read_text())
        skip = set(_docstrings(tree))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in skip
                and (phrase := find(node.value))
            ):
                hits.append(f"{path.relative_to(SRC)}:{node.lineno} {phrase!r}")
    assert not hits, hits


def test_learner_fields_are_cleaned_and_lesson_text_is_left():
    payload = {
        "studentMessage": "You are struggling, try again",
        "guidedQuestions": ["What does a weak acid do?", "Are you behind your class?"],
        "body": "A slow reader in the story keeps going.",
        "items": [{"feedback": "You're failing this one"}],
    }
    cleaned, hits = clean(payload, path="/x", replace=True)
    assert hits == 3
    assert cleaned["studentMessage"] == NEUTRAL
    assert cleaned["guidedQuestions"] == ["What does a weak acid do?"]
    assert cleaned["body"] == payload["body"], "lesson text is never rewritten"
    assert cleaned["items"][0]["feedback"] == NEUTRAL


def test_log_mode_changes_nothing():
    payload = {"studentMessage": "You are struggling"}
    cleaned, hits = clean(payload, path="/x", replace=False)
    assert hits == 1 and cleaned == payload


def _app(learner: bool):
    from fastapi import FastAPI, Request
    from fastapi.testclient import TestClient

    from nevo.safety.child_wording import guard

    app = FastAPI()
    app.middleware("http")(guard)

    @app.get("/say")
    async def say(request: Request):
        request.state.learner = learner
        return {"studentMessage": "You are struggling with this", "body": "A slow reader."}

    return TestClient(app)


def test_a_learner_never_sees_a_listed_phrase():
    assert _app(True).get("/say").json() == {
        "studentMessage": NEUTRAL,
        "body": "A slow reader.",
    }


def test_anyone_else_sees_the_response_unchanged():
    assert _app(False).get("/say").json()["studentMessage"] == "You are struggling with this"


def test_a_pupil_and_a_me_account_are_marked_as_learners():
    from types import SimpleNamespace
    from uuid import uuid4

    from nevo.api.auth import _note_learner
    from nevo.domain.auth.entities import AuthPrincipal

    def marked(role, account_type):
        request = SimpleNamespace(state=SimpleNamespace())
        principal = AuthPrincipal(uuid4(), role, uuid4(), account_type=account_type)
        _note_learner(request, principal)
        return request.state.learner

    assert marked("student", "school")
    assert marked("student", "individual")
    assert not marked("teacher", "school")
    assert not marked("admin", "school")


def test_s70_every_get_in_touch_sentence_says_how():
    """Lydia's 10 Nov rule: no "tell us" or "share the reference" without the route."""

    import re

    hits = []
    for path in SRC.rglob("*.py"):
        text = path.read_text()
        for match in re.finditer(r"tell us the|share the reference", text, re.IGNORECASE):
            hits.append(f"{path.relative_to(SRC)}:{text[: match.start()].count(chr(10)) + 1}")
    assert not hits, hits


def test_s74_a_held_report_draft_is_not_called_lesson_content():
    from nevo.ai_gateway.safety import SafetyBlocked
    from nevo.api.ai_gateway import public_ai_error

    error = SafetyBlocked()
    message = public_ai_error(error, audience="teacher", about="report").detail["message"]
    assert "report draft" in message and "lesson" not in message


def test_s69_a_short_lesson_says_why_it_has_no_modules():
    from nevo.content_parsing.modules import no_modules_reason

    assert no_modules_reason(4, []) == "short"
    assert no_modules_reason(9, []) == "not_proposed"
    assert no_modules_reason(9, [object()]) is None


def test_s83_the_server_marks_a_trial_from_what_was_shown():
    from nevo.intelligence.baseline import mark_from_stimulus

    assert mark_from_stimulus(response="left", left_count=12, right_count=9) is True
    assert mark_from_stimulus(response="LEFT", left_count=9, right_count=12) is False
    assert mark_from_stimulus(response="LEFT", left_count=9, right_count=9) is None
    assert mark_from_stimulus(
        response=None, presented_sequence=["3", "7", "1"], recalled_sequence=["3", "7", "1"]
    )
    assert not mark_from_stimulus(
        response=None, presented_sequence=["3", "7", "1"], recalled_sequence=["3", "1", "7"]
    )
    assert mark_from_stimulus(response="right", target="RIGHT") is True
    assert mark_from_stimulus(response="anything") is None


def test_s86_pace_is_named_against_the_lessons_plan():
    from nevo.api.insights import lesson_pace

    assert lesson_pace(10, 20) == "quicker_than_planned"
    assert lesson_pace(20, 20) == "about_as_planned"
    assert lesson_pace(40, 20) == "longer_than_planned"
    assert lesson_pace(20, 0) is None


def test_s120_one_rule_for_the_mechanism():
    from nevo.harness.trace import block_mechanism

    assert block_mechanism({"type": "co_construction", "steps": []}, None) == "co_construction"
    assert block_mechanism({"steps": [{}]}, None) == "co_construction"
    assert block_mechanism({"type": "something_else"}, {"kind": "x"}) == "interactive"
    assert block_mechanism({}, {}) == "explanation"
    assert block_mechanism(None, None) == "explanation"


def test_s88_the_reviewed_answer_is_the_label_a_child_reads():
    from nevo.api.product_learning import reviewed_answer

    question = {
        "answerKey": "b",
        "options": [{"value": "a", "label": "4"}, {"value": "b", "label": "6"}],
    }
    assert reviewed_answer(question) == "6"
    assert reviewed_answer({"acceptedAnswers": ["12", "twelve"]}) == "12"
    assert reviewed_answer({"answer": 7}) == "7"
    assert reviewed_answer({}) is None


def test_s87_co_construction_starts_after_the_chunk_that_states_it():
    from nevo.api.response_models import co_construction_chunk

    chunks = [
        ("c1", "Fractions share a whole."),
        ("c2", "Work out 3 + 4 = ?"),
        ("c3", "Well done."),
    ]
    assert co_construction_chunk(chunks, ["3+4", "3 + 4 = 7"]) == "c2"
    assert co_construction_chunk(chunks, ["9 x 9"]) == "c3"
    assert co_construction_chunk([], ["3+4"]) is None


def test_s106_s110_teacher_lines_stay_off_until_lydia_approves(monkeypatch):
    from nevo.insights import teacher_lines

    assert teacher_lines.TEACHER_LINES_ON is False
    assert teacher_lines.sitting_note(["fractions"], []) is None
    assert teacher_lines.good_to_know({"ratio": 5}) is None
    monkeypatch.setattr(teacher_lines, "TEACHER_LINES_ON", True)
    assert teacher_lines.sitting_note(["fractions", "ratio"], ["ratio"]) == (
        "Worked on fractions and ratio; ratio needs another look."
    )
    assert teacher_lines.good_to_know({"ratio": 2}) is None
    assert teacher_lines.good_to_know({"ratio": 4, "area": 3}).startswith("4 children")


def test_s109_reading_may_affect_is_the_engines_call():
    from nevo.insights.service import reading_may_affect

    assert reading_may_affect(0.8, 0.5, 3) is True
    assert reading_may_affect(0.8, 0.5, 2) is False
    assert reading_may_affect(0.6, 0.5, 5) is False


def test_s116_a_picture_safety_refused_carries_the_uploads_note():
    from types import SimpleNamespace

    from nevo.content_parsing.service import VISUAL_BLOCKED_MESSAGE
    from nevo.media_review.service import _review_notes

    segment = SimpleNamespace(segment_key="s2")
    refused = SimpleNamespace(kind="image", failure_code="content_safety_blocked")
    assert _review_notes(refused, segment) == [
        {"code": "visual_blocked_by_safety", "segment": "s2", "message": VISUAL_BLOCKED_MESSAGE}
    ]
    other = SimpleNamespace(kind="image", failure_code="generation_unavailable")
    assert _review_notes(other, segment) == []


def test_s82_a_probe_passage_is_the_sections_opening_and_never_gives_the_answer():
    import asyncio
    from types import SimpleNamespace

    from nevo.api import probe

    long = "Plants make food from light. " * 30
    assert probe.opening_passage("First para here.\n\nSecond.") == "First para here."
    passage = probe.opening_passage(long)
    assert passage and len(passage) <= probe.CONTEXT_LIMIT and passage.endswith(".")

    class Session:
        def __init__(self, body):
            self.body = body

        async def scalar(self, _):
            return self.body

    item = SimpleNamespace(
        lesson_id=1,
        concept_id=2,
        correct_option="option-2",
        options=[{"value": "option-1", "label": "Water"}, {"value": "option-2", "label": "Light"}],
    )
    gives_it = asyncio.run(probe.probe_context(Session("Plants need light to grow."), item))
    assert gives_it is None
    safe = asyncio.run(probe.probe_context(Session("Plants grow in many places."), item))
    assert safe == "Plants grow in many places."


def test_s140_a_backward_recall_is_marked_against_the_reverse():
    from nevo.intelligence.baseline import mark_from_stimulus

    shown, back = ["A", "B", "C"], ["c", "b", "a"]
    assert (
        mark_from_stimulus(response=None, presented_sequence=shown, recalled_sequence=back) is False
    )
    assert (
        mark_from_stimulus(
            response=None,
            presented_sequence=shown,
            recalled_sequence=back,
            recall_direction="backward",
        )
        is True
    )
    assert (
        mark_from_stimulus(
            response=None,
            presented_sequence=shown,
            recalled_sequence=shown,
            recall_direction="backward",
        )
        is False
    )


def test_s141_an_expected_response_is_marked_on_the_server():
    from nevo.intelligence.baseline import mark_from_stimulus

    assert mark_from_stimulus(response="Same ", expected_response="same") is True
    assert mark_from_stimulus(response="different", expected_response="same") is False
    # No response: nothing to mark, left to the caller.
    assert mark_from_stimulus(response=None, expected_response="true") is None


def test_s140_s141_the_trial_takes_both_fields():
    from nevo.api.frontend_unblockers import BaselineTrial, _trial_correct

    fields = BaselineTrial.model_fields
    assert fields["recall_direction"].alias == "recallDirection"
    assert fields["expected_response"].alias == "expectedResponse"
    trial = BaselineTrial.model_validate(
        {
            "dimension": "reading",
            "response": "TRUE",
            "expectedResponse": "true",
            "correct": False,
        }
    )
    assert _trial_correct(trial) is True
