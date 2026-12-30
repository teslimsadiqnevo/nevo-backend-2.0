import hashlib
import hmac
from datetime import datetime, timedelta
from typing import cast
from uuid import UUID

from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from nevo.db.models.account import ConsentRecord, School, User
from nevo.db.models.ask_nevo import AskNevoThread
from nevo.db.models.consent import ParentLink
from nevo.db.models.retention import LearnerPurgeReceipt
from nevo.db.models.safety import ContentSafetyEvent
from nevo.domain.accounts.vocabulary import UserRole, UserStatus
from nevo.domain.ask_nevo.vocabulary import AskNevoRole
from nevo.retention.purge import clear_identity, delete_learner_records

#: Lydia, 26 Dec: long enough that an audit in any year can see the year before.
RECEIPT_MONTHS = 24


async def _close_parents_left_with_no_child(
    session: AsyncSession, student_id: UUID, now: datetime
) -> None:
    """Start the parent's own thirty days, since the link that shows it is going."""

    others = aliased(ParentLink)
    for parent in await session.scalars(
        select(User)
        .where(
            User.id.in_(
                select(ParentLink.parent_id).where(
                    ParentLink.student_id == student_id,
                    ParentLink.parent_id.is_not(None),
                    ~select(others.id)
                    .where(
                        others.parent_id == ParentLink.parent_id,
                        others.student_id != student_id,
                    )
                    .exists(),
                )
            ),
            User.deactivated_at.is_(None),
        )
        .with_for_update()
    ):
        parent.status = UserStatus.DEACTIVATED
        parent.deactivated_at = now


class SqlAlchemyRetentionRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def find_due_students(self, now: datetime, batch_size: int) -> list[UUID]:
        async with self._sessions() as session:
            return list(
                await session.scalars(
                    select(User.id)
                    .where(
                        User.role == UserRole.STUDENT,
                        User.retention_due_at <= now,
                        User.retention_purged_at.is_(None),
                    )
                    .order_by(User.retention_due_at)
                    .limit(batch_size)
                )
            )

    async def mark_purge_retry(self, student_id: UUID) -> None:
        async with self._sessions.begin() as session:
            record = await session.scalar(
                select(LearnerPurgeReceipt).where(LearnerPurgeReceipt.student_id == student_id)
            )
            if record:
                record.status, record.error_code = "retry", "purge_incomplete"

    async def prepare_purge_job(self, student_id: UUID, now: datetime, receipt_key: str) -> bool:
        """Open (or reuse) the purge receipt for a student, inside its own lock.

        Returns False if the student is no longer eligible. Committing the
        receipt before external deletion means a crash here is observable
        and retryable rather than silently lost.
        """
        async with self._sessions.begin() as session:
            student = await session.get(User, student_id, with_for_update=True)
            if (
                not student
                or student.retention_purged_at
                or not student.retention_due_at
                or student.retention_due_at > now
            ):
                return False
            digest = hmac.new(
                receipt_key.encode(), f"retention-v1:{student_id}".encode(), hashlib.sha256
            ).hexdigest()
            job = await session.scalar(
                select(LearnerPurgeReceipt).where(LearnerPurgeReceipt.subject_digest == digest)
            )
            if job is None:
                job = LearnerPurgeReceipt(
                    student_id=student_id,
                    school_id=student.school_id,
                    subject_digest=digest,
                    object_paths=[],
                    counts={},
                )
                session.add(job)
        return True

    async def finalize_purge(
        self, student_id: UUID, now: datetime, storage, *, consent_storage=None
    ) -> bool:
        async with self._sessions.begin() as session:
            student = await session.get(User, student_id, with_for_update=True)
            if student.retention_purged_at or student.retention_due_at > now:
                return False
            job = await session.scalar(
                select(LearnerPurgeReceipt)
                .where(LearnerPurgeReceipt.student_id == student_id)
                .with_for_update()
            )
            paths = set(job.object_paths or [])
            paths.update(await storage.list_paths(f"images/profiles/{student_id}"))
            # Consent forms live in their own private bucket. Any written before
            # it existed sat with the media, so both are cleared.
            consent_stores = [storage] + ([consent_storage] if consent_storage else [])
            for store in consent_stores:
                paths.update(await store.list_paths(f"consent/written/{student_id}"))
            from nevo.retention.schedule import keep_consents

            # Proof of a consent has twelve months of its own (S195).
            kept_forms = await keep_consents(session, cast(User, student))
            image_path = (student.preferences or {}).get("profileImagePath")
            if isinstance(image_path, str) and image_path.startswith(
                f"images/profiles/{student_id}/"
            ):
                paths.add(image_path)
            paths.update(
                path
                for path in await session.scalars(
                    select(ConsentRecord.evidence_storage_path).where(
                        ConsentRecord.subject_user_id == student_id
                    )
                )
                if path
            )
            for path in paths - kept_forms:
                if not any(
                    path.startswith(prefix)
                    for prefix in (
                        f"images/profiles/{student_id}/",
                        f"consent/written/{student_id}/",
                    )
                ):
                    raise RuntimeError("Retention object ownership could not be established")
                if path.startswith(f"consent/written/{student_id}/"):
                    for store in consent_stores:
                        await store.delete(path)
                else:
                    await storage.delete(path)
            # Safety records stay their twelve months; the child's words in them do not.
            await session.execute(
                update(ContentSafetyEvent)
                .where(
                    or_(
                        ContentSafetyEvent.student_id == student_id,
                        ContentSafetyEvent.actor_user_id == student_id,
                    )
                )
                .values(review_material=None, allowed_material=None)
            )
            await _close_parents_left_with_no_child(session, student_id, now)
            counts = await delete_learner_records(session, student)
            clear_identity(student, now)
            job.status, job.error_code, job.completed_at = "completed", None, now
            job.student_id, job.object_paths, job.counts = None, [], counts
        return True

    async def sweep_chat_batch(self, now: datetime, batch_size: int) -> int:
        """Remove Ask Nevo conversations past their school's window.

        A chat holds a child's own words, which is about as sensitive as
        this product gets. It expires on the same clock as everything else
        rather than sitting there indefinitely, and one the asker deleted
        goes at the next sweep regardless of age.
        """
        async with self._sessions.begin() as session:
            expired = list(
                await session.scalars(
                    select(AskNevoThread.id)
                    .outerjoin(School, School.id == AskNevoThread.school_id)
                    .where(
                        or_(
                            AskNevoThread.deleted_at.is_not(None),
                            and_(
                                AskNevoThread.role == AskNevoRole.TEACHER,
                                AskNevoThread.created_at <= now - timedelta(days=90),
                            ),
                            AskNevoThread.last_message_at
                            < now
                            - func.make_interval(
                                0,
                                0,
                                0,
                                func.least(func.coalesce(School.data_retention_days, 180), 180),
                            ),
                        )
                    )
                    .limit(batch_size)
                )
            )
            if expired:
                await session.execute(delete(AskNevoThread).where(AskNevoThread.id.in_(expired)))
        return len(expired)

    async def expire_receipts(self, now: datetime) -> int:
        """Delete each proof of a finished erasure RECEIPT_MONTHS after it was made.

        One still pending or being retried stays: that erasure is not done, so
        it is work owed rather than proof of anything.
        """
        async with self._sessions.begin() as session:
            expired = await session.scalars(
                delete(LearnerPurgeReceipt)
                .where(
                    LearnerPurgeReceipt.status == "completed",
                    LearnerPurgeReceipt.created_at <= now - func.make_interval(0, RECEIPT_MONTHS),
                )
                .returning(LearnerPurgeReceipt.id)
            )
            return len(expired.all())
