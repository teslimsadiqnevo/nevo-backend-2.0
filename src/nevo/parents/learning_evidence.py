"""A child's learning evidence, as a parent reads it: strengthened concepts,
scheduled returns and outside work reported, plus when the parent last saw it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.content_parsing.concept_names import readable_concept_name
from nevo.db.models.consent import ParentLink
from nevo.db.models.frontend_support import Concept
from nevo.db.models.mastery import StudentConceptLevelMastery, StudentConceptScheduling
from nevo.db.models.out_of_school import OutOfSchoolLearning


@dataclass(frozen=True)
class StrengthenedConceptRow:
    concept_id: UUID
    concept_name: str
    recorded_at: datetime


@dataclass(frozen=True)
class ScheduledReturnRow:
    concept_id: UUID
    concept_name: str
    due_at: datetime


@dataclass(frozen=True)
class OutsideWorkRow:
    concept_id: UUID
    concept_name: str
    activity_kind: str
    recorded_at: datetime


@dataclass(frozen=True)
class LearningEvidence:
    last_viewed_at: datetime | None
    strengthened_concepts: list[StrengthenedConceptRow]
    scheduled_returns: list[ScheduledReturnRow]
    out_of_school_learning: list[OutsideWorkRow]


async def _last_viewed_at(
    session: AsyncSession, parent_id: UUID, student_id: UUID
) -> datetime | None:
    return await session.scalar(
        select(func.max(ParentLink.evidence_viewed_at)).where(
            ParentLink.parent_id == parent_id, ParentLink.student_id == student_id
        )
    )


async def _mark_viewed(session: AsyncSession, parent_id: UUID, student_id: UUID) -> None:
    # updated_at kept as it was: opening a screen is not a change to the
    # link, and updated_at is what the school's guardian list reads.
    await session.execute(
        update(ParentLink)
        .where(ParentLink.parent_id == parent_id, ParentLink.student_id == student_id)
        .values(evidence_viewed_at=datetime.now(UTC), updated_at=ParentLink.updated_at)
    )
    await session.commit()


async def learning_evidence_for(
    session: AsyncSession, *, parent_id: UUID, student_id: UUID, mark_viewed: bool
) -> LearningEvidence:
    last_viewed_at = await _last_viewed_at(session, parent_id, student_id)
    if mark_viewed:
        await _mark_viewed(session, parent_id, student_id)
    strengthened = (
        await session.execute(
            select(StudentConceptLevelMastery, Concept)
            .join(Concept, Concept.id == StudentConceptLevelMastery.concept_id)
            .where(
                StudentConceptLevelMastery.student_id == student_id,
                StudentConceptLevelMastery.strengthened_at.is_not(None),
            )
            .order_by(StudentConceptLevelMastery.strengthened_at.desc())
            .limit(100)
        )
    ).all()
    due = (
        await session.execute(
            select(StudentConceptScheduling, Concept)
            .join(Concept, Concept.id == StudentConceptScheduling.concept_id)
            .where(StudentConceptScheduling.student_id == student_id)
            .order_by(StudentConceptScheduling.next_review_due)
            .limit(100)
        )
    ).all()
    outside = (
        await session.execute(
            select(OutOfSchoolLearning, Concept)
            .join(Concept, Concept.id == OutOfSchoolLearning.concept_id)
            .where(OutOfSchoolLearning.student_id == student_id)
            .order_by(OutOfSchoolLearning.created_at.desc())
            .limit(100)
        )
    ).all()
    by_concept: dict[UUID, StrengthenedConceptRow] = {}
    for row, concept in strengthened:
        by_concept.setdefault(
            concept.id,
            StrengthenedConceptRow(
                concept_id=concept.id,
                concept_name=readable_concept_name(concept.name),
                recorded_at=row.strengthened_at,
            ),
        )
    return LearningEvidence(
        last_viewed_at=last_viewed_at,
        strengthened_concepts=list(by_concept.values()),
        scheduled_returns=[
            ScheduledReturnRow(
                concept_id=concept.id,
                concept_name=readable_concept_name(concept.name),
                due_at=row.next_review_due,
            )
            for row, concept in due
        ],
        out_of_school_learning=[
            OutsideWorkRow(
                concept_id=concept.id,
                concept_name=readable_concept_name(concept.name),
                activity_kind=row.activity_kind,
                recorded_at=row.created_at,
            )
            for row, concept in outside
        ],
    )
