"""Whether a school child's one permission to use Nevo is held.

Lydia, 28 December 2026: agreeing to a child using Nevo and agreeing to their
work being handled outside Nigeria are one permission. It is stored as two
records (LEARNING_PERMISSION), so no gate may read one of them alone. Every
gate asks here.
"""

from __future__ import annotations

from collections.abc import Iterable
from uuid import UUID

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute, aliased

from nevo.db.models.account import ConsentRecord
from nevo.domain.accounts.vocabulary import ConsentStatus, ConsentType
from nevo.domain.consent.vocabulary import LEARNING_PERMISSION, permission_status


def permission_held(learner_id: InstrumentedAttribute[UUID] | UUID) -> ColumnElement[bool]:
    """A condition: this learner's whole permission is confirmed."""

    record = aliased(ConsentRecord)
    confirmed = (
        select(func.count())
        .select_from(record)
        .where(
            record.subject_user_id == learner_id,
            record.consent_type.in_(LEARNING_PERMISSION),
            record.status == ConsentStatus.CONFIRMED,
        )
        .scalar_subquery()
    )
    return confirmed == len(LEARNING_PERMISSION)


async def permission_statuses(
    session: AsyncSession, learner_ids: Iterable[UUID]
) -> dict[UUID, ConsentStatus]:
    """Each learner's permission. One nobody has asked about reads not_sent."""

    ids = list(learner_ids)
    records: dict[UUID, dict[ConsentType, ConsentStatus]] = {learner: {} for learner in ids}
    if ids:
        for learner, kind, status in await session.execute(
            select(
                ConsentRecord.subject_user_id, ConsentRecord.consent_type, ConsentRecord.status
            ).where(
                ConsentRecord.subject_user_id.in_(ids),
                ConsentRecord.consent_type.in_(LEARNING_PERMISSION),
            )
        ):
            records[learner][kind] = status
    return {learner: permission_status(held) for learner, held in records.items()}


async def permission_status_of(session: AsyncSession, learner_id: UUID) -> ConsentStatus:
    return (await permission_statuses(session, [learner_id]))[learner_id]


async def may_withdraw_permission(
    session: AsyncSession, learner_id: UUID, parent_id: UUID | None
) -> bool:
    """Whether this guardian's link may withdraw the permission (S89).

    Its halves can have been given by two guardians, one before the permission
    covered handling outside Nigeria. Either may withdraw it: asking for both
    would leave nobody able to. Where no parent gave any of it, any may.
    """

    givers = set(
        await session.scalars(
            select(ConsentRecord.confirmed_by_parent_id).where(
                ConsentRecord.subject_user_id == learner_id,
                ConsentRecord.consent_type.in_(LEARNING_PERMISSION),
                ConsentRecord.status == ConsentStatus.CONFIRMED,
            )
        )
    ) - {None}
    return not givers or parent_id in givers
