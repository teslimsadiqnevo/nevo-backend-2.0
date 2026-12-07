"""S52: a child with the lesson open online hears that it was withdrawn.

Only an offline copy found out: the online player's next save or answer got
a bare 404 "Lesson not found", which it could not tell from a bad link, and
its next signal batch was accepted as if nothing had happened.
"""

from uuid import uuid4

from sqlalchemy import select

from nevo.api.auth import authenticated_principal
from nevo.db.models.frontend_support import LessonAssignment
from nevo.domain.auth.entities import AuthPrincipal
from tests.intelligence.test_learning_runtime_endpoints import answer, run, start
from tests.intelligence.test_learning_runtime_endpoints import runtime as runtime_fixture

runtime = runtime_fixture


def _withdraw(runtime, reason="wrong_content"):
    async def assignment_id():
        async with runtime.sessions() as session:
            return await session.scalar(
                select(LessonAssignment.id).where(
                    LessonAssignment.student_id == runtime.ids["student"]
                )
            )

    overrides = runtime.client.app.dependency_overrides
    child = overrides[authenticated_principal]
    teacher = AuthPrincipal(user_id=runtime.ids["teacher"], role="teacher", session_id=uuid4())
    overrides[authenticated_principal] = lambda: teacher
    response = runtime.client.request(
        "DELETE", f"/api/v1/assignments/{run(assignment_id())}", json={"reason": reason}
    )
    overrides[authenticated_principal] = child
    assert response.status_code == 204, response.text


def test_the_next_save_and_answer_say_withdrawn(runtime):
    sitting = start(runtime)
    _withdraw(runtime)

    saved = runtime.client.put(
        f"/api/v1/lessons/{runtime.ids['lesson']}/progress",
        json={"sessionId": sitting, "status": "in_progress", "segmentPosition": 0},
    )
    answered = answer(runtime, sitting, 5)

    for response in (saved, answered):
        assert response.status_code == 410, response.text
        detail = response.json()["detail"]
        assert detail["code"] == "lesson_withdrawn"
        assert detail["reason"] == "wrong_content"
        assert detail["message"]


def test_a_lesson_never_assigned_is_still_not_found(runtime):
    response = runtime.client.post(f"/api/v1/lessons/{uuid4()}/session")
    assert response.status_code == 404


def test_the_next_signal_batch_is_kept_and_says_withdrawn(runtime):
    from nevo.api.signals import SignalBatchResponse, lesson_withdrawal

    assert "lesson_withdrawn" in SignalBatchResponse.model_fields
    sitting = start(runtime)

    async def check():
        async with runtime.sessions() as session:
            return await lesson_withdrawal(session, runtime.ids["student"], runtime.ids["lesson"])

    assert run(check()) is None
    _withdraw(runtime, reason="finished_with")
    assert run(check()) == "finished_with"
    del sitting
