from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.db.models.frontend_support import Concept
from nevo.db.models.out_of_school import OutOfSchoolLearning


async def concept_by_id(session: AsyncSession, concept_id: UUID) -> Concept | None:
    return await session.get(Concept, concept_id)


async def by_client_event_id(
    session: AsyncSession, client_event_id: UUID
) -> OutOfSchoolLearning | None:
    return await session.scalar(
        select(OutOfSchoolLearning).where(
            OutOfSchoolLearning.client_event_id == client_event_id,
        )
    )


async def record(
    session: AsyncSession,
    *,
    student_id: UUID,
    concept_id: UUID,
    activity_kind: str,
    client_event_id: UUID | None,
) -> OutOfSchoolLearning:
    row = OutOfSchoolLearning(
        student_id=student_id,
        concept_id=concept_id,
        activity_kind=activity_kind,
        client_event_id=client_event_id,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return row
