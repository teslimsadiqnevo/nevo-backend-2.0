"""Persistence for age-check reconciliation: school recheck, parent reconfirm."""

from __future__ import annotations

from datetime import date, datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.consent.age_assurance import (
    apply_check,
    capture_band,
    notify_linked_parents,
    notify_unresolved_recheck,
)
from nevo.db.models.account import User
from nevo.db.models.consent import ParentLink
from nevo.db.models.consent_assurance import AgeCheck, AgeCheckEdit
from nevo.domain.consent.vocabulary import AgeCheckState


async def list_for_school(
    session: AsyncSession, school_id: UUID, state: AgeCheckState | None = None
) -> list[AgeCheck]:
    query = select(AgeCheck).where(AgeCheck.school_id == school_id)
    if state is not None:
        query = query.where(AgeCheck.state == state)
    return list(await session.scalars(query.order_by(AgeCheck.created_at.desc())))


async def parent_name_for(session: AsyncSession, student_id: UUID, school_id: UUID) -> str | None:
    return await session.scalar(
        select(ParentLink.parent_name)
        .where(ParentLink.student_id == student_id, ParentLink.school_id == school_id)
        .order_by(ParentLink.created_at)
        .limit(1)
    )


async def student_by_id(session: AsyncSession, student_id: UUID) -> User | None:
    return await session.get(User, student_id)


async def user_by_id(session: AsyncSession, user_id: UUID) -> User | None:
    return await session.get(User, user_id)


async def load_check_and_student(
    session: AsyncSession, check_id: UUID
) -> tuple[AgeCheck, User] | None:
    student_id = await session.scalar(select(AgeCheck.student_id).where(AgeCheck.id == check_id))
    if student_id is None:
        return None
    student = await session.get(User, student_id, with_for_update=True)
    check = await session.get(AgeCheck, check_id, with_for_update=True)
    if student is None or check is None:
        return None
    return check, student


async def check_by_id(session: AsyncSession, check_id: UUID) -> AgeCheck | None:
    return await session.get(AgeCheck, check_id)


async def history_for(session: AsyncSession, age_check_id: UUID) -> list[AgeCheckEdit]:
    return list(
        await session.scalars(
            select(AgeCheckEdit)
            .where(AgeCheckEdit.age_check_id == age_check_id)
            .order_by(AgeCheckEdit.changed_at, AgeCheckEdit.id)
        )
    )


async def checks_for_parent(session: AsyncSession, parent_id: UUID) -> list[AgeCheck]:
    return list(
        await session.scalars(
            select(AgeCheck)
            .join(ParentLink, ParentLink.student_id == AgeCheck.student_id)
            .where(ParentLink.parent_id == parent_id)
            .distinct()
        )
    )


async def parent_link_id(session: AsyncSession, student_id: UUID, parent_id: UUID) -> UUID | None:
    return await session.scalar(
        select(ParentLink.id).where(
            ParentLink.student_id == student_id, ParentLink.parent_id == parent_id
        )
    )


async def record_school_recheck(
    session: AsyncSession,
    check: AgeCheck,
    student: User,
    *,
    actor_id: UUID,
    actor_name: str,
    date_of_birth: date,
    now: datetime,
) -> None:
    session.add(
        AgeCheckEdit(
            age_check_id=check.id,
            student_id=check.student_id,
            actor_user_id=actor_id,
            actor_name=actor_name,
            previous_school_date_of_birth=check.school_date_of_birth,
            new_school_date_of_birth=date_of_birth,
            changed_at=now,
        )
    )
    check.school_date_of_birth = date_of_birth
    check.school_rechecked_at, check.school_rechecked_by = now, actor_id
    check.parent_reconfirmed_at = check.parent_reconfirmed_by = None
    await capture_band(session, check, now.date())
    await apply_check(session, check, student, now)
    if check.blocks_access:
        await notify_linked_parents(session, check, now)


async def record_parent_reconfirmation(
    session: AsyncSession,
    check: AgeCheck,
    student: User,
    *,
    parent_id: UUID,
    date_of_birth: date,
    now: datetime,
) -> None:
    check.parent_date_of_birth = date_of_birth
    check.parent_reconfirmed_at, check.parent_reconfirmed_by = now, parent_id
    await apply_check(session, check, student, now, parent_actor=parent_id)
    if check.blocks_access:
        await notify_unresolved_recheck(session, check, now)
