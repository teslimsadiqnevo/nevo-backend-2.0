"""/me Phase 3: a learner uploads their own material, gated once.

Done when: a learner can upload, the count goes up, the fourth upload on the
free tier is refused with its own code, and GET /me/usage shows the allowance
and the reset date.
"""

import asyncio
import re
from datetime import UTC, date, datetime
from uuid import uuid4

import pytest
from sqlalchemy import select, update

from tests.integration.test_me_identity import URL, _address, _register

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]


def _signed_in(client, mailer, *, born=date(2001, 5, 1)):
    email = _address()
    _register(client, email, born=born)
    token = client.post(
        "/api/v1/auth/verify-email", json={"email": email, "code": mailer.code_for(email)}
    ).json()["accessToken"]
    return email, {"Authorization": f"Bearer {token}"}


def _upload(client, auth, text=None):
    body = text or f"Osmosis is the movement of water across a membrane. {uuid4()}"
    return client.post(
        "/api/v1/uploads",
        headers=auth,
        files={"file": ("notes.txt", body.encode(), "text/plain")},
    )


def test_three_free_lessons_then_a_refusal_with_its_own_code(me):
    client, mailer, _ = me
    _, auth = _signed_in(client, mailer)

    assert client.get("/api/v1/me/usage", headers=auth).json()["remaining"] == 3
    for expected_used in (1, 2, 3):
        assert _upload(client, auth).status_code == 201
        assert client.get("/api/v1/me/usage", headers=auth).json()["used"] == expected_used

    refused = _upload(client, auth)

    assert refused.status_code == 403
    detail = refused.json()["detail"]
    assert detail["code"] == "upload_allowance_exhausted"
    assert detail["offer"] == "upgrade"
    assert detail["usage"]["used"] == 3
    assert detail["usage"]["allowance"] == 3


def test_usage_names_the_tier_and_the_reset(me):
    client, mailer, _ = me
    _, auth = _signed_in(client, mailer)

    body = client.get("/api/v1/me/usage", headers=auth).json()

    assert body["tier"] == "free"
    assert body["allowance"] == 3
    resets = datetime.fromisoformat(body["resetsAt"])
    # Midnight on the 1st, Lagos time (UTC+1): 23:00 UTC on the last day.
    assert (resets.hour, resets.minute) == (23, 0)


def test_the_same_file_again_is_not_a_second_lesson(me):
    client, mailer, _ = me
    _, auth = _signed_in(client, mailer)
    text = f"Diffusion moves particles from high to low concentration. {uuid4()}"

    first = _upload(client, auth, text)
    again = _upload(client, auth, text)

    assert first.status_code == 201
    assert again.json()["uploadId"] == first.json()["uploadId"]
    assert client.get("/api/v1/me/usage", headers=auth).json()["used"] == 1


def test_a_failed_preparation_is_not_charged(me):
    client, mailer, sessions = me
    _, auth = _signed_in(client, mailer)
    upload_id = _upload(client, auth).json()["uploadId"]

    from nevo.db.models.product import UploadJob

    async def fail():
        async with sessions.begin() as session:
            await session.execute(
                update(UploadJob).where(UploadJob.id == upload_id).values(status="failed")
            )

    asyncio.run(fail())
    assert client.get("/api/v1/me/usage", headers=auth).json()["used"] == 0


def test_an_under_18_is_refused_with_the_consent_code_until_consent_lands(me):
    client, mailer, _ = me
    today = datetime.now(UTC).date()
    _, auth = _signed_in(client, mailer, born=date(today.year - 16, 1, 1))

    refused = _upload(client, auth)
    assert refused.status_code == 403
    assert refused.json()["detail"]["code"] == "upload_consent_required"
    assert refused.json()["detail"]["offer"] == "guardian_consent"
    assert client.get("/api/v1/me/usage", headers=auth).json()["used"] == 0

    guardian = _address()
    client.post("/api/v1/me/guardian-invite", headers=auth, json={"contact": guardian})
    text = [item["text"] for item in mailer.sent if item["to"] == guardian][-1]
    token = re.search(r"/guardian/([\w-]+)", text).group(1)
    client.post(
        f"/api/v1/guardian/{token}/consent",
        json={
            "guardianName": "Funmi Adeyemi",
            "guardianContact": guardian,
            "dataProcessing": True,
            "crossBorderTransfer": True,
        },
    )

    assert _upload(client, auth).status_code == 201


def test_a_learner_sees_only_their_own_uploads(me):
    client, mailer, sessions = me
    email, auth = _signed_in(client, mailer)
    _, other = _signed_in(client, mailer)
    mine = _upload(client, auth).json()["uploadId"]
    theirs = _upload(client, other).json()["uploadId"]

    listed = {item["id"] for item in client.get("/api/v1/uploads", headers=auth).json()}

    assert listed == {mine}
    assert client.get(f"/api/v1/uploads/{mine}", headers=auth).status_code == 200
    assert client.get(f"/api/v1/uploads/{theirs}", headers=auth).status_code == 404
    assert client.post(f"/api/v1/uploads/{theirs}/confirm", headers=auth).status_code == 404
    # Their own reaches the handler: nothing is parsed yet, so it says so.
    assert client.post(f"/api/v1/uploads/{mine}/confirm", headers=auth).status_code == 409

    from nevo.db.models.account import User
    from nevo.db.models.product import UploadJob

    async def stored():
        async with sessions() as session:
            job = await session.get(UploadJob, mine)
            owner = await session.scalar(select(User.id).where(User.email == email))
            return job.school_id, job.requested_by_id == owner

    assert asyncio.run(stored()) == (None, True)


def test_the_month_turns_over_in_lagos_time():
    from nevo.me.usage import month_window

    start, end = month_window(datetime(2026, 12, 31, 23, 30, tzinfo=UTC))  # Jan 1, 00:30 Lagos
    assert start == datetime(2026, 12, 31, 23, 0, tzinfo=UTC)
    assert end == datetime(2027, 1, 31, 23, 0, tzinfo=UTC)

    start, end = month_window(datetime(2026, 12, 15, tzinfo=UTC))
    assert start == datetime(2026, 11, 30, 23, 0, tzinfo=UTC)
    assert end == datetime(2026, 12, 31, 23, 0, tzinfo=UTC)


def test_a_learners_upload_tells_the_parser_who_it_is_for(me):
    """Ruling A turns on this: the parser releases flagged text only when told."""

    client, mailer, sessions = me
    _, auth = _signed_in(client, mailer)
    upload_id = _upload(client, auth).json()["uploadId"]

    from nevo.db.models.product import UploadSourceBlob

    async def metadata():
        async with sessions() as session:
            return (await session.get(UploadSourceBlob, upload_id)).parse_metadata

    assert asyncio.run(metadata())["sourceMetadata"] == {"meAudience": "individual"}


def test_an_upload_says_how_long_it_will_take_while_it_is_prepared(me):
    client, mailer, sessions = me
    _, auth = _signed_in(client, mailer)
    made = _upload(client, auth).json()
    upload = made["uploadId"]

    estimate = made["timeEstimate"]
    assert estimate["secondsRemaining"] == estimate["totalSeconds"] > 0
    assert estimate["runningLong"] is False
    assert isinstance(estimate["sameKind"], bool)
    polled = client.get(f"/api/v1/uploads/{upload}", headers=auth).json()["timeEstimate"]
    assert 0 < polled["secondsRemaining"] <= estimate["secondsRemaining"]
    [listed] = client.get("/api/v1/uploads", headers=auth).json()
    assert listed["timeEstimate"]["totalSeconds"] == estimate["totalSeconds"]

    from nevo.db.models.product import UploadJob

    async def finish():
        async with sessions.begin() as session:
            job = await session.get(UploadJob, upload)
            assert set(job.stage_times) == {"started", "receiving_file", "estimatedSeconds"}
            job.status, job.completed_at = "ready", datetime.now(UTC)

    asyncio.run(finish())
    assert client.get(f"/api/v1/uploads/{upload}", headers=auth).json()["timeEstimate"] is None


def test_a_finished_run_keeps_its_timing_beside_what_it_was_told(me):
    from nevo.content_parsing.upload_worker import UploadParsingWorker
    from nevo.db.models.product import UploadJob, UploadTiming

    client, mailer, sessions = me
    _, auth = _signed_in(client, mailer)
    made = _upload(client, auth).json()
    upload = made["uploadId"]

    class BrokenParser:
        async def parse(self, *, on_stage, **_):
            from nevo.domain.intelligence.vocabulary import UploadStage

            await on_stage(UploadStage.READING_DOCUMENT)
            raise RuntimeError("the reader fell over")

    async def run_until_this_one():
        worker = UploadParsingWorker(sessions, BrokenParser())
        while True:
            async with sessions() as session:
                if (await session.get(UploadJob, upload)).status != "processing":
                    break
            assert await worker.process_next()
        async with sessions() as session:
            return list(
                await session.scalars(select(UploadTiming).where(UploadTiming.upload_id == upload))
            )

    [timing] = asyncio.run(run_until_this_one())
    assert timing.outcome == "failed" and timing.for_me and timing.kind == "text"
    assert timing.synthetic  # a test-suite address: kept, but never history
    assert timing.estimated_seconds == made["timeEstimate"]["totalSeconds"]
    assert set(timing.stage_seconds) == {"receiving_file", "reading_document"}
    assert timing.total_seconds >= sum(timing.stage_seconds.values()) - 0.01
    assert timing.source_bytes and timing.run_number == 1


def test_a_me_lesson_reads_ready_before_its_extras_are_written(me, monkeypatch):
    """16 Dec: the extras took two minutes after the lesson could be opened."""

    from types import SimpleNamespace

    from nevo.content_parsing import upload_worker
    from nevo.content_parsing.upload_worker import UploadParsingWorker
    from nevo.db.models.product import UploadJob

    client, mailer, sessions = me
    _, auth = _signed_in(client, mailer)
    upload = _upload(client, auth).json()["uploadId"]
    monkeypatch.setattr(upload_worker, "_upload_structure", lambda parsed: {})

    class Parser:
        async def parse(self, **_):
            return SimpleNamespace(lesson_id=uuid4())

    async def scenario():
        worker = UploadParsingWorker(sessions, Parser())
        release = asyncio.Event()
        seen: list[str] = []

        async def extras(parsed, actor_id):
            async with sessions() as session:
                seen.append((await session.get(UploadJob, upload)).status)
            await release.wait()

        worker._complete_lesson = extras
        while True:
            async with sessions() as session:
                if (await session.get(UploadJob, upload)).status != "processing":
                    break
            assert await worker.process_next()
        await asyncio.sleep(0)
        async with sessions() as session:
            job = await session.get(UploadJob, upload)
            ready, before = job.status, set(job.stage_times)
        assert worker.extras  # still writing, and the worker is free
        release.set()
        await worker.drain()
        async with sessions() as session:
            after = set((await session.get(UploadJob, upload)).stage_times)
        return seen, ready, before, after

    seen, ready, before, after = asyncio.run(scenario())
    assert ready == "ready" and seen == ["ready"]
    assert "extras_done" not in before and "extras_done" in after


def test_extras_a_restart_cut_short_are_written_again(me, monkeypatch):
    """A restart in the minutes after ready used to lose them for good."""

    from datetime import timedelta

    from nevo.content_parsing.upload_worker import EXTRAS_GRACE, UploadParsingWorker
    from nevo.db.models.product import UploadJob

    client, mailer, sessions = me
    _, auth = _signed_in(client, mailer)
    upload = _upload(client, auth).json()["uploadId"]
    lesson = uuid4()

    async def scenario():
        async with sessions.begin() as session:
            job = await session.get(UploadJob, upload)
            job.status, job.completed_at = "ready", datetime.now(UTC) - EXTRAS_GRACE * 2
            job.structure = {**(job.structure or {}), "lessonId": str(lesson)}
            job.stage_times = {
                **(job.stage_times or {}),
                "ready_to_assign": "2026-12-16T10:00:00+00:00",
            }
        written: list[object] = []

        async def extras(parsed, actor_id):
            written.append(parsed.lesson_id)

        worker = UploadParsingWorker(sessions, object())
        worker._complete_lesson = extras
        first = await worker.retry_lost_extras()
        await worker.drain()
        again = await worker.retry_lost_extras()  # done now: not a third time
        async with sessions() as session:
            times = (await session.get(UploadJob, upload)).stage_times
        # Too soon after ready: a run may still be going.
        async with sessions.begin() as session:
            job = await session.get(UploadJob, upload)
            job.completed_at = datetime.now(UTC) - timedelta(minutes=1)
            job.stage_times = {k: v for k, v in job.stage_times.items() if k != "extras_done"}
        soon = await worker.retry_lost_extras()
        return first, written, again, times, soon

    first, written, again, times, soon = asyncio.run(scenario())
    assert first >= 1 and lesson in written
    assert "extras_done" in times and times["extras_retries"] == 1
    assert (upload not in [str(x) for x in written[1:]] and again == 0) or lesson not in written[1:]
    assert soon == 0


def test_practice_is_written_after_ready_and_again_if_it_was_cut_short(me, monkeypatch):
    """Lydia's breakdown, 23 Dec. A failed call is tried again; a finished one is not."""

    from datetime import timedelta

    from nevo.ai_gateway.service import AiGatewayService
    from nevo.content_parsing import practice
    from nevo.content_parsing.upload_worker import EXTRAS_GRACE, UploadParsingWorker
    from nevo.db.models.product import UploadJob

    client, mailer, sessions = me
    _, auth = _signed_in(client, mailer)
    upload = _upload(client, auth).json()["uploadId"]
    lesson = uuid4()
    calls: list[object] = []

    async def add_practice(sessions, gateway, lesson_id, actor_id):
        if lesson_id == lesson:
            calls.append(lesson_id)
        return {"sections": 1, "items": 1, "failed": 1 if len(calls) == 1 else 0}

    monkeypatch.setattr(practice, "add_practice", add_practice)

    async def scenario():
        async with sessions.begin() as session:
            job = await session.get(UploadJob, upload)
            job.status, job.completed_at = "ready", datetime.now(UTC) - EXTRAS_GRACE * 2
            job.structure = {**(job.structure or {}), "lessonId": str(lesson)}
            job.stage_times = {"ready_to_assign": "2026-12-23T10:00:00+00:00"}

        class Parser:
            _ai_gateway = object.__new__(AiGatewayService)

        worker = UploadParsingWorker(sessions, Parser())
        marks = []
        for _ in range(3):
            await worker.retry_lost_practice()
            await worker.drain()
            async with sessions() as session:
                marks.append("practice_done" in (await session.get(UploadJob, upload)).stage_times)
        async with sessions.begin() as session:
            # Too soon after ready: the first run may still be going.
            job = await session.get(UploadJob, upload)
            job.completed_at = datetime.now(UTC) - timedelta(minutes=1)
            job.stage_times = {"ready_to_assign": "2026-12-23T10:00:00+00:00"}
        await worker.retry_lost_practice()
        await worker.drain()
        return marks

    assert asyncio.run(scenario()) == [False, True, True]
    assert len(calls) == 2
