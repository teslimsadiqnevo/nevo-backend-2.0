"""The repair worker fills in what a lesson was left without."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from nevo.content_parsing import check_help, missing_parts, practice
from nevo.content_parsing import deferred_media as media
from nevo.content_parsing.depth import DepthVariantError, DepthVariants
from nevo.db.models.content import LessonSegment
from nevo.db.models.deferred_media import DeferredLessonMedia
from nevo.db.models.lesson_repair import LessonRepair
from nevo.db.models.scheduled_job import ScheduledJobRun
from nevo.lesson_review import repositories
from tests.content_parsing.test_checkpoint_storage_runtime import URL
from tests.integration.test_lesson_repairs import run, sections

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]

BODY = (
    "The molar mass of a substance is the mass of one mole of it, measured in grams per mole. "
    "To find the moles in a sample, divide its mass by its molar mass. A sample that weighs less "
    "than the molar mass holds less than one mole, and that is a quick way to check an answer."
)
CHECK = {
    "id": "c1",
    "prompt": "What is molar mass?",
    "answerType": "single_choice",
    "options": [{"value": "a", "label": "Mass of a mole"}, {"value": "b", "label": "A colour"}],
    "answerKey": "a",
}


class Writers:
    """Stands in for the writers, which have tests of their own."""

    def __init__(self, monkeypatch, *, depth=None, hint=True, items=0, failed=0):
        self.calls, self.depth, self.hint = [], depth, hint
        self.items, self.failed = items, failed
        monkeypatch.setattr(check_help, "add_check_help", self.help)
        monkeypatch.setattr(practice, "add_practice", self.practise)
        self.parser = SimpleNamespace(
            _ai_gateway=object(), _depth_variants=SimpleNamespace(generate=self.generate)
        )

    async def generate(self, **_):
        self.calls.append("versions")
        if isinstance(self.depth, Exception):
            raise self.depth
        return self.depth or DepthVariants(simplified=None, expanded=None), "model"

    async def help(self, sessions, gateway, lesson_id, actor_id, *, new_checks):
        self.calls.append("help")
        assert new_checks is False
        if self.hint:
            async with sessions.begin() as session:
                for row in await session.scalars(
                    select(LessonSegment).where(LessonSegment.lesson_id == lesson_id)
                ):
                    row.comprehension_checkpoints = [
                        {**item, "hint": "Think of one mole.", "guidedQuestions": ["a?", "b?"]}
                        for item in row.comprehension_checkpoints or []
                    ]
        return {"helped": int(self.hint), "checks": 0}

    async def practise(self, sessions, gateway, lesson_id, actor_id):
        self.calls.append("practice")
        return {"sections": 1, "items": self.items, "failed": self.failed}


async def _bare(sessions, lesson):
    """Only the section that works, old enough, missing everything."""
    async with sessions.begin() as session:
        rows = list(
            await session.scalars(select(LessonSegment).where(LessonSegment.lesson_id == lesson.id))
        )
        held = await session.get(type(lesson), lesson.id)
        held.created_at = datetime.now(UTC) - timedelta(days=1)
        for row in rows:
            if row.segment_key == "fine":
                row.body, row.comprehension_checkpoints = BODY, [CHECK]


async def _records(sessions, lesson):
    async with sessions() as session:
        return {
            row.kind: row
            for row in await session.scalars(
                select(LessonRepair)
                .join(LessonSegment, LessonSegment.id == LessonRepair.segment_id)
                .where(LessonRepair.lesson_id == lesson.id, LessonSegment.segment_key == "fine")
            )
        }


def _versions():
    return DepthVariants(simplified="Divide mass by molar mass.", expanded=f"{BODY} {BODY}")


def test_my_own_lesson_gets_what_it_lacks_once(monkeypatch):
    writers = Writers(monkeypatch, depth=_versions())

    async def scenario(sessions, lesson, _):
        await _bare(sessions, lesson)
        result = await missing_parts.fill(sessions, writers.parser, lesson_id=lesson.id)
        fine = (await sections(sessions, lesson))[2]
        assert fine.depth_variants["simplified"]["reviewStatus"] == "approved"
        assert fine.depth_variants["expanded"]["reviewStatus"] == "approved"
        found = await _records(sessions, lesson)
        assert found["reading_versions"].status == found["check_help"].status == "repaired"
        # Practice was asked for and there was nothing worth practising.
        assert (found["practice"].status, found["practice"].note) == (
            "dismissed",
            "nothing_to_practise",
        )
        assert result.filled == 2
        calls = list(writers.calls)
        await missing_parts.fill(sessions, writers.parser, lesson_id=lesson.id)
        assert writers.calls == calls

    run(scenario)


def test_an_outage_is_tried_again_and_a_refusal_is_not(monkeypatch):
    writers = Writers(monkeypatch, depth=DepthVariantError("down"), hint=False, failed=1)

    async def scenario(sessions, lesson, _):
        await _bare(sessions, lesson)
        for expected in ("waiting", "waiting", "failed"):
            await missing_parts.fill(sessions, writers.parser, lesson_id=lesson.id)
            found = await _records(sessions, lesson)
            assert {row.status for row in found.values()} == {expected}
        calls = len(writers.calls)
        await missing_parts.fill(sessions, writers.parser, lesson_id=lesson.id)
        assert len(writers.calls) == calls

    run(scenario)

    refused = Writers(monkeypatch)

    async def once(sessions, lesson, _):
        await _bare(sessions, lesson)
        await missing_parts.fill(sessions, refused.parser, lesson_id=lesson.id)
        row = (await _records(sessions, lesson))["reading_versions"]
        assert (row.status, row.note) == ("failed", "did_not_pass_the_checks")

    run(once)


def test_a_school_version_waits_and_a_signed_lesson_is_left(monkeypatch):
    writers = Writers(monkeypatch, depth=_versions())

    async def waits(sessions, lesson, _):
        await _bare(sessions, lesson)
        await missing_parts.fill(sessions, writers.parser, lesson_id=lesson.id)
        fine = (await sections(sessions, lesson))[2]
        assert fine.depth_variants["simplified"]["reviewStatus"] == "pending"

    run(waits, own=False)
    writers.calls.clear()

    async def signed(session, lesson_id, kind, *, only_active=True):
        return object()

    monkeypatch.setattr(repositories, "latest_signoff", signed)

    async def left(sessions, lesson, _):
        await _bare(sessions, lesson)
        await missing_parts.fill(sessions, writers.parser, lesson_id=lesson.id)
        found = await _records(sessions, lesson)
        assert found["reading_versions"].note == found["check_help"].note == "teacher_signed_off"
        assert (await sections(sessions, lesson))[2].depth_variants is None
        assert writers.calls == ["practice"]

    run(left, own=False)


# --- audio and pictures --------------------------------------------------------


async def _lost(sessions, lesson, *, kind="image", codes=("generation_unavailable",) * 3):
    """One lost item a section, and a run that has just started."""
    now = datetime.now(UTC)
    async with sessions.begin() as session:
        await session.execute(delete(DeferredLessonMedia))
        await session.execute(
            delete(ScheduledJobRun).where(ScheduledJobRun.job_name == media.REFILL_JOB)
        )
        session.add(ScheduledJobRun(job_name=media.REFILL_JOB, last_started_at=now))
    for row, code in zip(await sections(sessions, lesson), codes, strict=True):
        async with sessions.begin() as session:
            session.add(
                DeferredLessonMedia(
                    id=uuid4(),
                    lesson_id=lesson.id,
                    segment_id=row.id,
                    requested_by=lesson.created_by_user_id,
                    kind=kind,
                    status="failed",
                    failure_code=code,
                    source_hash="the words before an edit",
                    payload={"body": "old", "title": "old", "audio_variant": {"script": "old"}},
                    attempts=1,
                    completed_at=now - timedelta(days=1),
                )
            )


async def _jobs(sessions, lesson):
    async with sessions() as session:
        return list(
            await session.scalars(
                select(DeferredLessonMedia)
                .join(LessonSegment, LessonSegment.id == DeferredLessonMedia.segment_id)
                .where(DeferredLessonMedia.lesson_id == lesson.id)
                .order_by(LessonSegment.sequence_order)
            )
        )


async def _end(sessions, lesson, *, failure=None):
    """Finish whatever is queued, as the provider's answer would."""
    worker = media.DeferredMediaWorker(sessions, None)
    for job in await _jobs(sessions, lesson):
        if job.status == "queued":
            token = uuid4()
            async with sessions.begin() as session:
                row = await session.get(DeferredLessonMedia, job.id)
                row.status, row.lease_token = "processing", token
            await worker._finish(job.id, token, result={}, failure=failure)


def test_one_is_tested_and_a_refusal_ends_the_run():
    async def scenario(sessions, lesson, _):
        await _lost(sessions, lesson)
        worker = media.DeferredMediaWorker(sessions, None)
        assert await worker.refill_next("image") is True
        first, *others = await _jobs(sessions, lesson)
        assert first.status == "queued" and {job.status for job in others} == {"failed"}
        # Made from the section's present words, not the ones it was lost with.
        assert first.payload["body"] == (await sections(sessions, lesson))[0].body
        await _end(sessions, lesson, failure="provider_quota")
        assert await worker.refill_next("image") is False
        # Off on purpose: the same item is never used up by being refused.
        assert [job.refills for job in await _jobs(sessions, lesson)] == [0, 0, 0]
        assert await media.DeferredMediaWorker(sessions, None).refill_next("image") is False
        # The next run, 12 hours on, tests again.
        async with sessions.begin() as session:
            run_ = await session.scalar(
                select(ScheduledJobRun).where(ScheduledJobRun.job_name == media.REFILL_JOB)
            )
            run_.last_started_at = datetime.now(UTC)
        assert await media.DeferredMediaWorker(sessions, None).refill_next("image") is True

    run(scenario)


def test_once_it_works_every_lost_one_follows_and_no_others(monkeypatch):
    async def scenario(sessions, lesson, _):
        await _lost(
            sessions,
            lesson,
            codes=("generation_unavailable", "content_safety_blocked", "provider_quota"),
        )
        worker = media.DeferredMediaWorker(sessions, None)
        made = 0
        while await worker.refill_next("image"):
            await _end(sessions, lesson)
            made += 1
        assert made == 2
        assert [job.status for job in await _jobs(sessions, lesson)] == [
            "awaiting_review",
            "failed",
            "awaiting_review",
        ]
        # A run has a most, whatever is left.
        await _lost(sessions, lesson)
        monkeypatch.setitem(media.REFILLS_PER_RUN, "image", 1)
        worker = media.DeferredMediaWorker(sessions, None)
        assert await worker.refill_next("image") is True
        await _end(sessions, lesson)
        assert await worker.refill_next("image") is False

    run(scenario)


def test_an_item_that_keeps_failing_by_itself_is_given_up():
    async def scenario(sessions, lesson, _):
        await _lost(sessions, lesson)
        async with sessions.begin() as session:
            for job in await session.scalars(
                select(DeferredLessonMedia).where(DeferredLessonMedia.lesson_id == lesson.id)
            ):
                job.refills = media.REFILL_TRIES
        assert await media.DeferredMediaWorker(sessions, None).refill_next("image") is False

    run(scenario)


def test_sections_a_repair_wrote_ask_for_their_audio():
    async def scenario(sessions, lesson, sweep):
        assert (await sweep()).repaired == 2
        jobs = await _jobs(sessions, lesson)
        assert [(job.kind, job.status) for job in jobs] == [("audio", "queued")] * 2
        written = {row.id: row.body for row in await sections(sessions, lesson)}
        assert all(job.payload["body"] == written[job.segment_id] for job in jobs)

    run(scenario)


def test_what_counts_as_being_turned_away():
    for reason in (
        "Image provider failed with status 429: You have no credits remaining.",
        "YarnGPT POST /api/v1/tts failed with status 401 (INVALID_API_KEY, trace x)",
        "YarnGPT requests paused after QUOTA_EXCEEDED; credit/account action required",
    ):
        assert media._refused([{"reason": reason}]), reason
        assert media.visual_failure(ValueError(reason))[0] == "provider_quota"
    assert not media._refused([{"reason": "Image provider failed with status 503"}])
