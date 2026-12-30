from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.retention.repositories import SqlAlchemyRetentionRepository
from nevo.retention.schedule import ScheduleResult, apply_schedule

DEFAULT_BATCH_SIZE = 200


@dataclass(frozen=True, slots=True)
class RetentionSweepResult:
    scanned: int
    anonymised: int
    chats_removed: int = 0
    failed: int = 0
    receipts_removed: int = 0

    def summary(self) -> str:
        return (
            f"anonymised {self.anonymised} of {self.scanned} expired student "
            f"records, removed {self.chats_removed} expired chats and "
            f"{self.receipts_removed} deletion records past 24 months; "
            f"{self.failed} purges require retry"
        )


class RetentionService:
    """Erase linked records and managed files after the recorded purpose ends.

    Earlier name-only anonymisation does not count as a completed purge.
    Storage failures preserve a retry receipt rather than reporting success.
    """

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        *,
        storage=None,
        receipt_key=None,
        consent_storage=None,
    ) -> None:
        self._sessions = sessions
        self._storage = storage
        #: The private bucket consent-form photographs are kept in.
        self._consent_storage = consent_storage
        self._receipt_key = receipt_key
        self._repository = SqlAlchemyRetentionRepository(sessions)

    async def sweep(
        self,
        *,
        now: datetime | None = None,
        batch_size: int = DEFAULT_BATCH_SIZE,
    ) -> RetentionSweepResult:
        current_time = now or datetime.now(UTC)
        from nevo.consent.age_assurance import prepare_pending_holds

        await prepare_pending_holds(self._sessions, current_time)
        wanted = await self._repository.find_due_students(current_time, batch_size)
        anonymised = failed = 0
        for student_id in wanted:
            try:
                if await self._purge(student_id, current_time):
                    anonymised += 1
            except Exception:
                failed += 1
                # A partial deletion is retryable, never reported as completed.
                await self._repository.mark_purge_retry(student_id)
        chats_removed = await self._sweep_chats(current_time)
        receipts_removed = await self._repository.expire_receipts(current_time)
        return RetentionSweepResult(
            scanned=len(wanted),
            anonymised=anonymised,
            chats_removed=chats_removed,
            failed=failed,
            receipts_removed=receipts_removed,
        )

    async def apply_schedule(self, *, now: datetime | None = None) -> ScheduleResult:
        """The clocks other than the 180-day one: nevo.retention.schedule (S195)."""

        return await apply_schedule(
            self._sessions,
            storage=self._storage,
            consent_storage=self._consent_storage,
            now=now,
        )

    async def _purge(self, student_id: UUID, now):
        if not self._receipt_key:
            raise RuntimeError("Retention audit key is unavailable")
        eligible = await self._repository.prepare_purge_job(student_id, now, self._receipt_key)
        if not eligible:
            return False
        if self._storage is None or not self._storage.configured:
            raise RuntimeError("Retention storage is unavailable")
        return await self._repository.finalize_purge(
            student_id, now, self._storage, consent_storage=self._consent_storage
        )

    async def _sweep_chats(self, now: datetime) -> int:
        removed = 0
        while True:
            batch = await self._repository.sweep_chat_batch(now, DEFAULT_BATCH_SIZE)
            removed += batch
            if batch < DEFAULT_BATCH_SIZE:
                return removed

    @staticmethod
    def _is_expired(
        deactivated_at: datetime | None,
        retention_days: int,
        now: datetime,
    ) -> bool:
        if deactivated_at is None:
            return False
        if deactivated_at.tzinfo is None:
            deactivated_at = deactivated_at.replace(tzinfo=UTC)
        return now - deactivated_at >= timedelta(days=retention_days)
