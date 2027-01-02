"""Optional media runs after the reviewable lesson commits, never on its critical path."""

import asyncio
import hashlib
import json
import logging
import re
import time
from contextlib import suppress
from copy import deepcopy
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.ai_gateway.safety import POLICY_VERSION, LessonSafetyContext, SafetyBlocked
from nevo.api.lesson_contracts import AudioVariant, VisualVariant, is_practice_question
from nevo.db.models.account import User
from nevo.db.models.content import Lesson, LessonSegment
from nevo.db.models.deferred_media import DeferredLessonMedia, VisualSafetyRestamp
from nevo.db.models.scheduled_job import ScheduledJobRun
from nevo.domain.content_parsing.entities import ParsedLessonSegment
from nevo.domain.intelligence.vocabulary import ContentModality, LessonContentType
from nevo.ops.media_usage import for_lesson
from nevo.visuals.service import VisualEducationalReviewError, VisualGenerationError

logger = logging.getLogger(__name__)

#: Failures that were not the item's own: nothing about it was judged.
REFILLABLE = (
    "generation_unavailable",
    "generation_interrupted",
    "provider_quota",
    "provider_not_configured",
)
#: The provider turned us away: no credit, or a key it does not accept.
REFUSED = ("provider_quota", "provider_not_configured")
_REFUSAL = re.compile(r"status 40[123]\b|quota|no credits|out of credit|insufficient", re.I)
#: The 12-hourly job whose start opens a run of refills.
REFILL_JOB = "lessons.repair"
#: The most made again in one run, so a top-up is never spent without limit.
REFILLS_PER_RUN = {"audio": 400, "image": 250}
#: Times one item may fail by itself, and failures in a run that end the run.
REFILL_TRIES = 3
REFILL_FAILURES = 3
#: How long to leave it once there is nothing to make again.
REFILL_IDLE_SECONDS = 300


class MediaPreparationFailure(RuntimeError):
    pass


def source_hash(row: Any) -> str:
    calculation = row.calculation_variant or {}
    payload = [
        row.body,
        row.title,
        calculation.get("expression"),
        [
            [step.get("stepId"), step.get("prompt"), step.get("answer")]
            for step in calculation.get("steps", [])
        ],
    ]
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def core_only(segment):
    calculation = segment.calculation_variant
    if calculation:
        calculation = {
            **calculation,
            "steps": [{**step, "narrationAudio": None} for step in calculation.get("steps", [])],
        }
    pending = (
        bool(segment.audio_variant)
        or ContentModality.VISUAL in segment.available_modalities
        or bool(
            calculation
            and any(
                step.get("narrationAudio")
                for step in (segment.calculation_variant or {}).get("steps", [])
            )
        )
    )
    return replace(
        segment,
        visual_variant=None,
        audio_variant=None,
        calculation_variant=calculation,
        available_modalities=tuple(
            m
            for m in segment.available_modalities
            if m not in {ContentModality.AUDIO, ContentModality.VISUAL}
        ),
        needs_review=segment.needs_review or pending,
        review_reasons=tuple(
            dict.fromkeys(
                [*segment.review_reasons, *(["optional_media_pending_review"] if pending else [])]
            )
        ),
    )


def visual_failure(error: Exception) -> tuple[str, dict[str, object]]:
    """The code a lost picture is filed under, and why, in words.

    A code on its own told nobody anything: "visual_generation_failed" is how
    every image in a lesson went missing for two days. The reason goes on the
    job beside the code, where the media review route shows it.
    """

    failure = (
        "educational_review_failed"
        if "failed educational review" in str(error).casefold()
        else "provider_quota"
        if _REFUSAL.search(str(error))
        else "generation_unavailable"
    )
    return failure, {"reason": str(error)}


def _refused(notes: list[dict[str, Any]]) -> bool:
    return any(_REFUSAL.search(str(note.get("reason") or "")) for note in notes)


def _asked_again(job: DeferredLessonMedia, segment: LessonSegment) -> None:
    """Point a lost item at the section's present words."""

    if source_hash(segment) == job.source_hash:
        return
    payload = {**job.payload, "body": segment.body, "title": segment.title, "visual_variant": None}
    payload["audio_variant"] = (
        {"script": segment.body[:700].strip()} if payload.get("audio_variant") else None
    )
    calculation: dict[str, Any] | None = deepcopy(segment.calculation_variant)
    if calculation and job.kind == "audio":
        for step in calculation.get("steps", []):
            step["narrationAudio"] = {"script": step.get("prompt") or ""}
    job.payload = {**payload, "calculation_variant": calculation}
    job.source_hash = source_hash(segment)


async def ask_for_media(
    session: AsyncSession, segment: LessonSegment, wanted: set[str], actor_id: UUID
) -> None:
    """Queue the audio and picture of a section a repair wrote, as an upload does."""

    source = ParsedLessonSegment(
        segment_key=segment.segment_key,
        content_type=segment.content_type,
        sequence_order=segment.sequence_order,
        title=segment.title,
        body=segment.body,
        available_modalities=tuple(
            dict.fromkeys(
                [
                    *(ContentModality(item) for item in segment.available_modalities or []),
                    *([ContentModality.VISUAL] if "visual" in wanted else []),
                ]
            )
        ),
        text_variant=segment.text_variant,
        audio_variant={"script": segment.body[:700].strip()} if "audio" in wanted else None,
        calculation_variant=segment.calculation_variant,
        comprehension_checkpoints=tuple(segment.comprehension_checkpoints or ()),
    )
    # What was asked for the words it replaces is asked for these instead.
    await session.execute(
        delete(DeferredLessonMedia).where(DeferredLessonMedia.segment_id == segment.id)
    )
    enqueue_media(session, segment, source, actor_id)


def enqueue_media(session: AsyncSession, row, source, actor_id: UUID):
    kinds = []
    if (
        ContentModality.VISUAL in source.available_modalities
        and source.content_type != LessonContentType.CALCULATION
        and not is_practice_question(source)
    ):
        kinds.append("image")
    if source.audio_variant or any(
        step.get("narrationAudio") for step in (source.calculation_variant or {}).get("steps", [])
    ):
        kinds.append("audio")
    for kind in kinds:
        session.add(
            DeferredLessonMedia(
                lesson_id=row.lesson_id,
                segment_id=row.id,
                requested_by=actor_id,
                kind=kind,
                status="queued",
                source_hash=source_hash(row),
                payload=asdict(source),
                attempts=0,
            )
        )


def segment_from_payload(payload):
    value = dict(payload)
    value["content_type"] = LessonContentType(value["content_type"])
    value["available_modalities"] = tuple(ContentModality(m) for m in value["available_modalities"])
    for field in ("comprehension_checkpoints", "review_reasons"):
        value[field] = tuple(value.get(field) or [])
    return ParsedLessonSegment(**value)


class DeferredMediaWorker:
    def __init__(self, sessions, parser):
        self.sessions, self.parser = sessions, parser
        self.tasks = []
        self.refill_after: dict[str, float] = {}
        self.audio_limit = asyncio.Semaphore(4)

    #: One loop per medium, not six. These share an event loop with the API,
    #: and six loops waking every five seconds against a database an ocean
    #: away bought nothing: the work is bounded by the providers, not by how
    #: many pollers ask for it. 19 November, after the API went to 16s.
    #: Raise these only once the loops have a dyno of their own.
    CONCURRENCY = (("image", 1), ("audio", 1))
    #: How long to wait after finding nothing. A lesson's media starting up
    #: to this late is invisible to a teacher; the old five seconds was not
    #: invisible to the API.
    IDLE_SECONDS = 20
    #: The stored-image safety recheck is housekeeping with no one waiting on
    #: it, so it has no business polling every ten seconds.
    RESTAMP_IDLE_SECONDS = 300

    def start(self):
        if not self.tasks:
            self.tasks = [
                asyncio.create_task(self._run(kind), name=f"lesson-media-{kind}-{i}")
                for kind, count in self.CONCURRENCY
                for i in range(count)
            ]
            self.tasks.append(
                asyncio.create_task(self._run_restamps(), name="lesson-media-restamp")
            )

    async def stop(self):
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.tasks = []

    async def _run(self, kind):
        while True:
            try:
                if not await self.process_next(kind) and not await self.refill_next(kind):
                    await asyncio.sleep(self.IDLE_SECONDS)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Optional lesson media worker failed")
                await asyncio.sleep(self.IDLE_SECONDS)

    async def _run_restamps(self):
        while True:
            try:
                if not await self.process_restamp_next():
                    await asyncio.sleep(self.RESTAMP_IDLE_SECONDS)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Stored image safety recheck failed")
                await asyncio.sleep(self.RESTAMP_IDLE_SECONDS)

    async def process_restamp_next(self):
        if (
            not self.parser._visual_generation
            or not self.parser._visual_generation.recheck_configured
        ):
            return False
        now = datetime.now(UTC)
        async with self.sessions.begin() as session:
            await session.execute(
                update(VisualSafetyRestamp)
                .where(
                    VisualSafetyRestamp.status == "processing",
                    VisualSafetyRestamp.lease_until < now,
                    VisualSafetyRestamp.attempts >= 3,
                )
                .values(status="failed", failure_code="review_unavailable", completed_at=now)
            )
            stamp = LessonSegment.visual_variant["safetyPolicyVersion"].astext
            path = LessonSegment.visual_variant["storagePath"].astext
            caption = LessonSegment.visual_variant["caption"].astext
            record = await session.scalar(
                select(LessonSegment)
                .where(
                    LessonSegment.visual_variant.is_not(None),
                    path.is_not(None),
                    or_(
                        stamp.is_(None),
                        stamp != POLICY_VERSION,
                        caption.is_(None),
                        caption == "Lesson visual",
                        caption == LessonSegment.title,
                    ),
                    ~select(VisualSafetyRestamp.id)
                    .where(
                        VisualSafetyRestamp.segment_id == LessonSegment.id,
                        VisualSafetyRestamp.policy_version == POLICY_VERSION,
                        VisualSafetyRestamp.storage_path == path,
                    )
                    .exists(),
                )
                .order_by(LessonSegment.created_at)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if record is not None:
                existing = await session.scalar(
                    select(VisualSafetyRestamp)
                    .where(
                        VisualSafetyRestamp.segment_id == record.id,
                        VisualSafetyRestamp.policy_version == POLICY_VERSION,
                    )
                    .with_for_update()
                )
                if existing is None:
                    session.add(
                        VisualSafetyRestamp(
                            segment_id=record.id,
                            policy_version=POLICY_VERSION,
                            storage_path=record.visual_variant["storagePath"],
                            status="queued",
                            attempts=0,
                        )
                    )
                else:
                    existing.storage_path = record.visual_variant["storagePath"]
                    existing.status, existing.attempts = "queued", 0
                    existing.failure_code = existing.completed_at = existing.lease_until = None
                    existing.caption_candidate = existing.caption_approved_at = (
                        existing.caption_approved_by
                    ) = None
                    existing.caption_approved_by_name = None
                return True
            task = await session.scalar(
                select(VisualSafetyRestamp)
                .where(
                    VisualSafetyRestamp.policy_version == POLICY_VERSION,
                    VisualSafetyRestamp.attempts < 3,
                    or_(
                        VisualSafetyRestamp.status == "queued",
                        (VisualSafetyRestamp.status.in_(["processing", "failed"]))
                        & (VisualSafetyRestamp.lease_until < now),
                    ),
                )
                .order_by(VisualSafetyRestamp.created_at)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if task is None:
                return False
            task.status, task.attempts = "processing", task.attempts + 1
            task.lease_until = now + timedelta(minutes=4)
            identity, segment_id, storage_path = task.id, task.segment_id, task.storage_path
            segment = await session.get(LessonSegment, segment_id)
            if segment is None or (segment.visual_variant or {}).get("storagePath") != storage_path:
                task.status, task.completed_at, task.lease_until = "stale", now, None
                return True
            lesson_text = f"{segment.title or ''}\n{segment.body}"
        try:
            async with asyncio.timeout(3 * 60):
                description = await self.parser._visual_generation.recheck_existing(
                    storage_path=storage_path, lesson_text=lesson_text
                )
        except SafetyBlocked:
            await self._complete_restamp(identity, storage_path, failure="content_safety_blocked")
        except VisualEducationalReviewError as error:
            await self._complete_restamp(identity, storage_path, failure=error.category)
        except Exception:
            logger.exception("Stored image review could not complete segment=%s", segment_id)
            await self._complete_restamp(identity, storage_path, failure="review_unavailable")
        else:
            await self._complete_restamp(identity, storage_path, description=description)
        return True

    async def _complete_restamp(self, identity, storage_path, *, failure=None, description=None):
        now = datetime.now(UTC)
        async with self.sessions.begin() as session:
            task = await session.get(VisualSafetyRestamp, identity, with_for_update=True)
            if task is None or task.storage_path != storage_path:
                return
            segment = await session.get(LessonSegment, task.segment_id, with_for_update=True)
            if segment is None or (segment.visual_variant or {}).get("storagePath") != storage_path:
                task.status, task.completed_at, task.lease_until = "stale", now, None
                return
            task.failure_code = failure
            task.caption_candidate = description if not failure else None
            task.completed_at = now
            task.lease_until = (
                None
                if failure != "review_unavailable" or task.attempts >= 3
                else now + timedelta(minutes=5)
            )
            task.status = (
                "failed" if failure == "review_unavailable" else "blocked" if failure else "passed"
            )
            if failure:
                if task.status == "blocked":
                    segment.visual_variant = {
                        key: value
                        for key, value in segment.visual_variant.items()
                        if key != "safetyPolicyVersion"
                    }
                return
            segment.visual_variant = {
                **segment.visual_variant,
                "safetyPolicyVersion": POLICY_VERSION,
            }
            job = await session.scalar(
                select(DeferredLessonMedia)
                .where(
                    DeferredLessonMedia.segment_id == segment.id,
                    DeferredLessonMedia.kind == "image",
                )
                .with_for_update()
            )
            if job and (job.result or {}).get("image", {}).get("storagePath") == storage_path:
                job.result = {
                    **job.result,
                    "safetyPolicyVersion": POLICY_VERSION,
                    "image": {**job.result["image"], "safetyPolicyVersion": POLICY_VERSION},
                }

    async def _renew(self, identity, token):
        while True:
            await asyncio.sleep(30)
            async with self.sessions.begin() as session:
                await session.execute(
                    update(DeferredLessonMedia)
                    .where(
                        DeferredLessonMedia.id == identity,
                        DeferredLessonMedia.lease_token == token,
                        DeferredLessonMedia.status == "processing",
                    )
                    .values(lease_until=datetime.now(UTC) + timedelta(minutes=3))
                )

    async def refill_next(self, kind: str) -> bool:
        """Queue one lost item to be made again, when nothing new is waiting.

        One at a time, so the first is the test: a provider that turns it away
        ends the run there, and the next run, 12 hours on, tests again. While
        audio or pictures are kept off this costs one refused call a run, and
        once they are back every lost item follows by itself. A learner's new
        lesson always goes first. Withdrawn and refused-by-review items stay.
        """

        if time.monotonic() < self.refill_after.get(kind, 0):
            return False
        now = datetime.now(UTC)
        job = DeferredLessonMedia
        async with self.sessions.begin() as session:
            started = await session.scalar(
                select(ScheduledJobRun.last_started_at).where(
                    ScheduledJobRun.job_name == REFILL_JOB
                )
            )
            chosen = None
            if started is not None and await self._run_open(session, kind, started):
                live = (
                    LessonSegment.visual_variant["imageUrl"].astext
                    if kind == "image"
                    else LessonSegment.audio_variant["audioUrl"].astext
                )
                chosen = await session.scalar(
                    select(job)
                    .join(LessonSegment, LessonSegment.id == job.segment_id)
                    .join(Lesson, Lesson.id == job.lesson_id)
                    .join(User, User.id == Lesson.created_by_user_id)
                    .where(
                        job.kind == kind,
                        or_(
                            job.status == "stale",
                            and_(job.status == "failed", job.failure_code.in_(REFILLABLE)),
                        ),
                        job.approved_at.is_(None),
                        job.refills < REFILL_TRIES,
                        # Lost before this run: what fails in it waits for the next.
                        func.coalesce(job.refilled_at, job.completed_at, job.created_at) < started,
                        func.coalesce(live, "") == "",
                        ~LessonSegment.review_reasons.contains(["safety_hold"]),
                        User.synthetic.is_(False),
                    )
                    .order_by(Lesson.created_at.desc(), LessonSegment.sequence_order)
                    .limit(1)
                    .with_for_update(of=job, skip_locked=True)
                )
            if chosen is None:
                self.refill_after[kind] = time.monotonic() + REFILL_IDLE_SECONDS
                return False
            segment = await session.get(LessonSegment, chosen.segment_id)
            _asked_again(chosen, segment)
            chosen.status, chosen.attempts = "queued", 0
            chosen.refilled_at, chosen.refills = now, chosen.refills + 1
            chosen.result = chosen.failure_code = chosen.completed_at = None
            chosen.lease_token = chosen.lease_until = None
        return True

    @staticmethod
    async def _run_open(session: AsyncSession, kind: str, started: datetime) -> bool:
        """Whether this run may make another: not refused, not failing, not full."""

        job = DeferredLessonMedia
        rows = await session.execute(
            select(job.failure_code, func.count())
            .where(job.kind == kind, job.refilled_at >= started)
            .group_by(job.failure_code)
        )
        counts: dict[str | None, int] = {row[0]: row[1] for row in rows}
        return (
            not any(counts.get(code) for code in REFUSED)
            and sum(counts.get(code, 0) for code in REFILLABLE) < REFILL_FAILURES
            and sum(counts.values()) < REFILLS_PER_RUN[kind]
        )

    async def process_next(self, kind):
        now = datetime.now(UTC)
        async with self.sessions.begin() as session:
            await session.execute(
                update(DeferredLessonMedia)
                .where(
                    DeferredLessonMedia.kind == kind,
                    DeferredLessonMedia.status == "processing",
                    DeferredLessonMedia.lease_until < now,
                    DeferredLessonMedia.attempts >= 3,
                )
                .values(
                    status="failed",
                    failure_code="generation_interrupted",
                    completed_at=now,
                    lease_token=None,
                    lease_until=None,
                )
            )
            job = await session.scalar(
                select(DeferredLessonMedia)
                .where(
                    DeferredLessonMedia.kind == kind,
                    DeferredLessonMedia.attempts < 3,
                    or_(
                        DeferredLessonMedia.status == "queued",
                        (DeferredLessonMedia.status == "processing")
                        & (DeferredLessonMedia.lease_until < now),
                    ),
                )
                .order_by(DeferredLessonMedia.created_at)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if job is None:
                return False
            token = uuid4()
            job.status, job.lease_token = "processing", token
            job.lease_until, job.attempts = now + timedelta(minutes=3), job.attempts + 1
            identity, payload, actor = job.id, job.payload, job.requested_by
            row = await session.get(LessonSegment, job.segment_id)
            if row is None or source_hash(row) != job.source_hash:
                job.status, job.completed_at = "stale", now
                job.lease_token = job.lease_until = None
                return True
            lesson = await session.get(Lesson, job.lesson_id)
            if lesson is None:
                job.status, job.completed_at = "stale", now
                job.lease_token = job.lease_until = None
                return True
            lesson_context = LessonSafetyContext(
                subject=lesson.subject or "unspecified",
                level=str((lesson.source_reference or {}).get("level") or "unspecified"),
                curriculum=str((lesson.source_reference or {}).get("curriculum") or "unspecified"),
                source_type=lesson.source_type.value,
                uploader_provenance="authenticated_account",
                review_status="awaiting_media_review",
                lesson_id=str(lesson.id),
                section_id=str(row.id),
            )
            lesson_id = lesson.id
        heartbeat = asyncio.create_task(self._renew(identity, token))
        try:
            async with asyncio.timeout(15 * 60):
                with for_lesson(lesson_id):
                    result = await self._generate(
                        kind, segment_from_payload(payload), actor, lesson_context=lesson_context
                    )
            await self._finish(identity, token, result=result)
        except asyncio.CancelledError:
            async with self.sessions.begin() as session:
                await session.execute(
                    update(DeferredLessonMedia)
                    .where(
                        DeferredLessonMedia.id == identity,
                        DeferredLessonMedia.lease_token == token,
                    )
                    .values(status="queued", lease_token=None, lease_until=None)
                )
            raise
        except SafetyBlocked:
            await self._finish(identity, token, failure="content_safety_blocked")
        except VisualEducationalReviewError as error:
            await self._finish(
                identity,
                token,
                failure=(
                    "answer_revealing_content"
                    if error.category == "answer_revealing_content"
                    else "educational_review_failed"
                ),
                result={"reviewReason": error.reason},
            )
        except VisualGenerationError as error:
            failure, result = visual_failure(error)
            await self._finish(identity, token, failure=failure, result=result)
        except MediaPreparationFailure as error:
            await self._finish(identity, token, failure=str(error))
        except Exception:
            logger.exception("Optional media generation failed job=%s kind=%s", identity, kind)
            await self._finish(identity, token, failure="generation_unavailable")
        finally:
            heartbeat.cancel()
            with suppress(asyncio.CancelledError):
                await heartbeat
        return True

    async def _generate(self, kind, source, actor, *, lesson_context=None):
        notes = []
        if kind == "image":
            if (
                self.parser._visual_generation is None
                or not self.parser._visual_generation.configured
            ):
                raise MediaPreparationFailure("provider_not_configured")
            generated = await self.parser._generate_segment_visual(
                source,
                notes,
                requested_by_user_id=actor,
                lesson_safety_context=lesson_context,
            )
            asset = generated.visual_variant
            if (
                not asset
                or not asset.get("imageUrl")
                or asset.get("safetyPolicyVersion") != POLICY_VERSION
            ):
                if any(
                    "failed educational review" in str(note.get("reason") or "").casefold()
                    for note in notes
                ):
                    raise MediaPreparationFailure("educational_review_failed")
                if _refused(notes):
                    raise MediaPreparationFailure("provider_quota")
                raise ValueError("Image generation or safety review did not complete")
            image = VisualVariant.model_validate(asset).model_dump(mode="json", by_alias=True)
            return {"image": image, "safetyPolicyVersion": POLICY_VERSION}
        if self.parser._audio_generation is None or not self.parser._audio_generation.configured:
            raise MediaPreparationFailure("provider_not_configured")
        generated = await self.parser._generate_segment_audio(source, self.audio_limit, notes)
        audio = generated.audio_variant
        steps = [
            {"stepId": step["stepId"], "audio": step["narrationAudio"]}
            for step in (generated.calculation_variant or {}).get("steps", [])
            if (step.get("narrationAudio") or {}).get("audioUrl")
        ]
        if not (audio or {}).get("audioUrl") and not steps:
            if _refused(notes):
                raise MediaPreparationFailure("provider_quota")
            raise MediaPreparationFailure("generation_unavailable")
        if notes or "calculation_audio_generation_failed" in generated.review_reasons:
            raise ValueError("Narration generation was incomplete")
        scripts = [str((audio or {}).get("script") or "")]
        scripts.extend(str(step["audio"].get("script") or "") for step in steps)
        await self.parser._ai_gateway.check_content(
            "\n".join(scripts),
            requester_user_id=actor,
            phase="lesson_narration",
            lesson_context=lesson_context,
        )
        return {
            "audio": AudioVariant.model_validate(audio).model_dump(mode="json", by_alias=True)
            if audio and audio.get("audioUrl")
            else None,
            "stepNarrations": [
                {
                    "stepId": step["stepId"],
                    "audio": AudioVariant.model_validate(step["audio"]).model_dump(
                        mode="json", by_alias=True
                    ),
                }
                for step in steps
            ],
            "safetyPolicyVersion": POLICY_VERSION,
        }

    async def _finish(self, identity, token, *, result=None, failure=None):
        async with self.sessions.begin() as session:
            job = await session.get(DeferredLessonMedia, identity, with_for_update=True)
            if job is None or job.lease_token != token:
                return
            row = await session.get(LessonSegment, job.segment_id)
            job.completed_at = datetime.now(UTC)
            job.lease_token = job.lease_until = None
            if row is None or source_hash(row) != job.source_hash:
                job.status = "stale"
                return
            job.result, job.failure_code = result, failure
            if failure in REFUSED and job.refills:
                job.refills -= 1  # not this item's failure
            job.status = "failed" if failure else "awaiting_review"
            if job.status == "awaiting_review":
                await self._approve_for_own_lesson(session, job)

    @staticmethod
    async def _approve_for_own_lesson(session: AsyncSession, job: DeferredLessonMedia) -> None:
        """A /me learner's own lesson has no teacher to approve its media (ME-K12).

        Approved the moment it is ready, through the same approval a teacher's
        click runs, with the learner as approver - so it still refuses
        anything without the current safety stamp. Anything it refuses stays
        awaiting review, as before. A school lesson is untouched.
        """
        from fastapi import HTTPException

        from nevo.db.models.account import User
        from nevo.media_review.service import _approve

        # Read before approving: a rolled-back approval expires the row, and
        # reading it then would itself fail.
        job_id, lesson_id = job.id, job.lesson_id
        lesson = await session.get(Lesson, lesson_id)
        if lesson is None or lesson.school_id is not None:
            return
        learner = await session.get(User, lesson.created_by_user_id)
        if learner is None or learner.school_id is not None:
            return
        try:
            async with session.begin_nested():
                await _approve(session, learner, lesson_id, job_id)
        except HTTPException as refused:
            logger.info("Own-lesson media %s left for review: %s", job_id, refused.detail)
        except Exception:
            # Never let approving break the job's own finish: the media is
            # kept, awaiting review, exactly as before this existed.
            logger.exception("Own-lesson media %s could not be approved", job_id)
