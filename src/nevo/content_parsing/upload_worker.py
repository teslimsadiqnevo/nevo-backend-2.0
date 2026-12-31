"""Database-backed upload parsing worker; jobs survive web-process restarts."""

import asyncio
import logging
import time
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.content_parsing import upload_eta
from nevo.content_parsing.failures import GENERIC_FAILURE, failure_reason, new_incident
from nevo.content_parsing.upload_cancel import discard_cancelled_lesson
from nevo.db.models.account import School
from nevo.db.models.product import UploadJob, UploadSourceBlob
from nevo.domain.content_parsing.entities import ContentParseRequest
from nevo.domain.intelligence.vocabulary import LessonSourceType, UploadStage
from nevo.ops.support_alerts import Alert

logger = logging.getLogger(__name__)
LEASE = timedelta(minutes=2)
RENEW_SECONDS = 30
#: How often a run checks it still holds its upload: a cancel stops it this fast.
WATCH_SECONDS = 3

#: A run that stops the worker is picked up again, this many runs in all; then
#: the upload fails with its reason. A run that only hangs fails at its own
#: time limit. Counted per run of the upload in stage_times, which a page
#: re-read starts afresh, and a run an ordinary restart cut short is given back.
MAX_TRIES = 3
TRIES_KEY = "tries"

#: Extras lost to a restart are written again once the lesson has been ready
#: this long - past the worst case of every extra's own timeout (17 min), so a
#: run still going is never doubled - and for up to a day, twice at most.
EXTRAS_GRACE = timedelta(minutes=20)
EXTRAS_WINDOW = timedelta(hours=24)
EXTRAS_RETRIES = 2
EXTRAS_SWEEP_SECONDS = 60


class UploadParsingWorker:
    def __init__(self, sessions, parser, alert: Alert | None = None):
        self.sessions, self.parser = sessions, parser
        #: Tells support a lesson failed to process (S124). None sends nothing.
        self.alert = alert
        self.tasks: list[asyncio.Task] = []
        #: A /me lesson's extras, still being written after it reads ready.
        self.extras: set[asyncio.Task[None]] = set()

    def start(self):
        if not self.tasks:
            self.tasks = [
                asyncio.create_task(self._run(), name=f"upload-parser-{index}")
                for index in range(2)
            ]

    async def stop(self):
        for task in [*self.tasks, *self.extras]:
            task.cancel()
        await asyncio.gather(*self.tasks, *self.extras, return_exceptions=True)
        self.tasks.clear()
        self.extras.clear()

    async def drain(self) -> None:
        """Wait for every lesson's extras still being written."""

        while self.extras:
            await asyncio.gather(*list(self.extras), return_exceptions=True)

    async def _run(self):
        next_sweep = 0.0
        while True:
            try:
                if not await self.process_next():
                    if time.monotonic() >= next_sweep:
                        next_sweep = time.monotonic() + EXTRAS_SWEEP_SECONDS
                        await self.retry_lost_extras()
                        await self.retry_lost_practice()
                    await asyncio.sleep(1)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Upload parsing worker loop failed")
                await asyncio.sleep(2)

    async def _claim(self):
        gave_up: tuple[str, list[str]] | None = None
        now = datetime.now(UTC)
        async with self.sessions.begin() as session:
            job = await session.scalar(
                select(UploadJob)
                .where(
                    UploadJob.status == "processing",
                    or_(UploadJob.parse_lease_until.is_(None), UploadJob.parse_lease_until <= now),
                )
                .order_by(UploadJob.created_at)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if job is None:
                return None
            blob = await session.get(UploadSourceBlob, job.id)
            if blob is None:
                # Old interrupted text uploads did not retain a recoverable source.
                logger.error(
                    "Upload parse cannot resume upload=%s: retained source missing", job.id
                )
                job.status = "failed"
                job.failure_reason = "Preparation was interrupted. Please upload the file again."
                job.error_message = "Upload source was not retained for recovery."
                job.incident_id = new_incident()
                job.completed_at = now
                return None
            tries = _tries(job)
            if tries >= MAX_TRIES:
                logger.error("Upload parse gave up upload=%s runs=%s", job.id, tries)
                gave_up = await self._give_up(session, job, tries, len(blob.content), now)
            else:
                token = uuid4()
                job.parse_lease_token = token
                job.parse_lease_until = now + LEASE
                job.parse_attempts += 1
                job.stage_times = {**(job.stage_times or {}), TRIES_KEY: tries + 1}
                logger.info(
                    "Upload parse claimed upload=%s attempt=%s",
                    job.id,
                    job.parse_attempts,
                )
                return (
                    job.id,
                    token,
                    blob.filename,
                    blob.content,
                    dict(blob.parse_metadata or {}),
                    job.requested_by_id,
                )
        if gave_up is not None:
            await self._tell_support(*gave_up)
        return None

    async def _give_up(
        self, session: AsyncSession, job: UploadJob, tries: int, source_bytes: int, now: datetime
    ) -> tuple[str, list[str]]:
        """Fail an upload whose every run stopped the worker; what support is told."""

        job.status = "failed"
        job.failure_reason = GENERIC_FAILURE
        job.error_message = f"GaveUp: {tries} runs stopped without finishing or failing"
        job.incident_id = new_incident()
        job.parse_lease_token = None
        job.parse_lease_until = None
        job.completed_at = now
        await self._keep_timing(session, job, "failed", source_bytes)
        return job.incident_id, await self._alert_lines(session, job, "GaveUp")

    async def _renew(self, upload_id: UUID, token: UUID):
        """Keep the lease while this run holds the upload; return once it does not."""

        renewed = time.monotonic()
        while True:
            await asyncio.sleep(WATCH_SECONDS)
            try:
                async with self.sessions.begin() as session:
                    job = await session.get(UploadJob, upload_id)
                    if job is None or job.parse_lease_token != token:
                        return
                    if time.monotonic() - renewed >= RENEW_SECONDS:
                        job.parse_lease_until = datetime.now(UTC) + LEASE
                        renewed = time.monotonic()
            except Exception:
                # A busy database is not a lost lease: ask again.
                logger.warning("Upload lease not checked upload=%s", upload_id, exc_info=True)

    async def process_next(self):
        claimed = await self._claim()
        if claimed is None:
            return False
        upload_id, token, filename, content, metadata, actor_id = claimed
        work = asyncio.create_task(
            self._prepare(upload_id, token, filename, content, metadata, actor_id)
        )
        heartbeat = asyncio.create_task(self._renew(upload_id, token))
        try:
            await asyncio.wait({work, heartbeat}, return_when=asyncio.FIRST_COMPLETED)
            if not work.done():
                logger.info("Upload parse stopped, no longer held upload=%s", upload_id)
                await _stop(work)
                await self._clear_if_cancelled(upload_id)
                return True
            if work.cancelled():
                raise RuntimeError("the preparation was cancelled from inside")
            parsed, extras_first = work.result()
            async with self.sessions.begin() as session:
                # Locked, so a cancel lands wholly before this or after it.
                job = await session.get(UploadJob, upload_id, with_for_update=True)
                held = job is not None and job.parse_lease_token == token
                if held:
                    self._mark_ready(job, parsed)
                    await self._keep_timing(session, job, "ready", len(content))
                    logger.info("Upload parse completed upload=%s", upload_id)
            if not held:
                await self._clear_if_cancelled(upload_id)
                return True
            if not extras_first:
                self._extras_after_ready(upload_id, parsed, actor_id)
            self._practice_after_ready(upload_id, parsed, actor_id)
        except asyncio.CancelledError:
            await _stop(work)
            await self._release(upload_id, token)
            raise
        except Exception as error:
            if isinstance(error, TimeoutError):
                error = TimeoutError("Upload preparation timed out after 20 minutes")
            incident = new_incident()
            logger.exception("Upload parse %s failed, incident %s", upload_id, incident)
            alert_lines: list[str] | None = None
            async with self.sessions.begin() as session:
                job = await session.get(UploadJob, upload_id, with_for_update=True)
                if job is not None and job.parse_lease_token == token:
                    job.status = "failed"
                    # The class name as well as the message. An exception
                    # raised without arguments has an empty str(), so this
                    # stored nothing at all and failure_reason - which does
                    # compose both - fell through to the generic sentence.
                    # Food Chains.pdf failed four times on 8 November and
                    # left an incident reference with no information behind
                    # it, which is a failure nobody can act on.
                    job.error_message = f"{type(error).__name__}: {error}".strip()[:1000]
                    job.incident_id = incident
                    job.failure_reason = failure_reason(error)
                    job.parse_lease_token = None
                    job.parse_lease_until = None
                    job.completed_at = datetime.now(UTC)
                    await self._keep_timing(session, job, "failed", len(content))
                    alert_lines = await self._alert_lines(session, job, type(error).__name__)
            if alert_lines is not None:
                await self._tell_support(incident, alert_lines)
            else:
                await self._clear_if_cancelled(upload_id)
        finally:
            heartbeat.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await heartbeat
        return True

    async def _prepare(
        self,
        upload_id: UUID,
        token: UUID,
        filename: str,
        content: bytes,
        metadata: dict[str, Any],
        actor_id: UUID,
    ) -> tuple[Any, bool]:
        """Read the file and write its lesson; also whether its extras came first."""

        from nevo.api.frontend_unblockers import (
            _extract_text,
            _source_type,
            _title_from_filename,
        )

        # Which reader produced the text. The console posts extracted text
        # for a .txt upload; everything else arrives as a file and is read
        # here with pypdf - no layout, no scanned pages, tables and
        # columns coming through jumbled or not at all.
        #
        # The comment that was here said the console reads files itself
        # and only falls back to this. It has not done that since 31
        # August (Yinka, 10 November), and every PDF since 23 October was
        # read here. That mattered: a note on "the backup reader was
        # used" would have fired on every PDF lesson, so it fires only
        # when this reader visibly struggled - see the note in service.py.
        read_by_backup = not metadata.get("contentIsExtractedText")
        # In a thread and under the time limit: a file that stalls the reader
        # would otherwise hold up the whole process, and for good.
        if read_by_backup:
            async with asyncio.timeout(20 * 60):
                source_text = await asyncio.to_thread(_extract_text, filename, content)
        else:
            source_text = content.decode("utf-8", errors="replace")
        source_type = LessonSourceType(metadata.get("sourceType") or _source_type(filename))
        request = ContentParseRequest(
            title=str(metadata.get("title") or _title_from_filename(filename)),
            source_type=source_type,
            source_text=source_text,
            source_metadata={
                **({"subject": metadata["subject"]} if metadata.get("subject") else {}),
                **(metadata.get("sourceMetadata") or {}),
                **({"readByBackupReader": True} if read_by_backup else {}),
            },
        )

        async def note_stage(stage):
            async with self.sessions.begin() as session:
                job = await session.get(UploadJob, upload_id)
                if job is not None and job.parse_lease_token == token:
                    job.stage = stage.value
                    upload_eta.note_stage(job, stage.value)
                    logger.info("Upload parse stage upload=%s stage=%s", upload_id, stage.value)

        async def note_structure(segments: list[Any], modules: list[Any]) -> None:
            # S114: the sections and modules found, written before the
            # long media stage so the status read can show them now.
            async with self.sessions.begin() as session:
                job = await session.get(UploadJob, upload_id)
                if job is not None and job.parse_lease_token == token:
                    job.structure = {
                        **(job.structure or {}),
                        "foundSoFar": structure_so_far(segments, modules),
                    }

        async with asyncio.timeout(20 * 60):
            parsed = await self.parser.parse(
                request=request,
                requested_by_user_id=actor_id,
                parse_run_id=upload_id,
                on_stage=note_stage,
                on_structure=note_structure,
            )
        # A /me lesson reads ready as soon as it can be opened: the extras
        # (check help, real-world questions, calculation help, earlier
        # ideas) took about two minutes more on 16 Dec, and a learner
        # does not reach any of them in the first minutes. Each already
        # adds to a finished lesson. A school upload keeps them first:
        # the teacher's confirm can split the lesson into several, and
        # a sign-off of its checks must see them.
        async with self.sessions.begin() as session:
            job = await session.get(UploadJob, upload_id)
            extras_first = job is None or job.school_id is not None
        if extras_first:
            await self._complete_lesson(parsed, actor_id)
        return parsed, extras_first

    @staticmethod
    def _mark_ready(job: UploadJob, parsed: object) -> None:
        fingerprint = job.structure.get("sourceCacheKey")
        job.status = "ready"
        job.stage = UploadStage.READY_TO_ASSIGN.value
        upload_eta.note_stage(job, job.stage)
        job.structure = {
            **_upload_structure(parsed),
            **({"sourceCacheKey": fingerprint} if fingerprint else {}),
        }
        job.parse_lease_token = None
        job.parse_lease_until = None
        job.completed_at = datetime.now(UTC)

    async def _clear_if_cancelled(self, upload_id: UUID) -> None:
        """A cancelled upload leaves no lesson, even one saved as it was cancelled."""

        async with self.sessions.begin() as session:
            job = await session.get(UploadJob, upload_id)
            if job is not None and job.status == "cancelled":
                await discard_cancelled_lesson(session, upload_id)

    @staticmethod
    async def _alert_lines(session: AsyncSession, job: UploadJob, failure: str) -> list[str]:
        school = await session.get(School, job.school_id) if job.school_id else None
        return [
            "A lesson upload failed to process.",
            f"Reference: {job.incident_id}",
            f"Upload: {job.id}",
            f"School: {school.name if school else 'none (a /me learner)'}",
            f"Stage reached: {job.stage or '-'}",
            f"Failure: {failure}",
            f"What the uploader was told: {job.failure_reason}",
        ]

    async def _tell_support(self, incident: str, lines: list[str]) -> None:
        if self.alert is None:
            return
        try:
            await self.alert(f"Lesson upload failed, reference {incident}", lines)
        except Exception:
            logger.warning("Upload failure alert not sent", exc_info=True)

    @staticmethod
    async def _keep_timing(
        session: AsyncSession, job: UploadJob, outcome: str, source_bytes: int
    ) -> None:
        """The run's timing, kept apart from the upload. Never the upload's failure."""

        try:
            async with session.begin_nested():
                await upload_eta.record_timing(
                    session, job, outcome=outcome, source_bytes=source_bytes, now=job.completed_at
                )
        except Exception:
            logger.warning(
                "Upload timing not kept upload=%s", getattr(job, "id", None), exc_info=True
            )

    async def retry_lost_extras(self, *, now: datetime | None = None) -> int:
        """Write again the extras a restart cut short; how many were started.

        A /me lesson reads ready before its extras are written, so a restart
        in those minutes left it without them for good. Each extra adds only
        what is missing, so a second run never doubles one.
        """

        now = now or datetime.now(UTC)
        running = {task.get_name() for task in self.extras}
        picked: list[tuple[UUID, UUID, UUID]] = []
        async with self.sessions.begin() as session:
            jobs = await session.scalars(
                select(UploadJob)
                .where(
                    UploadJob.school_id.is_(None),
                    UploadJob.status.in_(("ready", "confirmed")),
                    UploadJob.completed_at >= now - EXTRAS_WINDOW,
                    UploadJob.completed_at <= now - EXTRAS_GRACE,
                )
                .with_for_update(skip_locked=True)
            )
            for job in jobs:
                times = dict(job.stage_times or {})
                tries = times.get("extras_retries")
                tries = tries if isinstance(tries, int) else 0
                lesson_id = (job.structure or {}).get("lessonId")
                if (
                    "extras_done" in times
                    or "ready_to_assign" not in times
                    or tries >= EXTRAS_RETRIES
                    or not lesson_id
                    or job.requested_by_id is None
                    or f"lesson-extras-{job.id}" in running
                ):
                    continue
                job.stage_times = {**times, "extras_retries": tries + 1}
                picked.append((job.id, UUID(str(lesson_id)), job.requested_by_id))
        for upload_id, lesson_id, actor_id in picked:
            logger.info("Lesson extras written again upload=%s", upload_id)
            self._extras_after_ready(upload_id, SimpleNamespace(lesson_id=lesson_id), actor_id)
        return len(picked)

    def _extras_after_ready(self, upload_id: UUID, parsed: object, actor_id: UUID) -> None:
        """Write the extras without holding the worker, so the next upload starts.

        A restart in the two minutes they take loses them for that lesson;
        stage_times.extras_done says which lessons have them.
        """

        async def write() -> None:
            try:
                await self._repaired(parsed)
                await self._complete_lesson(parsed, actor_id)
                async with self.sessions.begin() as session:
                    job = await session.get(UploadJob, upload_id)
                    if job is not None:
                        upload_eta.note_stage(job, "extras_done")
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("Lesson extras not finished upload=%s", upload_id, exc_info=True)

        task = asyncio.create_task(write(), name=f"lesson-extras-{upload_id}")
        self.extras.add(task)
        task.add_done_callback(self.extras.discard)

    def _practice_after_ready(self, upload_id: UUID, parsed: object, actor_id: UUID) -> None:
        """Practice for every section, once the lesson reads ready.

        After ready in a school too: its items carry their own approval, so
        they cannot lapse a sign-off the way a new check would.
        """

        async def write() -> None:
            from nevo.ai_gateway.service import AiGatewayService
            from nevo.content_parsing.practice import add_practice

            gateway = getattr(self.parser, "_ai_gateway", None)
            lesson_id = getattr(parsed, "lesson_id", None)
            if not isinstance(gateway, AiGatewayService) or lesson_id is None:
                return
            await self._repaired(parsed)
            try:
                async with asyncio.timeout(10 * 60):
                    written = await add_practice(self.sessions, gateway, lesson_id, actor_id)
                logger.info("Practice lesson=%s %s", lesson_id, written)
                async with self.sessions.begin() as session:
                    job = await session.get(UploadJob, upload_id, with_for_update=True)
                    if job is not None and not written["failed"]:
                        upload_eta.note_stage(job, "practice_done")
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("Practice not added lesson=%s", lesson_id, exc_info=True)

        task = asyncio.create_task(write(), name=f"lesson-practice-{upload_id}")
        self.extras.add(task)
        task.add_done_callback(self.extras.discard)

    async def retry_lost_practice(self, *, now: datetime | None = None) -> int:
        """Practice a restart or a failed call cut short, for either kind of lesson."""

        now = now or datetime.now(UTC)
        running = {task.get_name() for task in self.extras}
        picked: list[tuple[UUID, UUID, UUID]] = []
        async with self.sessions.begin() as session:
            jobs = await session.scalars(
                select(UploadJob)
                .where(
                    UploadJob.status.in_(("ready", "confirmed")),
                    UploadJob.completed_at >= now - EXTRAS_WINDOW,
                    UploadJob.completed_at <= now - EXTRAS_GRACE,
                )
                .with_for_update(skip_locked=True)
            )
            for job in jobs:
                times = dict(job.stage_times or {})
                tries = times.get("practice_retries")
                tries = tries if isinstance(tries, int) else 0
                lesson_id = (job.structure or {}).get("lessonId")
                if (
                    "practice_done" in times
                    or "ready_to_assign" not in times
                    or tries >= EXTRAS_RETRIES
                    or not lesson_id
                    or job.requested_by_id is None
                    or f"lesson-practice-{job.id}" in running
                ):
                    continue
                job.stage_times = {**times, "practice_retries": tries + 1}
                picked.append((job.id, UUID(str(lesson_id)), job.requested_by_id))
        for upload_id, lesson_id, actor_id in picked:
            self._practice_after_ready(upload_id, SimpleNamespace(lesson_id=lesson_id), actor_id)
        return len(picked)

    async def _complete_lesson(self, parsed: object, actor_id: UUID) -> None:
        """What the lesson carries for the engine, before it reads ready. Never its failure.

        Hints, guiding questions and missing checks (check_help), then the
        real-world application sets (transfer_sets), each behind its switch.
        """

        from nevo.ai_gateway.service import AiGatewayService
        from nevo.core.config import get_settings

        gateway = getattr(self.parser, "_ai_gateway", None)
        lesson_id = getattr(parsed, "lesson_id", None)
        if not isinstance(gateway, AiGatewayService) or lesson_id is None:
            return
        settings = get_settings()
        if settings.auto_check_help_enabled:
            from nevo.content_parsing.check_help import add_check_help

            try:
                async with asyncio.timeout(5 * 60):
                    written = await add_check_help(self.sessions, gateway, lesson_id, actor_id)
                logger.info("Check help lesson=%s %s", lesson_id, written)
            except Exception:
                logger.warning("Check help not added lesson=%s", lesson_id, exc_info=True)
        if settings.auto_transfer_sets_enabled:
            from nevo.content_parsing.transfer_sets import add_transfer_sets

            try:
                async with asyncio.timeout(5 * 60):
                    added = await add_transfer_sets(self.sessions, gateway, lesson_id, actor_id)
                logger.info("Transfer sets added lesson=%s sets=%s", lesson_id, added)
            except Exception:
                logger.warning("Transfer sets not added lesson=%s", lesson_id, exc_info=True)

        if settings.me_calculation_support_enabled:
            from nevo.content_parsing.calculation_support import add_calculation_support

            try:
                async with asyncio.timeout(5 * 60):
                    supported = await add_calculation_support(
                        self.sessions, gateway, lesson_id, actor_id
                    )
                logger.info("Calculation support lesson=%s steps=%s", lesson_id, supported)
            except Exception:
                logger.warning("Calculation support not added lesson=%s", lesson_id, exc_info=True)
        if settings.me_earlier_ideas_enabled:
            from nevo.content_parsing.earlier_ideas import link_earlier_ideas

            try:
                async with asyncio.timeout(2 * 60):
                    linked = await link_earlier_ideas(self.sessions, gateway, lesson_id, actor_id)
                logger.info("Earlier ideas lesson=%s linked=%s", lesson_id, linked)
            except Exception:
                logger.warning("Earlier ideas not linked lesson=%s", lesson_id, exc_info=True)

    async def _repaired(self, parsed: object) -> None:
        """Once what the parse got wrong is repaired. Never the upload's failure.

        Ahead of the extras and Practice, which then find the repaired
        sections; they start together, so they wait on the one run.
        """

        from nevo.ai_gateway.service import AiGatewayService
        from nevo.content_parsing.repair import sweep

        lesson_id = getattr(parsed, "lesson_id", None)
        gateway = getattr(self.parser, "_ai_gateway", None)
        if not isinstance(gateway, AiGatewayService) or lesson_id is None:
            return

        async def repair() -> None:
            try:
                async with asyncio.timeout(6 * 60):
                    await sweep(self.sessions, self.parser, lesson_id=lesson_id, extras=False)
            except Exception:
                logger.warning("Lesson not repaired lesson=%s", lesson_id, exc_info=True)

        name = f"lesson-repair-{lesson_id}"
        task = next((item for item in self.extras if item.get_name() == name), None)
        if task is None:
            task = asyncio.create_task(repair(), name=name)
            self.extras.add(task)
            task.add_done_callback(self.extras.discard)
        await asyncio.shield(task)

    async def _release(self, upload_id: UUID, token: UUID):
        async with self.sessions.begin() as session:
            job = await session.get(UploadJob, upload_id)
            if job is not None and job.parse_lease_token == token:
                job.parse_lease_token = None
                job.parse_lease_until = None
                # A restart is not the file's doing, so it is not a try.
                job.stage_times = {
                    **(job.stage_times or {}),
                    TRIES_KEY: max(0, _tries(job) - 1),
                }


def _tries(job: UploadJob) -> int:
    tries = (job.stage_times or {}).get(TRIES_KEY)
    return tries if isinstance(tries, int) else 0


async def _stop(work: "asyncio.Task[Any]") -> None:
    work.cancel()
    await asyncio.gather(work, return_exceptions=True)


def _upload_structure(parsed):
    from nevo.api.product_learning import _upload_structure as serialize

    return serialize(parsed)


def structure_so_far(segments: list[Any], modules: list[Any]) -> dict[str, object]:
    """S114: the found structure as the status read shows it (camelCase rows)."""

    return {
        "segments": [
            {
                "segmentKey": str(item.segment_key),
                "title": item.title,
                "contentType": item.content_type.value,
                "sequenceOrder": item.sequence_order,
                "estimatedMinutes": item.estimated_minutes,
                "needsReview": item.needs_review,
            }
            for item in segments
        ],
        "modules": [
            {
                "title": module.title,
                "sequenceOrder": position,
                "segmentIds": list(module.segment_keys),
                "recap": module.recap,
                "preview": module.preview,
            }
            for position, module in enumerate(modules, start=1)
        ],
    }
