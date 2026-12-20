"""ME-K43: an upload can be cancelled, and one that keeps stopping the worker fails."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, update

from nevo.content_parsing import upload_worker
from nevo.content_parsing.failures import GENERIC_FAILURE
from nevo.content_parsing.upload_worker import MAX_TRIES, TRIES_KEY, UploadParsingWorker
from nevo.db.models.content import ContentParseRun, Lesson
from nevo.db.models.product import UploadJob, UploadTiming
from nevo.domain.intelligence.vocabulary import ContentParseStatus, LessonSourceType
from tests.integration.test_me_identity import URL
from tests.integration.test_me_uploads import _signed_in, _upload

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]


def _set(sessions, upload, **values):
    async def write():
        async with sessions.begin() as session:
            await session.execute(
                update(UploadJob).where(UploadJob.id == UUID(upload)).values(**values)
            )

    asyncio.run(write())


def _first_in_line(sessions, upload, **values):
    """The worker takes the oldest, and other tests leave uploads waiting."""

    _set(sessions, upload, created_at=datetime(2020, 1, 1, tzinfo=UTC), **values)


async def _job(sessions, upload) -> UploadJob:
    async with sessions() as session:
        return await session.get(UploadJob, UUID(upload))


async def _save_lesson(sessions, upload) -> UUID:
    """What the parser's store step writes: the lesson, and its run under the upload's id."""

    async with sessions.begin() as session:
        job = await session.get(UploadJob, UUID(upload))
        lesson = Lesson(
            id=uuid4(),
            created_by_user_id=job.requested_by_id,
            title="Osmosis",
            source_type=LessonSourceType.TEXT,
            status=ContentParseStatus.COMPLETED,
        )
        session.add(lesson)
        await session.flush()
        session.add(
            ContentParseRun(
                id=job.id,
                lesson_id=lesson.id,
                requested_by_user_id=job.requested_by_id,
                source_type=LessonSourceType.TEXT,
                status=ContentParseStatus.COMPLETED,
            )
        )
        return lesson.id


def _cancel(client, auth, upload):
    return client.post(f"/api/v1/uploads/{upload}/cancel", headers=auth)


def test_a_waiting_upload_is_cancelled_and_not_charged(me):
    client, mailer, sessions = me
    _, auth = _signed_in(client, mailer)
    text = f"Osmosis is the movement of water across a membrane. {uuid4()}"
    upload = _upload(client, auth, text).json()["uploadId"]
    assert client.get("/api/v1/me/usage", headers=auth).json()["used"] == 1

    assert _cancel(client, auth, upload).json() == {"uploadId": upload, "status": "cancelled"}
    assert _cancel(client, auth, upload).status_code == 200  # twice is the same as once

    assert client.get("/api/v1/me/usage", headers=auth).json()["used"] == 0
    read = client.get(f"/api/v1/uploads/{upload}", headers=auth).json()
    assert read["status"] == "cancelled"
    assert read["reasonCode"] is None and read["failureReason"] is None
    assert client.get("/api/v1/uploads?unsettledOnly=true", headers=auth).json() == []
    # The same file again is a new upload, not the cancelled one handed back.
    assert _upload(client, auth, text).json()["uploadId"] != upload

    async def outcomes():
        async with sessions() as session:
            return list(
                await session.scalars(
                    select(UploadTiming.outcome).where(UploadTiming.upload_id == UUID(upload))
                )
            )

    assert asyncio.run(outcomes()) == ["cancelled"]


@pytest.mark.parametrize("status", ["ready", "confirmed", "failed"])
def test_a_finished_upload_is_not_cancelled(me, status):
    client, mailer, sessions = me
    _, auth = _signed_in(client, mailer)
    upload = _upload(client, auth).json()["uploadId"]
    _set(sessions, upload, status=status)

    refused = _cancel(client, auth, upload)

    assert refused.status_code == 409
    assert refused.json()["detail"] == {"code": "upload_not_processing", "status": status}
    assert asyncio.run(_job(sessions, upload)).status == status


def test_pages_being_read_again_are_not_cancelled(me):
    client, mailer, sessions = me
    _, auth = _signed_in(client, mailer)
    upload = _upload(client, auth).json()["uploadId"]
    _set(sessions, upload, structure={"lessonId": str(uuid4())})

    refused = _cancel(client, auth, upload)

    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "upload_already_has_lesson"


def test_nobody_cancels_another_learners_upload(me):
    client, mailer, sessions = me
    _, auth = _signed_in(client, mailer)
    _, other = _signed_in(client, mailer)
    upload = _upload(client, auth).json()["uploadId"]

    assert _cancel(client, other, upload).status_code == 404
    assert asyncio.run(_job(sessions, upload)).status == "processing"


def test_cancelling_stops_the_work_and_clears_a_lesson_just_saved(me, monkeypatch):
    client, mailer, sessions = me
    _, auth = _signed_in(client, mailer)
    upload = _upload(client, auth).json()["uploadId"]
    _first_in_line(sessions, upload)
    monkeypatch.setattr(upload_worker, "WATCH_SECONDS", 0.05)
    stopped: list[bool] = []
    saved: list[UUID] = []

    class Parser:
        async def parse(self, **_):
            saved.append(await _save_lesson(sessions, upload))
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                stopped.append(True)
                raise

    async def scenario():
        running = asyncio.create_task(UploadParsingWorker(sessions, Parser()).process_next())
        async with asyncio.timeout(10):
            while not saved:
                await asyncio.sleep(0.01)
            response = await asyncio.to_thread(_cancel, client, auth, upload)
            assert response.status_code == 200, response.text
            assert await running is True
        async with sessions() as session:
            return await session.get(Lesson, saved[0]), await session.get(UploadJob, UUID(upload))

    lesson, job = asyncio.run(scenario())
    assert stopped == [True]
    assert lesson is None
    assert job.status == "cancelled" and job.failure_reason is None


def test_a_lesson_finishing_as_it_is_cancelled_stays_cancelled(me, monkeypatch):
    client, mailer, sessions = me
    _, auth = _signed_in(client, mailer)
    upload = _upload(client, auth).json()["uploadId"]
    _first_in_line(sessions, upload)
    monkeypatch.setattr(upload_worker, "_upload_structure", lambda parsed: {})
    saved: list[UUID] = []

    class Parser:
        async def parse(self, **_):
            saved.append(await _save_lesson(sessions, upload))
            response = await asyncio.to_thread(_cancel, client, auth, upload)
            assert response.status_code == 200, response.text
            return SimpleNamespace(lesson_id=saved[0])

    async def scenario():
        worker = UploadParsingWorker(sessions, Parser())
        assert await worker.process_next() is True
        assert not worker.extras
        async with sessions() as session:
            return await session.get(Lesson, saved[0]), await session.get(UploadJob, UUID(upload))

    lesson, job = asyncio.run(scenario())
    assert lesson is None and job.status == "cancelled"


def test_an_upload_that_keeps_stopping_the_worker_fails_with_its_reason(me):
    client, mailer, sessions = me
    _, auth = _signed_in(client, mailer)
    upload = _upload(client, auth).json()["uploadId"]
    _first_in_line(sessions, upload)
    sent: list[tuple[str, list[str]]] = []

    async def alert(subject, lines):
        sent.append((subject, lines))

    async def scenario():
        worker = UploadParsingWorker(sessions, object(), alert=alert)
        for _ in range(MAX_TRIES):
            claimed = await worker._claim()
            assert str(claimed[0]) == upload
            # The worker died: nothing let go of the upload, and its lease ran out.
            async with sessions.begin() as session:
                job = await session.get(UploadJob, UUID(upload))
                job.parse_lease_until = datetime.now(UTC) - timedelta(seconds=1)
        assert await worker._claim() is None
        return await _job(sessions, upload)

    job = asyncio.run(scenario())
    assert job.status == "failed" and job.failure_reason == GENERIC_FAILURE
    assert job.incident_id and job.completed_at and job.parse_lease_token is None
    [(subject, lines)] = sent
    assert job.incident_id in subject and f"Upload: {upload}" in lines
    read = client.get(f"/api/v1/uploads/{upload}", headers=auth).json()
    assert read["status"] == "failed" and read["failureReason"]
    assert client.get("/api/v1/me/usage", headers=auth).json()["used"] == 0


def test_an_ordinary_restart_is_not_a_try(me):
    client, mailer, sessions = me
    _, auth = _signed_in(client, mailer)
    upload = _upload(client, auth).json()["uploadId"]
    _first_in_line(sessions, upload)

    async def scenario():
        worker = UploadParsingWorker(sessions, object())
        for _ in range(MAX_TRIES + 2):
            upload_id, token, *_ = await worker._claim()
            assert str(upload_id) == upload
            await worker._release(upload_id, token)
        return await _job(sessions, upload)

    job = asyncio.run(scenario())
    assert job.status == "processing" and job.stage_times[TRIES_KEY] == 0
    _set(sessions, upload, status="failed")


def test_a_busy_database_does_not_lose_the_upload(monkeypatch):
    """One failed check used to end the renewals, and a second run began beside the first."""

    monkeypatch.setattr(upload_worker, "WATCH_SECONDS", 0.001)
    token, asked = uuid4(), []

    class Session:
        async def get(self, *_):
            asked.append(1)
            if len(asked) == 1:
                raise TimeoutError("QueuePool limit of size 10 overflow 1 reached")
            return SimpleNamespace(parse_lease_token=token if len(asked) < 4 else None)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

    worker = UploadParsingWorker(SimpleNamespace(begin=Session), object())
    asyncio.run(asyncio.wait_for(worker._renew(uuid4(), token), 5))
    assert len(asked) == 4
