"""After a wrong answer the section is offered in another format, with nothing held."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest

from nevo.db.models.account import User
from nevo.db.models.content import LessonSegment
from nevo.db.models.signal_event import LessonSession, SignalEvent
from nevo.intelligence.format_memory import format_read
from tests.intelligence.test_learning_runtime_endpoints import adapt, answer, run, start
from tests.intelligence.test_learning_runtime_endpoints import runtime as runtime_fixture


@pytest.fixture(name="runtime")
def recorded_runtime(monkeypatch):
    for fixture in runtime_fixture.__wrapped__(monkeypatch):

        async def recorded(fixture=fixture):
            async with fixture.sessions.begin() as session:
                segment = await session.get(LessonSegment, fixture.ids["segment"])
                segment.audio_variant = {
                    "audioUrl": "https://example.invalid/a.mp3",
                    "script": "Text",
                    "provider": "yarngpt",
                }
                segment.calculation_variant = None
                segment.available_modalities = ["text", "audio"]

        run(recorded())
        yield fixture


def _adapted(runtime, sitting):
    response = adapt(runtime, sitting)
    assert response.status_code == 200, response.text
    return response.json()


def _pick(runtime, sitting, modality):
    ids = runtime.ids
    response = runtime.client.put(
        f"/api/v1/lessons/{ids['lesson']}/sessions/{sitting}/segments/{ids['segment']}/preferences",
        json={"modality": modality},
    )
    assert response.status_code == 200, response.text


def _marked(runtime, body):
    here = {str(runtime.ids["segment"])}
    return next(i["recommendedFormat"] for i in body["segments"] if i["segmentId"] in here)


def _read(runtime):
    async def read():
        async with runtime.sessions() as session:
            return await format_read(session, await session.get(User, runtime.ids["student"]))

    return run(read())


def test_the_first_miss_offers_listening_and_holds_nothing(runtime):
    sitting = start(runtime)
    assert answer(runtime, sitting, 0).status_code == 201
    body = _adapted(runtime, sitting)
    offer = body["proactiveAdjustment"]
    assert (offer["action"], offer["suggestedModality"]) == ("offer_modality_shift", "audio")
    assert offer["requiresChoice"] is True and offer["reason"] == "Try it as audio"
    assert body["adjustmentDisposition"] == "apply" and body["decisionId"]
    assert body["comprehensionGate"]["required"] is False
    assert body["comprehensionGate"]["canAdvance"] is True
    # Polling again keeps the one offer.
    again = _adapted(runtime, sitting)
    assert again["adjustmentDisposition"] == "retain"
    assert again["decisionId"] == body["decisionId"]
    # The mark on the format's button stays while the offer does (S222).
    for answered in (body, again, _adapted(runtime, sitting)):
        assert _marked(runtime, answered) == "audio"


def test_the_mark_goes_when_the_offer_is_taken(runtime):
    sitting = start(runtime)
    answer(runtime, sitting, 0)
    assert _marked(runtime, _adapted(runtime, sitting)) == "audio"
    _pick(runtime, sitting, "audio")
    assert _marked(runtime, _adapted(runtime, sitting)) is None


def test_taking_it_ends_the_offer_and_the_miss_stays_with_reading(runtime):
    sitting = start(runtime)
    answer(runtime, sitting, 0)
    _adapted(runtime, sitting)
    _pick(runtime, sitting, "audio")
    assert _adapted(runtime, sitting)["proactiveAdjustment"] is None
    assert _adapted(runtime, sitting)["proactiveAdjustment"] is None
    assert _read(runtime).rates == {"text": (0.0, 1)}
    # The second wrong answer still brings the hint.
    answer(runtime, sitting, 0)
    assert _adapted(runtime, sitting)["proactiveAdjustment"]["action"] == "offer_hint"


def test_turning_it_down_ends_it(runtime):
    sitting = start(runtime)
    answer(runtime, sitting, 0)
    _adapted(runtime, sitting)

    async def decline():
        async with runtime.sessions.begin() as session:
            session.add(
                SignalEvent(
                    id=uuid4(),
                    student_id=runtime.ids["student"],
                    session_id=UUID(sitting),
                    event_type="modality_suggestion_declined",
                    timestamp=datetime.now(UTC),
                    event_data={"segmentId": str(runtime.ids["segment"]), "suggested": "audio"},
                )
            )

    run(decline())
    assert _adapted(runtime, sitting)["proactiveAdjustment"] is None


def test_a_right_answer_offers_nothing(runtime):
    sitting = start(runtime)
    answer(runtime, sitting, 5)
    assert _adapted(runtime, sitting)["proactiveAdjustment"] is None


def test_a_section_in_one_format_only_offers_nothing(runtime):
    async def silent():
        async with runtime.sessions.begin() as session:
            segment = await session.get(LessonSegment, runtime.ids["segment"])
            segment.audio_variant = None

    run(silent())
    sitting = start(runtime)
    answer(runtime, sitting, 0)
    assert _adapted(runtime, sitting)["proactiveAdjustment"] is None


def test_one_listening_is_offered_reading(runtime):
    async def listens():
        async with runtime.sessions.begin() as session:
            student = await session.get(User, runtime.ids["student"])
            student.baseline_profile = {
                **student.baseline_profile,
                "read_aloud": {"state": "used", "source": "onboarding_read_aloud"},
            }

    run(listens())
    sitting = start(runtime)
    answer(runtime, sitting, 0)
    assert _adapted(runtime, sitting)["proactiveAdjustment"]["suggestedModality"] == "text"


def test_three_a_sitting_is_the_most(runtime):
    sitting = start(runtime)

    async def already():
        async with runtime.sessions.begin() as session:
            row = await session.get(LessonSession, UUID(sitting))
            row.delivery_state = {
                **row.delivery_state,
                "formatOffers": {str(uuid4()): "audio" for _ in range(3)},
            }

    run(already())
    answer(runtime, sitting, 0)
    assert _adapted(runtime, sitting)["proactiveAdjustment"] is None
