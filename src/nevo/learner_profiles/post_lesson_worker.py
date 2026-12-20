import asyncio
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.attention_flags.service import AttentionFlagDetectionService
from nevo.consent.guardian import consent_view
from nevo.db.models.account import ConsentRecord, User
from nevo.db.models.product import PostLessonProcessing
from nevo.domain.accounts.vocabulary import ConsentStatus
from nevo.domain.consent.vocabulary import REQUIRED_LEARNING_CONSENT
from nevo.intelligence.accommodation_service import AccommodationInferenceService
from nevo.intelligence.learner_scope import is_individual
from nevo.learner_profiles.accommodation_history import record_accommodation_changes
from nevo.learner_profiles.profile_updates import PostLessonProfileUpdateService
from nevo.notifications.digests import notify_modality_shifts

MAX_ATTEMPTS = 5


async def enqueue_post_lesson(
    session: AsyncSession,
    *,
    session_id: UUID,
    student_id: UUID,
    completed_at: datetime | None = None,
) -> str:
    """Queue processing in the caller's transaction, without committing progress early."""
    now = datetime.now(UTC)
    await session.execute(
        insert(PostLessonProcessing)
        .values(
            session_id=session_id,
            student_id=student_id,
            completed_at=completed_at or now,
            status="pending",
            next_attempt_at=now,
        )
        .on_conflict_do_nothing(index_elements=[PostLessonProcessing.session_id])
    )
    record = await session.get(PostLessonProcessing, session_id)
    return record.status if record is not None else "pending"


class PostLessonProcessingWorker:
    def __init__(
        self,
        *,
        sessions: async_sessionmaker[AsyncSession],
        profile_service: PostLessonProfileUpdateService,
        flag_service: AttentionFlagDetectionService,
        accommodation_service: AccommodationInferenceService | None = None,
        # Post-lesson profile work, 3s -> 15s. This was the hungriest
        # loop of the lot and the one least in a hurry: the profile is
        # read on the next lesson, not this second. 19 November.
        poll_seconds: float = 15,
    ) -> None:
        self._sessions = sessions
        self._profile_service = profile_service
        self._flag_service = flag_service
        self._accommodation_service = accommodation_service
        self._poll_seconds = poll_seconds
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="post-lesson-processing")

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        with suppress(asyncio.CancelledError):
            await self._task
        self._task = None

    async def enqueue(
        self,
        *,
        session_id: UUID,
        student_id: UUID,
        completed_at: datetime | None = None,
    ) -> str:
        async with self._sessions.begin() as session:
            return await enqueue_post_lesson(
                session,
                session_id=session_id,
                student_id=student_id,
                completed_at=completed_at,
            )

    async def process_next(self) -> bool:
        job = await self._claim()
        if job is None:
            return False
        session_id, student_id, profile_updated, flags_evaluated = job
        try:
            if not await self._check_consent(session_id, student_id):
                return True
            # Flags are written for a teacher to act on, and a /me learner has
            # none (Teslim, 20 Dec): the profile is updated, nothing is flagged.
            has_teachers = not await self._is_individual(student_id)
            if not profile_updated:
                await self._profile_service.update_after_lesson(
                    student_id=student_id,
                    lesson_session_id=session_id,
                    requested_by_user_id=student_id,
                    raise_flags=has_teachers,
                )
                await self._mark_stage(session_id, profile_updated=True)
            if has_teachers and not flags_evaluated:
                if not await self._check_consent(session_id, student_id):
                    return True
                await self._flag_service.evaluate_student(
                    student_id=student_id,
                    requested_by_user_id=student_id,
                )
                await self._mark_stage(session_id, flags_evaluated=True)
            if not await self._check_consent(session_id, student_id):
                return True
            await self._record_accommodation_changes(student_id)
            async with self._sessions.begin() as session:
                await notify_modality_shifts(
                    session,
                    lesson_session_id=session_id,
                    student_id=student_id,
                )
            await self._complete(session_id)
        except Exception as error:
            await self._retry(session_id, error)
        return True

    async def _is_individual(self, student_id: UUID) -> bool:
        async with self._sessions() as session:
            student = await session.get(User, student_id)
            return student is not None and is_individual(student)

    async def _check_consent(self, session_id: UUID, student_id: UUID) -> bool:
        async with self._sessions.begin() as session:
            consent = await session.scalar(
                select(ConsentRecord.status).where(
                    ConsentRecord.subject_user_id == student_id,
                    ConsentRecord.consent_type == REQUIRED_LEARNING_CONSENT,
                )
            )
            student = await session.get(User, student_id)
            if student is not None and is_individual(student):
                # /me: no school consent record exists. An adult needs nobody's
                # consent; one under eighteen waits for their guardian's.
                view = await consent_view(session, student)
                if view.state in {"not_required", "granted"}:
                    consent = ConsentStatus.CONFIRMED
            from nevo.consent.age_assurance import age_check_blocks

            held = await age_check_blocks(session, student_id)
            if consent is ConsentStatus.CONFIRMED and not held:
                return True
            record = await session.get(PostLessonProcessing, session_id, with_for_update=True)
            if record is not None:
                record.status = "consent_blocked"
                record.last_error = (
                    "age_check_pending"
                    if held
                    else (
                        "consent_withdrawn"
                        if consent is ConsentStatus.WITHDRAWN
                        else "consent_required"
                    )
                )
                record.next_attempt_at = datetime.now(UTC) + timedelta(minutes=15)
                record.attempt_count = max(0, record.attempt_count - 1)
            return False

    async def _record_accommodation_changes(self, student_id: UUID) -> None:
        """Write down any accommodation that started or stopped this lesson.

        Here rather than on the screen that reads them: an accommodation
        Nevo applied is applied whether or not anybody opens the surface, and
        a log written on a page load is a log of page loads.
        """

        if self._accommodation_service is None:
            return
        analysis = await self._accommodation_service.analyse_next_session(student_id=student_id)
        async with self._sessions.begin() as session:
            await record_accommodation_changes(
                session,
                student_id=student_id,
                active={signal.accommodation for signal in analysis.active},
                prompted_by={
                    signal.accommodation: signal.frontend_signal for signal in analysis.active
                },
                observed_over_lessons=max(
                    (signal.lesson_count for signal in analysis.active),
                    default=None,
                ),
            )

    async def _run(self) -> None:
        while True:
            worked = await self.process_next()
            if not worked:
                await asyncio.sleep(self._poll_seconds)

    async def _claim(self) -> tuple[UUID, UUID, bool, bool] | None:
        now = datetime.now(UTC)
        async with self._sessions.begin() as session:
            record = await session.scalar(
                select(PostLessonProcessing)
                .where(
                    PostLessonProcessing.attempt_count < MAX_ATTEMPTS,
                    PostLessonProcessing.next_attempt_at <= now,
                    or_(
                        PostLessonProcessing.status.in_(("pending", "failed", "consent_blocked")),
                        PostLessonProcessing.status == "processing",
                    ),
                )
                .order_by(PostLessonProcessing.next_attempt_at)
                .with_for_update(skip_locked=True)
                .limit(1)
            )
            if record is None:
                return None
            record.status = "processing"
            record.attempt_count += 1
            record.next_attempt_at = now + timedelta(minutes=10)
            record.last_error = None
            return (
                record.session_id,
                record.student_id,
                record.profile_updated,
                record.flags_evaluated,
            )

    async def _mark_stage(self, session_id: UUID, **values: bool) -> None:
        async with self._sessions.begin() as session:
            record = await session.get(PostLessonProcessing, session_id, with_for_update=True)
            if record is not None:
                for field, value in values.items():
                    setattr(record, field, value)

    async def _complete(self, session_id: UUID) -> None:
        async with self._sessions.begin() as session:
            record = await session.get(PostLessonProcessing, session_id, with_for_update=True)
            if record is not None:
                record.status = "completed"
                record.processed_at = datetime.now(UTC)
                record.last_error = None

    async def _retry(self, session_id: UUID, error: Exception) -> None:
        async with self._sessions.begin() as session:
            record = await session.get(PostLessonProcessing, session_id, with_for_update=True)
            if record is None:
                return
            record.status = (
                "permanently_failed" if record.attempt_count >= MAX_ATTEMPTS else "failed"
            )
            delay_minutes = min(60, 2 ** max(0, record.attempt_count - 1))
            record.next_attempt_at = datetime.now(UTC) + timedelta(minutes=delay_minutes)
            record.last_error = str(error)[:1000]
