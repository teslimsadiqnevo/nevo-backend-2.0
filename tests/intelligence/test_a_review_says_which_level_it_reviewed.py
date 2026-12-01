"""S49: recording a review says which level was reviewed.

A return is pitched at one level of the concept (the lowest not yet
reached). The review response named the schedule and nothing else, so the
screen could not say "you went back over Application".
"""

import pytest

from nevo.db.models.content import LessonSegment
from tests.intelligence.test_learning_runtime_endpoints import answer, run, start
from tests.intelligence.test_learning_runtime_endpoints import runtime as runtime_fixture


@pytest.fixture(name="runtime")
def review_runtime(monkeypatch):
    from nevo.api.scheduler import router as scheduler_router
    from nevo.scheduler.wiring import build_scheduler_service

    for fixture in runtime_fixture.__wrapped__(monkeypatch):
        fixture.client.app.include_router(scheduler_router)
        fixture.client.app.state.scheduler_service = build_scheduler_service(fixture.sessions)
        yield fixture


def _level(runtime, level):
    async def change():
        async with runtime.sessions.begin() as session:
            segment = await session.get(LessonSegment, runtime.ids["segment"])
            (question,) = segment.comprehension_checkpoints
            segment.comprehension_checkpoints = [{**question, "masteryLevel": level}]

    run(change())


def _review(runtime):
    sitting = start(runtime)
    assert answer(runtime, sitting, 5).status_code == 201
    done = runtime.client.put(
        f"/api/v1/lessons/{runtime.ids['lesson']}/progress",
        json={"sessionId": sitting, "status": "completed", "segmentPosition": 0},
    )
    assert done.status_code == 200, done.text
    response = runtime.client.post(
        "/api/scheduler/record-review",
        json={
            "studentId": str(runtime.ids["student"]),
            "conceptId": str(runtime.ids["concept"]),
            "sessionId": sitting,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_the_level_reviewed_is_named(runtime):
    _level(runtime, "application")
    assert _review(runtime)["level"] == "application"


def test_the_engines_own_name_never_leaves(runtime):
    _level(runtime, "knowledge")
    assert _review(runtime)["level"] == "knowing_and_understanding"


def test_no_level_recorded_says_so(runtime):
    assert _review(runtime)["level"] is None
