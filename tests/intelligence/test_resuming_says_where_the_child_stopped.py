"""S48: resuming a lesson says where the child stopped, and can start again.

The player resumed at a segment index and nothing else. The screen needed
the part in words, whether the child stopped at a check they had not yet
passed (so Continue reopens that check rather than skipping it), and a way
to start the lesson again from the top.
"""

from tests.intelligence.test_learning_runtime_endpoints import answer, start
from tests.intelligence.test_learning_runtime_endpoints import runtime as runtime_fixture

runtime = runtime_fixture


def _open(runtime, **params):
    response = runtime.client.post(
        f"/api/v1/lessons/{runtime.ids['lesson']}/session", params=params
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_a_child_stopped_at_a_missed_check_is_sent_back_to_it(runtime):
    sitting = start(runtime)
    assert answer(runtime, sitting, 4).status_code == 201

    body = _open(runtime)

    assert body["resumed"] is True and body["sessionId"] == sitting
    point = body["resumePoint"]
    assert point["partNumber"] == 1 and point["partCount"] == 1
    assert point["partTitle"] == "Fifths"
    assert point["label"] == "Part 1 of 1: Fifths"
    assert point["stoppedAtUnpassedCheck"] is True
    assert point["unpassedCheckQuestionId"] == "q1"


def test_a_passed_check_is_not_reopened(runtime):
    sitting = start(runtime)
    assert answer(runtime, sitting, 5).status_code == 201

    point = _open(runtime)["resumePoint"]

    assert point["stoppedAtUnpassedCheck"] is False
    assert point.get("unpassedCheckQuestionId") is None


def test_starting_again_opens_a_new_sitting_from_the_top(runtime):
    sitting = start(runtime)
    assert answer(runtime, sitting, 4).status_code == 201

    body = _open(runtime, startAgain="true")

    assert body["resumed"] is False
    assert body["sessionId"] != sitting
    assert body["segmentPosition"] == 0
    assert body.get("resumePoint") is None
