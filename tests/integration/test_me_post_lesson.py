"""A finished /me lesson updates the learner's profile, and raises no flag."""

import asyncio
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from nevo.db.models.account import User
from nevo.db.models.product import PostLessonProcessing
from nevo.learner_profiles.post_lesson_worker import PostLessonProcessingWorker
from tests.integration.test_me_engine_routes import _me_id
from tests.integration.test_me_identity import URL
from tests.integration.test_me_lesson_player import _signed_in

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]


def _finish_a_lesson(me, *, born):
    client, mailer, sessions = me
    email, auth = _signed_in(client, mailer)
    learner, sitting = UUID(_me_id(client, auth)), uuid4()
    profiles = SimpleNamespace(update_after_lesson=AsyncMock())
    flags = SimpleNamespace(evaluate_student=AsyncMock())
    worker = PostLessonProcessingWorker(
        sessions=sessions,
        profile_service=profiles,  # type: ignore[arg-type]
        flag_service=flags,  # type: ignore[arg-type]
    )

    async def run():
        async with sessions.begin() as session:
            user = await session.scalar(select(User).where(User.email == email))
            user.date_of_birth = born
        await worker.enqueue(session_id=sitting, student_id=learner)
        async with sessions.begin() as session:
            # First in line: other tests leave work waiting.
            job = await session.get(PostLessonProcessing, sitting)
            job.next_attempt_at = datetime.now(UTC) - timedelta(days=3650)
        assert await worker.process_next() is True
        async with sessions() as session:
            return await session.get(PostLessonProcessing, sitting)

    return asyncio.run(run()), profiles, flags


def test_an_adults_lesson_updates_the_profile_and_raises_no_flag(me):
    job, profiles, flags = _finish_a_lesson(me, born=date(2001, 5, 1))

    assert job.status == "completed" and job.profile_updated is True
    assert job.flags_evaluated is False
    profiles.update_after_lesson.assert_awaited_once()
    assert profiles.update_after_lesson.await_args.kwargs["raise_flags"] is False
    flags.evaluate_student.assert_not_awaited()


def test_a_minor_waits_for_their_guardian(me):
    job, profiles, _ = _finish_a_lesson(me, born=date(datetime.now(UTC).year - 15, 1, 1))

    assert job.status == "consent_blocked" and job.last_error == "consent_required"
    profiles.update_after_lesson.assert_not_awaited()
