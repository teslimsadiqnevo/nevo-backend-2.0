"""A chosen depth, Slower or More support holds for the whole lesson (Lydia's checklist, 16).

Same-day resumes always kept it; a resume on a later day opens a new sitting,
which used to start with no choices although the lesson was unfinished.
"""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from tests.integration.test_me_identity import URL, me  # noqa: F401
from tests.integration.test_me_lesson_player import _seed_lesson, _signed_in

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]


def _age(sessions, session_id):
    from nevo.db.models.signal_event import LessonSession

    async def go():
        async with sessions.begin() as session:
            sitting = await session.get(LessonSession, session_id)
            sitting.started_at = datetime.now(UTC) - timedelta(days=1)

    asyncio.run(go())


def _choose_slower(client, auth, lesson_id, segment_id):
    started = client.post(f"/api/v1/lessons/{lesson_id}/session", headers=auth, json={}).json()
    chosen = client.put(
        f"/api/v1/lessons/{lesson_id}/sessions/{started['sessionId']}"
        f"/segments/{segment_id}/preferences",
        headers=auth,
        json={"slower": True},
    )
    assert chosen.status_code == 200, chosen.json()
    return started["sessionId"]


def test_a_choice_survives_a_resume_on_a_later_day(me):  # noqa: F811
    client, mailer, sessions = me
    email, auth = _signed_in(client, mailer)
    lesson_id, segment_id, _ = _seed_lesson(sessions, email)
    first = _choose_slower(client, auth, lesson_id, segment_id)
    _age(sessions, first)

    resumed = client.post(f"/api/v1/lessons/{lesson_id}/session", headers=auth, json={}).json()

    assert resumed["sessionId"] != first, "a later day opens a new sitting"
    assert resumed["deliveryState"]["lessonPreferences"].get("slower") is True


def test_starting_again_clears_the_choice(me):  # noqa: F811
    client, mailer, sessions = me
    email, auth = _signed_in(client, mailer)
    lesson_id, segment_id, _ = _seed_lesson(sessions, email)
    first = _choose_slower(client, auth, lesson_id, segment_id)
    _age(sessions, first)

    again = client.post(
        f"/api/v1/lessons/{lesson_id}/session?startAgain=true", headers=auth, json={}
    ).json()

    assert not again["deliveryState"]["lessonPreferences"].get("slower")
