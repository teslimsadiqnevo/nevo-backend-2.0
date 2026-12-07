"""Curriculum-concept mapping and readiness checks for a school's content.

Moved out of `nevo.api.learning_readiness` verbatim (logic unchanged).
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.db.models.content import Lesson, LessonSegment
from nevo.db.models.frontend_support import Concept


@dataclass
class CurriculumFindingRow:
    lesson_id: UUID
    segment_id: UUID
    code: str
    message: str


@dataclass
class CurriculumReadinessResult:
    concept_count: int
    concepts_with_prerequisites: int
    prerequisite_review_required: bool
    findings: list[CurriculumFindingRow]


async def curriculum_readiness(session: AsyncSession, school_id: UUID) -> CurriculumReadinessResult:
    concepts = list(await session.scalars(select(Concept).where(Concept.school_id == school_id)))
    valid = {str(row.id) for row in concepts}
    segments = list(
        await session.scalars(
            select(LessonSegment)
            .join(Lesson, Lesson.id == LessonSegment.lesson_id)
            .where(Lesson.school_id == school_id)
            .order_by(LessonSegment.lesson_id, LessonSegment.sequence_order)
        )
    )
    findings: list[CurriculumFindingRow] = []
    gaps: dict[UUID, int] = {}
    for segment in segments:
        checkpoints = segment.comprehension_checkpoints or []
        calculation = segment.calculation_variant or {}
        assessed = [*checkpoints, *([calculation] if calculation else [])]
        for question in assessed:
            key = str(question.get("conceptId") or segment.concept_id or "")
            if key not in valid:
                findings.append(
                    CurriculumFindingRow(
                        lesson_id=segment.lesson_id,
                        segment_id=segment.id,
                        code="assessed_concept_missing" if not key else "concept_not_in_school",
                        message=(
                            "Link this assessed activity to a concept in this school's curriculum."
                        ),
                    )
                )
        gaps[segment.lesson_id] = 0 if assessed else gaps.get(segment.lesson_id, 0) + 1
        if gaps[segment.lesson_id] == 3:
            findings.append(
                CurriculumFindingRow(
                    lesson_id=segment.lesson_id,
                    segment_id=segment.id,
                    code="check_coverage_gap",
                    message=(
                        "This lesson has three consecutive sections without "
                        "an authored comprehension check."
                    ),
                )
            )
    linked = sum(bool(row.prerequisite_ids) for row in concepts)
    return CurriculumReadinessResult(
        concept_count=len(concepts),
        concepts_with_prerequisites=linked,
        prerequisite_review_required=bool(concepts) and linked == 0,
        findings=findings,
    )


async def map_segment_concept(
    session: AsyncSession, school_id: UUID, segment_id: UUID, concept_id: UUID
) -> None:
    segment = await session.get(LessonSegment, segment_id, with_for_update=True)
    lesson = await session.get(Lesson, segment.lesson_id) if segment else None
    concept = await session.get(Concept, concept_id)
    if (
        not lesson
        or lesson.school_id != school_id
        or not concept
        or concept.school_id != school_id
    ):
        raise HTTPException(404, detail="Segment or concept not found")
    segment.concept_id = concept.id
    segment.comprehension_checkpoints = [
        {**question, "conceptId": question.get("conceptId") or str(concept.id)}
        for question in segment.comprehension_checkpoints or []
    ]
    if segment.calculation_variant:
        segment.calculation_variant = {
            **segment.calculation_variant,
            "conceptId": segment.calculation_variant.get("conceptId") or str(concept.id),
        }
    await session.commit()


async def set_curriculum(
    session: AsyncSession,
    school_id: UUID,
    concept_id: UUID,
    *,
    curriculum_position: float,
    prerequisite_ids: list[UUID],
) -> Concept:
    concepts = {
        row.id: row
        for row in await session.scalars(
            select(Concept).where(Concept.school_id == school_id).with_for_update()
        )
    }
    concept = concepts.get(concept_id)
    if concept is None or any(value not in concepts for value in prerequisite_ids):
        raise HTTPException(404, detail="Concept not found")
    graph = {
        key: [UUID(value) for value in row.prerequisite_ids or []] for key, row in concepts.items()
    }
    graph[concept_id] = prerequisite_ids

    checked = set()

    def visit(key, path):
        if key in path:
            raise HTTPException(
                422,
                detail={"code": "curriculum_cycle", "message": "An idea cannot depend on itself."},
            )
        if key in checked:
            return
        for parent in graph.get(key, []):
            visit(parent, path | {key})
        checked.add(key)

    visit(concept_id, set())
    concept.curriculum_position = curriculum_position
    concept.prerequisite_ids = list(dict.fromkeys(str(value) for value in prerequisite_ids))
    await session.commit()
    return concept


async def read_curriculum(session: AsyncSession, school_id: UUID, concept_id: UUID) -> Concept:
    concept = await session.get(Concept, concept_id)
    if concept is None or concept.school_id != school_id:
        raise HTTPException(404, detail="Concept not found")
    return concept
