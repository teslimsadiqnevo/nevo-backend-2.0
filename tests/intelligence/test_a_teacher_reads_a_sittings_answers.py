"""S23: a teacher or admin reads every answer in one sitting, with any correction.

The write (POST .../attempts/{attemptId}/mark, L67) was live with nothing to
read the answers from. The read gives the question as asked, the child's
answer, Nevo's own mark, the mark now, and the newest correction.
"""

from uuid import uuid4

import pytest

from nevo.api.auth import authenticated_principal
from nevo.domain.auth.entities import AuthPrincipal
from nevo.db.models.account import User
from tests.intelligence.test_learning_runtime_endpoints import answer, run, start
from tests.intelligence.test_learning_runtime_endpoints import runtime as runtime_fixture


@pytest.fixture(name="runtime")
def staff_runtime(monkeypatch):
    for fixture in runtime_fixture.__wrapped__(monkeypatch):
        admin = uuid4()

        async def seed(fixture=fixture, admin=admin):
            async with fixture.sessions.begin() as session:
                session.add(
                    User(
                        id=admin,
                        school_id=fixture.ids["school"],
                        role="senco_admin",
                        auth_method="email_password",
                        first_name="Ada",
                        last_name="Admin",
                        status="active",
                    )
                )

        run(seed())
        fixture.ids["admin"] = admin
        yield fixture


def _as(runtime, user_id, role):
    principal = AuthPrincipal(user_id=user_id, role=role, session_id=uuid4())
    runtime.client.app.dependency_overrides[authenticated_principal] = lambda: principal


def test_staff_read_every_answer_with_nevos_mark_and_the_correction(runtime):
    sitting = start(runtime)
    wrong = answer(runtime, sitting, 4)
    assert wrong.status_code == 201, wrong.text
    right = answer(runtime, sitting, 5)
    assert right.status_code == 201, right.text
    student = runtime.ids["student"]

    _as(runtime, runtime.ids["admin"], "senco_admin")
    corrected = runtime.client.post(
        f"/api/v1/students/{student}/attempts/{wrong.json()['id']}/mark",
        json={"correct": True, "reason": "Four fifths was what the picture showed"},
    )
    assert corrected.status_code == 201, corrected.text

    response = runtime.client.get(f"/api/v1/students/{student}/sessions/{sitting}/attempts")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["sessionId"] == sitting
    first, second = body["attempts"]
    assert first["answer"] == 4
    assert first["question"]["prompt"] == "How many fifths make one whole?"
    assert "answerKey" not in first["question"]
    assert first["answerKey"] == 5
    assert first["nevoCorrect"] is False
    assert first["correct"] is True
    assert first["verificationStatus"] == "server_verified"
    assert first["submittedAt"]
    override = first["latestOverride"]
    assert override["correctedTo"] is True
    assert override["previousCorrect"] is False
    assert override["correctedByName"] == "Ada Admin"
    assert override["reason"] == "Four fifths was what the picture showed"
    assert second["nevoCorrect"] is True and second["latestOverride"] is None


def test_a_child_cannot_read_it(runtime):
    sitting = start(runtime)
    response = runtime.client.get(
        f"/api/v1/students/{runtime.ids['student']}/sessions/{sitting}/attempts"
    )
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "teacher_required"


def test_an_unknown_sitting_is_not_found(runtime):
    _as(runtime, runtime.ids["admin"], "senco_admin")
    response = runtime.client.get(
        f"/api/v1/students/{runtime.ids['student']}/sessions/{uuid4()}/attempts"
    )
    assert response.status_code == 404
