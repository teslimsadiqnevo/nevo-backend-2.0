"""S180 (Yinka, 24 Dec): the first read of a lesson says which format it opens in.

The format is frozen when the lesson starts, so a read made before that had
nothing to say, and the app drew the lesson in one format and then another.
"""

from __future__ import annotations

import pytest

from nevo.db.models.account import User
from nevo.db.models.content import LessonSegment
from tests.intelligence.test_learning_runtime_endpoints import run, start
from tests.intelligence.test_learning_runtime_endpoints import runtime as runtime_fixture


@pytest.fixture(name="runtime")
def listening_runtime(monkeypatch):
    for fixture in runtime_fixture.__wrapped__(monkeypatch):

        async def recorded(fixture=fixture):
            async with fixture.sessions.begin() as session:
                segment = await session.get(LessonSegment, fixture.ids["segment"])
                segment.audio_variant = {
                    "audioUrl": "https://example.invalid/a.mp3",
                    "script": "Text",
                    "provider": "yarngpt",
                }
                segment.available_modalities = ["text", "audio"]

        run(recorded())
        yield fixture


def _learner_used_read_aloud(runtime):
    async def write():
        async with runtime.sessions.begin() as session:
            student = await session.get(User, runtime.ids["student"])
            student.baseline_profile = {
                **(student.baseline_profile or {}),
                "read_aloud": {"state": "used", "source": "onboarding_read_aloud"},
            }

    run(write())


def _reads(runtime):
    lesson = runtime.ids["lesson"]
    out = []
    for path in (f"/api/v1/lessons/{lesson}", f"/api/v1/lessons/{lesson}/offline-package.json"):
        response = runtime.client.get(path)
        assert response.status_code == 200, response.text
        out.append(response.json()["segments"][0]["primaryModality"])
    return out


def test_the_first_read_and_the_started_lesson_agree(runtime):
    _learner_used_read_aloud(runtime)
    assert _reads(runtime) == ["audio", "audio"]
    start(runtime)
    assert _reads(runtime) == ["audio", "audio"]


def test_a_learner_who_starts_on_reading_still_opens_on_reading(runtime):
    assert _reads(runtime) == ["text", "text"]
