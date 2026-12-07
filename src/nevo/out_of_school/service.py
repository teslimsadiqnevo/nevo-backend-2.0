"""A learner may report outside work without creating fabricated mastery evidence."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from nevo.db.models.out_of_school import OutOfSchoolLearning
from nevo.out_of_school import repositories
from nevo.out_of_school.errors import ConceptNotFound, OutsideWorkEventConflict


async def report_outside_work(
    session: AsyncSession,
    *,
    student_id: UUID,
    school_id: UUID,
    concept_id: UUID,
    activity_kind: str,
    client_event_id: UUID | None,
) -> OutOfSchoolLearning:
    concept = await repositories.concept_by_id(session, concept_id)
    if concept is None or concept.school_id != school_id:
        raise ConceptNotFound
    if client_event_id:
        existing = await repositories.by_client_event_id(session, client_event_id)
        if existing is not None:
            if (
                existing.student_id != student_id
                or existing.concept_id != concept.id
                or existing.activity_kind != activity_kind
            ):
                raise OutsideWorkEventConflict
            return existing
    return await repositories.record(
        session,
        student_id=student_id,
        concept_id=concept.id,
        activity_kind=activity_kind,
        client_event_id=client_event_id,
    )
