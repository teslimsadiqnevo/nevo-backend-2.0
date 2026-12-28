"""Request-scoped retention reads/writes behind the school admin's own endpoints.

Separate from `repositories.SqlAlchemyRetentionRepository`, which opens its own
sessions for the background purge sweep; these take the request's session.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.db.models.account import ConsentRecord, User
from nevo.db.models.retention import LearnerPurgeReceipt
from nevo.domain.accounts.vocabulary import ConsentStatus


class StudentNotFound(Exception):
    pass


@dataclass
class RetentionCessation:
    student_id: UUID
    purpose_ended_at: datetime | None
    purge_due_at: datetime | None
    purged_at: datetime | None


async def end_purpose(
    session: AsyncSession, school_id: UUID, student_id: UUID
) -> RetentionCessation:
    """Record cessation now; erasure cannot be undone after the purge."""
    student = await session.get(User, student_id, with_for_update=True)
    if student is None or student.school_id != school_id or student.role.value != "student":
        raise StudentNotFound()
    # Read before anything is written: the lookup would save a half-made change.
    stopped_by_parent = student.deactivated_at is not None and await session.scalar(
        select(ConsentRecord.id)
        .where(
            ConsentRecord.subject_user_id == student.id,
            ConsentRecord.status == ConsentStatus.WITHDRAWN,
            ConsentRecord.last_changed_at == student.deactivated_at,
        )
        .limit(1)
    )
    now = datetime.now(UTC)
    if student.purpose_ended_at is None:
        student.purpose_ended_at = now
    student.status = "deactivated"
    # Where a parent's withdrawal had already stopped the child, the school's
    # own decision is a later one, so the parent cannot undo it.
    student.deactivated_at = (
        now if stopped_by_parent else student.deactivated_at or student.purpose_ended_at
    )
    await session.flush()
    await session.refresh(student)
    result = RetentionCessation(
        student_id=student.id,
        purpose_ended_at=student.purpose_ended_at,
        purge_due_at=student.retention_due_at,
        purged_at=student.retention_purged_at,
    )
    await session.commit()
    return result


async def list_purge_receipts(
    session: AsyncSession, school_id: UUID, *, limit: int, before: datetime | None
) -> list[LearnerPurgeReceipt]:
    query = select(LearnerPurgeReceipt).where(LearnerPurgeReceipt.school_id == school_id)
    if before is not None:
        query = query.where(LearnerPurgeReceipt.created_at < before)
    rows = await session.scalars(query.order_by(LearnerPurgeReceipt.created_at.desc()).limit(limit))
    return list(rows)
