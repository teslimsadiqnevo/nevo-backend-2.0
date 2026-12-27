"""Lydia, 23 Dec: the format thresholds move without a deploy, and quitting counts."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy import delete

from nevo.api.format_ops import router
from nevo.db.models.account import User
from nevo.db.models.content import LessonSegment
from nevo.db.models.engine_setting import EngineSetting
from nevo.db.models.signal_event import LessonSession, SignalEvent
from nevo.domain.signal_events.vocabulary import LessonCompletionStatus, SignalEventType
from nevo.intelligence.format_memory import DEFAULTS, current_thresholds, format_read
from nevo.ops.config import OpsSettings
from tests.intelligence.test_learning_runtime_endpoints import run
from tests.intelligence.test_learning_runtime_endpoints import runtime as runtime_fixture

URL = "/api/ops/format-thresholds"
KEY = {"X-Nevo-Ops-Key": "test-ops-key"}
MOVE = {"minAnswers": 12, "marginPoints": 10, "recentAnswers": 40, "reason": "first term data"}


@pytest.fixture(name="runtime")
def thresholds_runtime(monkeypatch):
    monkeypatch.setattr(
        "nevo.api.media_ops.OpsSettings",
        lambda: OpsSettings.model_construct(report_key=SecretStr("test-ops-key")),
    )
    for fixture in runtime_fixture.__wrapped__(monkeypatch):
        fixture.client.app.include_router(router)

        async def clear(fixture=fixture):
            async with fixture.sessions.begin() as session:
                await session.execute(delete(EngineSetting))

        run(clear())
        yield fixture
        run(clear())


def _in_force(runtime):
    async def read():
        async with runtime.sessions() as session:
            return await current_thresholds(session)

    return run(read())


def test_moving_a_number_is_in_force_at_once_and_kept_on_record(runtime):
    assert _in_force(runtime) == DEFAULTS
    assert runtime.client.get(URL, headers=KEY).json() == {
        "current": {"minAnswers": 8, "marginPoints": 15, "recentAnswers": 30},
        "changes": [],
    }
    moved = runtime.client.put(URL, json=MOVE, headers=KEY)
    assert moved.status_code == 200, moved.text
    assert _in_force(runtime).min_answers == 12
    again = runtime.client.put(URL, json={**MOVE, "minAnswers": 9}, headers=KEY).json()
    assert again["current"]["minAnswers"] == 9
    assert [change["value"]["minAnswers"] for change in again["changes"]] == [9, 12]


def test_only_the_ops_login_and_only_numbers_that_work(runtime):
    assert runtime.client.get(URL).status_code == 401
    assert runtime.client.put(URL, json=MOVE).status_code == 401
    for bad in (
        {"minAnswers": 50, "recentAnswers": 40},
        {"marginPoints": 0},
        {"minAnswers": 1},
        {"reason": ""},
    ):
        assert runtime.client.put(URL, json={**MOVE, **bad}, headers=KEY).status_code == 422
    assert _in_force(runtime) == DEFAULTS


@pytest.mark.parametrize(("recorded", "credited"), [(True, "audio"), (False, "text")])
def test_a_section_quit_on_audio_is_read_from_what_the_player_logged(runtime, recorded, credited):
    """The logged leaving of a section, through the real tables.

    S180: one with no recording opened on reading, so it counts for reading.
    """

    async def seed_and_read():
        async with runtime.sessions.begin() as session:
            segment = await session.get(LessonSegment, runtime.ids["segment"])
            if recorded:
                segment.audio_variant = {"audioUrl": "https://example.invalid/a.mp3"}
            session.add(
                LessonSegment(
                    id=uuid4(),
                    lesson_id=segment.lesson_id,
                    parse_run_id=segment.parse_run_id,
                    segment_key="after-this-one",
                    sequence_order=segment.sequence_order + 50,
                    content_type=segment.content_type,
                    title="A later section",
                    body="More text.",
                    available_modalities=["text"],
                )
            )
            when = datetime.now(UTC) - timedelta(days=3)
            sitting = LessonSession(
                id=uuid4(),
                student_id=runtime.ids["student"],
                lesson_id=segment.lesson_id,
                started_at=when,
                ended_at=when + timedelta(minutes=5),
                completion_status=LessonCompletionStatus.EXITED,
                delivery_state={"openingFormat": "audio"},
            )
            session.add(sitting)
            await session.flush()
            session.add(
                SignalEvent(
                    id=uuid4(),
                    student_id=runtime.ids["student"],
                    session_id=sitting.id,
                    event_type=SignalEventType.TIME_ON_SEGMENT,
                    event_data={"segmentId": str(segment.id), "durationMs": 60_000},
                    timestamp=when + timedelta(minutes=5),
                )
            )
        async with runtime.sessions() as session:
            return await format_read(session, await session.get(User, runtime.ids["student"]))

    assert run(seed_and_read()).rates == {credited: (0.0, 1)}
