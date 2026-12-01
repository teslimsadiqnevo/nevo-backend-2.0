"""S46, L112 f: boredom's step-up is a harder item the engine delivers and marks.

The player could record that it offered harder work (step_up_offered) but had
nothing to offer: no response carried an item. Now the engine picks one - an
approved check on the same concept at a level above the child's highest
reached - and the ordinary attempts route marks it, so a miss opens hints
exactly as it does on any other check.
"""

import pytest

from nevo.db.models.content import LessonSegment
from tests.intelligence.test_learning_runtime_endpoints import run, start
from tests.intelligence.test_learning_runtime_endpoints import runtime as runtime_fixture

HARDER = {
    "id": "q2",
    "prompt": "A cake is cut into fifths. Two friends eat two fifths each. How many are left?",
    "hint": "Take the eaten fifths away from the whole.",
    "answerType": "numeric",
    "answerKey": 1,
    "authoredBy": "person",
    "masteryLevel": "application",
}


@pytest.fixture(name="runtime")
def step_up_runtime(monkeypatch):
    yield from runtime_fixture.__wrapped__(monkeypatch)


def _add_harder(runtime):
    async def change():
        async with runtime.sessions.begin() as session:
            segment = await session.get(LessonSegment, runtime.ids["segment"])
            (question,) = segment.comprehension_checkpoints
            segment.comprehension_checkpoints = [
                {**question, "masteryLevel": "knowledge"},
                {**HARDER, "conceptId": question["conceptId"]},
            ]

    run(change())


def _step_up(runtime, sitting):
    return runtime.client.post(
        f"/api/v1/lessons/{runtime.ids['lesson']}/sessions/{sitting}/step-up",
        json={"segmentId": str(runtime.ids["segment"])},
    )


def test_the_engine_delivers_a_harder_item_and_marks_it(runtime, monkeypatch):
    _add_harder(runtime)
    sitting = start(runtime)

    response = _step_up(runtime, sitting)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["available"] is True
    assert body["level"] == "application"
    assert body["segmentId"] == str(runtime.ids["segment"])
    item = body["question"]
    assert item["id"] == "q2"
    assert item["prompt"] == HARDER["prompt"]
    # Held or shipped exactly as every other check is (STRIP_STUDENT_ANSWERS).
    from nevo.api.lesson_contracts import STRIP_STUDENT_ANSWERS

    assert ("answerKey" in item) is not STRIP_STUDENT_ANSWERS

    # Marked by the ordinary route, even with the gate's one-at-a-time rule on.
    from nevo.core.config import get_settings

    monkeypatch.setattr(get_settings(), "comprehension_gate_enabled", True)
    missed = runtime.client.post(
        f"/api/v1/lessons/{runtime.ids['lesson']}/attempts",
        json={
            "sessionId": sitting,
            "segmentId": str(runtime.ids["segment"]),
            "questionId": "q2",
            "answer": 3,
            "responseTimeMs": 4000,
        },
    )
    assert missed.status_code == 201, missed.text
    assert missed.json()["correct"] is False


def test_with_nothing_harder_it_says_so(runtime):
    sitting = start(runtime)

    response = _step_up(runtime, sitting)

    assert response.status_code == 200, response.text
    assert response.json()["available"] is False
    assert response.json().get("question") is None
