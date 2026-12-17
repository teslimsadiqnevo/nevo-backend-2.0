"""S38: a matched typed paper submission is the check's pass, decided here.

L94 and L103. A child who works a check on paper and types every step
correctly has passed the check. The route used to answer countsAsCheckPass:
false always, so the app had to choose whether to believe it - and the
client never decides a mark. Now the server records the pass as a marked
attempt on the check, the same record an online answer makes, so the gate,
the help ladder and mastery all see it.
"""

from uuid import uuid4

import pytest
from sqlalchemy import select

from nevo.api.paper_work import router as paper_work_router
from nevo.db.models.content import LessonSegment
from nevo.db.models.product import LessonQuestionAttempt
from tests.intelligence.test_learning_runtime_endpoints import run, start
from tests.intelligence.test_learning_runtime_endpoints import runtime as runtime_fixture


@pytest.fixture(name="runtime")
def paper_runtime(monkeypatch):
    for fixture in runtime_fixture.__wrapped__(monkeypatch):
        fixture.client.app.include_router(paper_work_router)

        async def steps(fixture=fixture):
            async with fixture.sessions.begin() as session:
                segment = await session.get(LessonSegment, fixture.ids["segment"])
                (question,) = segment.comprehension_checkpoints
                segment.comprehension_checkpoints = [
                    {
                        **question,
                        "guidedSteps": [
                            {
                                "id": "s1",
                                "prompt": "Count the parts",
                                "answerType": "numeric",
                                "answerKey": 5,
                            }
                        ],
                        "guidedStepsReviewStatus": "approved",
                    }
                ]

        run(steps())
        yield fixture


def _typed(runtime, sitting, value, submission=None):
    return runtime.client.post(
        f"/api/v1/students/me/lessons/{runtime.ids['lesson']}/paper-work/typed",
        json={
            "sessionId": sitting,
            "segmentId": str(runtime.ids["segment"]),
            "questionId": "q1",
            "clientSubmissionId": str(submission or uuid4()),
            "steps": [{"stepId": "s1", "answer": value}],
        },
    )


def _attempts(runtime):
    async def read():
        async with runtime.sessions() as session:
            return list(
                await session.scalars(
                    select(LessonQuestionAttempt).where(
                        LessonQuestionAttempt.student_id == runtime.ids["student"],
                        LessonQuestionAttempt.question_id == "q1",
                    )
                )
            )

    return run(read())


def test_a_matched_typed_submission_is_the_checks_pass(runtime):
    sitting = start(runtime)
    submission = uuid4()

    response = _typed(runtime, sitting, 5, submission)

    assert response.status_code == 201, response.text
    assert response.json()["status"] == "matched"
    assert response.json()["countsAsCheckPass"] is True
    (attempt,) = _attempts(runtime)
    assert attempt.correct is True
    assert attempt.source == "checkpoint"
    assert attempt.server_verified_at is not None

    # A replay is the same submission, not a second pass.
    again = _typed(runtime, sitting, 5, submission)
    assert again.status_code == 201, again.text
    assert again.json()["countsAsCheckPass"] is True
    assert len(_attempts(runtime)) == 1


def test_a_typed_submission_that_needs_work_is_not_a_pass(runtime):
    sitting = start(runtime)

    response = _typed(runtime, sitting, 4)

    assert response.status_code == 201, response.text
    assert response.json()["status"] == "needs_work"
    assert response.json()["countsAsCheckPass"] is False
    assert _attempts(runtime) == []


def test_each_mark_keeps_the_childs_line_and_the_expected_one(runtime):
    """S138: the teacher's read draws the step as written beside what was expected."""

    sitting = start(runtime)

    response = _typed(runtime, sitting, 4)

    (mark,) = response.json()["marks"]
    assert mark == {
        "stepId": "s1",
        "matched": False,
        "written": "4",
        "prompt": "Count the parts",
        "expected": "5",
    }
