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
