"""S40, C25: one approval covers a transfer set; one part can be changed alone.

Before, the four transfer items were generated together and reached a child
only through the whole checks sign-off; there was no way to approve the set as
one, nor to change one part without regenerating all four. Now a teacher
approves the set in one call, and replacing one part re-checks the pairing and
reopens that part only.
"""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from nevo.api.auth import AuthPrincipal, authenticated_principal
from nevo.db.models.content import Lesson
from tests.intelligence.test_learning_runtime_endpoints import run
from tests.intelligence.test_learning_runtime_endpoints import runtime as runtime_fixture

CONTEXTS = {
    "application_a": "sharing a pizza at a birthday party",
    "application_b": "measuring ribbon in a tailor's workshop",
    "comparison": "comparing fifths with quarters of a cake",
    "judgement": "deciding whether a friend split a bar fairly",
}


def _item(runtime, kind, context=None, prompt=None):
    return {
        "id": f"transfer-{kind}",
        "conceptId": str(runtime.ids["concept"]),
        "conceptName": "Fifths",
        "sourceSegmentId": str(runtime.ids["segment"]),
        "transferKind": kind,
        "transferContext": context or CONTEXTS[kind],
        "prompt": prompt or f"Question about {kind} and fifths?",
        "answerType": "single_choice",
        "options": ["One", "Two", "Three"],
        "answerKey": "Two",
        "authoredBy": "nevo",
        "masteryLevel": "application" if kind.startswith("application") else "analysis",
        "masteryLevelAuthoredBy": "nevo",
    }


@pytest.fixture(name="runtime")
def transfer_runtime(monkeypatch):
    for fixture in runtime_fixture.__wrapped__(monkeypatch):
        from nevo.api.lesson_review import router

        fixture.client.app.include_router(router)

        async def seed(fixture=fixture):
            async with fixture.sessions.begin() as session:
                lesson = await session.get(Lesson, fixture.ids["lesson"])
                lesson.assessment = [_item(fixture, kind) for kind in CONTEXTS]

        run(seed())
        teacher = AuthPrincipal(user_id=fixture.ids["teacher"], role="teacher", session_id=uuid4())
        fixture.client.app.dependency_overrides[authenticated_principal] = lambda t=teacher: t
        yield fixture


def _gateway(runtime, row):
    from nevo.api.ai_gateway import get_ai_gateway

    result = SimpleNamespace(
        text=json.dumps({"items": [row]}),
        fallback_used=False,
        stop_reason="end_turn",
        call_id=uuid4(),
        input_tokens=1,
        output_tokens=1,
    )
    runtime.client.app.dependency_overrides[get_ai_gateway] = lambda: SimpleNamespace(
        generate=AsyncMock(return_value=result), check_content=AsyncMock()
    )


def _approved_ids(runtime):
    from nevo.api.lesson_review import _approved_check_ids

    async def read():
        async with runtime.sessions() as session:
            return await _approved_check_ids(session, runtime.ids["lesson"])

    return {question_id for _lesson, question_id in run(read())}


def _base(runtime):
    return f"/api/v1/lessons/{runtime.ids['lesson']}/transfer-items/{runtime.ids['concept']}"


def test_one_approval_covers_the_set_and_one_part_reopens_alone(runtime):
    assert not _approved_ids(runtime) & {f"transfer-{kind}" for kind in CONTEXTS}

    response = runtime.client.put(f"{_base(runtime)}/approval")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["approved"] is True
    assert [row["kind"] for row in body["items"]] == list(CONTEXTS)
    assert all(row["approved"] for row in body["items"])
    assert {f"transfer-{kind}" for kind in CONTEXTS} <= _approved_ids(runtime)

    _gateway(
        runtime,
        {
            "kind": "application_b",
            "context": "pouring juice into glasses at a school picnic",
            "prompt": "How much juice is in each of five glasses?",
            "options": ["A fifth", "A half", "A third"],
            "answerKey": "A fifth",
        },
    )
    response = runtime.client.post(f"{_base(runtime)}/application_b/replace")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["approved"] is False
    by_kind = {row["kind"]: row["approved"] for row in body["items"]}
    assert by_kind == {
        "application_a": True,
        "application_b": False,
        "comparison": True,
        "judgement": True,
    }
    assert "transfer-application_b" not in _approved_ids(runtime)

    assert runtime.client.put(f"{_base(runtime)}/approval").json()["approved"] is True


def test_a_replacement_that_does_not_pair_changes_nothing(runtime):
    _gateway(
        runtime,
        {
            "kind": "application_b",
            "context": CONTEXTS["application_a"],
            "prompt": "A different question about pizza slices?",
            "options": ["One", "Two", "Three"],
            "answerKey": "One",
        },
    )

    response = runtime.client.post(f"{_base(runtime)}/application_b/replace")

    assert response.status_code == 502, response.text
    assert response.json()["detail"]["code"] == "transfer_pairing_invalid"

    async def read():
        async with runtime.sessions() as session:
            return (await session.get(Lesson, runtime.ids["lesson"])).assessment

    stored = {item["transferKind"]: item for item in run(read())}
    assert stored["application_b"]["transferContext"] == CONTEXTS["application_b"]


def test_an_incomplete_set_cannot_be_approved_as_one(runtime):
    async def drop():
        async with runtime.sessions.begin() as session:
            lesson = await session.get(Lesson, runtime.ids["lesson"])
            lesson.assessment = [
                item for item in lesson.assessment if item["transferKind"] != "judgement"
            ]

    run(drop())

    response = runtime.client.put(f"{_base(runtime)}/approval")

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "transfer_set_incomplete"
