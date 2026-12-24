"""Bounded school-entered results, corrections, and explicitly current comparisons."""

from collections import Counter
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.db.models.account import School, StudentClassEnrollment, User
from nevo.db.models.frontend_support import Concept
from nevo.db.models.mastery import StudentConceptLevelMastery
from nevo.db.models.school_results import (
    SchoolAssessment,
    SchoolAssessmentResult,
    SchoolAssessmentResultRevision,
)
from nevo.mastery import read
from nevo.transformation_metrics.service import REPORTING_FLOOR, WITHHELD_LABEL


@dataclass(frozen=True)
class AssessmentDefinition:
    client_assessment_id: UUID
    class_id: UUID
    title: str
    academic_period: str
    subject: str
    scale: str
    max_mark: Decimal
    period_start: date
    period_end: date
    assessed_on: date
    provenance: str
    concept_ids: list[UUID]


@dataclass(frozen=True)
class ResultInput:
    student_id: UUID
    status: str
    mark: Decimal | None
    expected_revision: int | None


def definition_json(row: SchoolAssessment) -> dict[str, object]:
    return {
        "id": str(row.id),
        "classId": str(row.class_id),
        "title": row.title,
        "academicPeriod": row.academic_period,
        "subject": row.subject,
        "scale": row.scale,
        "maxMark": str(row.max_mark),
        "periodStart": row.period_start.isoformat(),
        "periodEnd": row.period_end.isoformat(),
        "assessedOn": row.assessed_on.isoformat(),
        "provenance": row.provenance,
        "conceptIds": row.concept_ids,
        "createdAt": row.created_at.isoformat(),
        "cohortBasis": "current_enrollment_at_entry",
    }


def _result_value(status: str, mark: Decimal | None) -> dict[str, object]:
    return {"status": status, "mark": format(mark, ".3f") if mark is not None else None}


def result_json(row: SchoolAssessmentResult) -> dict[str, object]:
    return {
        "studentId": str(row.student_id),
        **_result_value(row.status, row.mark),
        "revision": row.revision,
        "updatedAt": row.updated_at.isoformat(),
    }


async def create_assessment(
    session: AsyncSession, actor: User, definition: AssessmentDefinition
) -> SchoolAssessment:
    existing = await session.scalar(
        select(SchoolAssessment).where(
            SchoolAssessment.school_id == actor.school_id,
            SchoolAssessment.client_assessment_id == definition.client_assessment_id,
        )
    )
    values = {
        key: getattr(definition, key)
        for key in AssessmentDefinition.__dataclass_fields__
        if key != "concept_ids"
    }
    values["concept_ids"] = sorted(str(value) for value in definition.concept_ids)
    if existing is not None:
        if any(getattr(existing, key) != value for key, value in values.items()):
            raise HTTPException(409, detail={"code": "assessment_reference_reused"})
        return existing
    if definition.concept_ids:
        concepts = list(
            await session.scalars(
                select(Concept).where(
                    Concept.id.in_(definition.concept_ids), Concept.school_id == actor.school_id
                )
            )
        )
        if len(concepts) != len(definition.concept_ids) or any(
            " ".join((concept.subject or "").split()).casefold() != definition.subject.casefold()
            for concept in concepts
        ):
            raise HTTPException(
                422, detail={"code": "assessment_concepts_must_match_school_subject"}
            )
    created_id = await session.scalar(
        insert(SchoolAssessment)
        .values(school_id=actor.school_id, created_by_user_id=actor.id, **values)
        .on_conflict_do_nothing(index_elements=["school_id", "client_assessment_id"])
        .returning(SchoolAssessment.id)
    )
    row = (
        await session.get(SchoolAssessment, created_id)
        if created_id is not None
        else await session.scalar(
            select(SchoolAssessment).where(
                SchoolAssessment.school_id == actor.school_id,
                SchoolAssessment.client_assessment_id == definition.client_assessment_id,
            )
        )
    )
    if row is None or any(getattr(row, key) != value for key, value in values.items()):
        raise HTTPException(409, detail={"code": "assessment_reference_reused"})
    return row


async def write_results(
    session: AsyncSession,
    actor: User,
    assessment_id: UUID,
    results: list[ResultInput],
    reason: str | None,
) -> list[SchoolAssessmentResult]:
    # Serialises imports/corrections for this assessment. Validation completes
    # before any row changes, and the caller commits the entire batch once.
    assessment = await session.get(SchoolAssessment, assessment_id, with_for_update=True)
    if assessment is None or assessment.school_id != actor.school_id:
        raise HTTPException(404, detail={"code": "assessment_not_found"})
    ids = [value.student_id for value in results]
    if len(set(ids)) != len(ids):
        raise HTTPException(422, detail={"code": "duplicate_result_student"})
    current = {
        row.student_id: row
        for row in await session.scalars(
            select(SchoolAssessmentResult).where(
                SchoolAssessmentResult.assessment_id == assessment_id,
                SchoolAssessmentResult.student_id.in_(ids),
            )
        )
    }
    school_students = set(
        await session.scalars(
            select(User.id).where(
                User.id.in_(ids),
                User.school_id == actor.school_id,
                User.role == "student",
                User.account_type == "school",
            )
        )
    )
    # Existing results establish the recorded assessment cohort even after a
    # pupil changes class. New entries still require current enrollment; no
    # historical cohort is guessed for an unrecorded pupil.
    newly_entered = set(ids) - set(current)
    enrolled = set(
        await session.scalars(
            select(User.id)
            .join(StudentClassEnrollment, StudentClassEnrollment.student_id == User.id)
            .where(
                User.id.in_(newly_entered),
                User.school_id == actor.school_id,
                User.role == "student",
                User.account_type == "school",
                StudentClassEnrollment.class_id == assessment.class_id,
            )
        )
    )
    if school_students != set(ids) or enrolled != newly_entered:
        raise HTTPException(422, detail={"code": "results_require_enrolled_school_students"})
    for item in results:
        if (item.status == "scored") != (item.mark is not None) or (
            item.mark is not None
            and (not item.mark.is_finite() or not 0 <= item.mark <= assessment.max_mark)
        ):
            raise HTTPException(422, detail={"code": "assessment_mark_out_of_range"})
        row = current.get(item.student_id)
        if row is not None and (row.status, row.mark) != (item.status, item.mark):
            if item.expected_revision != row.revision:
                raise HTTPException(409, detail={"code": "result_revision_conflict"})
            if not reason:
                raise HTTPException(422, detail={"code": "result_correction_reason_required"})
        elif row is None and item.expected_revision not in {None, 0}:
            raise HTTPException(409, detail={"code": "result_revision_conflict"})
    returned = []
    for item in results:
        row = current.get(item.student_id)
        if row is not None and (row.status, row.mark) == (item.status, item.mark):
            returned.append(row)
            continue
        previous = _result_value(row.status, row.mark) if row is not None else None
        if row is None:
            row = SchoolAssessmentResult(
                assessment_id=assessment_id,
                student_id=item.student_id,
                status=item.status,
                mark=item.mark,
                revision=1,
                updated_by_user_id=actor.id,
            )
            session.add(row)
        else:
            row.status, row.mark = item.status, item.mark
            row.revision += 1
            row.updated_by_user_id = actor.id
            row.updated_at = datetime.now(UTC)
        await session.flush()
        session.add(
            SchoolAssessmentResultRevision(
                result_id=row.id,
                assessment_id=assessment_id,
                student_id=item.student_id,
                actor_user_id=actor.id,
                revision=row.revision,
                previous=previous,
                current=_result_value(item.status, item.mark),
                reason=reason or "Initial school result entry",
            )
        )
        returned.append(row)
    await session.flush()
    return returned


async def read_results(
    session: AsyncSession, assessment: SchoolAssessment, *, limit: int, offset: int
) -> dict[str, object]:
    rows = list(
        await session.scalars(
            select(SchoolAssessmentResult)
            .where(SchoolAssessmentResult.assessment_id == assessment.id)
            .order_by(SchoolAssessmentResult.student_id)
            .offset(offset)
            .limit(limit + 1)
        )
    )
    has_more, rows = len(rows) > limit, rows[:limit]
    concepts = [UUID(value) for value in assessment.concept_ids]
    mastery = (
        await read.read_learners(
            session,
            [row.student_id for row in rows],
            concepts=(Concept.school_id == assessment.school_id) & Concept.id.in_(concepts),
        )
        if concepts
        else {}
    )
    return {
        "assessment": definition_json(assessment),
        "results": [
            {
                **result_json(row),
                "mastery": [
                    {
                        "conceptId": str(value.concept_id),
                        "levels": {str(key): str(state) for key, state in value.levels.items()},
                    }
                    for value in mastery.get(row.student_id, [])
                ],
            }
            for row in rows
        ],
        "hasMore": has_more,
        "nextOffset": offset + limit if has_more else None,
        "comparisonBasis": "current_mastery_not_assessment_date",
        "masteryReadAt": datetime.now(UTC).isoformat(),
        "unenteredResults": "Unknown; absent/missing must be recorded explicitly.",
    }


async def build_school_results_report(
    session: AsyncSession,
    *,
    since: datetime,
    until: datetime,
    school_id: UUID | None = None,
    class_id: UUID | None = None,
) -> dict[str, object]:
    query = (
        select(SchoolAssessment)
        .join(School, School.id == SchoolAssessment.school_id)
        .where(
            SchoolAssessment.assessed_on >= since.astimezone(UTC).date(),
            SchoolAssessment.assessed_on < until.astimezone(UTC).date(),
            School.synthetic.is_(False),
        )
    )
    if school_id is not None:
        query = query.where(SchoolAssessment.school_id == school_id)
    if class_id is not None:
        query = query.where(SchoolAssessment.class_id == class_id)
    assessments = list(
        await session.scalars(
            query.order_by(SchoolAssessment.assessed_on, SchoolAssessment.id).limit(201)
        )
    )
    coverage: dict[str, object] = {
        "dateBasis": "assessment_date_UTC_calendar_boundaries",
        "currentMasteryOnly": True,
        "externalResultsOnly": True,
        "unenteredMarks": "unknown",
        "schoolOnly": True,
    }
    if len(assessments) > 200:
        return {
            "state": "unavailable",
            "reason": "Narrow the period/school/class filters; more than 200 assessments match.",
            "assessments": [],
            "coverage": coverage,
        }
    result: list[dict[str, object]] = []
    for assessment in assessments:
        rows = list(
            await session.scalars(
                select(SchoolAssessmentResult)
                .join(User, User.id == SchoolAssessmentResult.student_id)
                .where(
                    SchoolAssessmentResult.assessment_id == assessment.id,
                    User.synthetic.is_(False),
                    User.school_id == assessment.school_id,
                    User.account_type == "school",
                )
                .limit(10001)
            )
        )
        if len(rows) > 10000:
            return {
                "state": "unavailable",
                "reason": "An assessment exceeds the bounded reporting size.",
                "assessments": [],
                "coverage": coverage,
            }
        status_counts = Counter(row.status for row in rows)
        if len(rows) < REPORTING_FLOOR or any(
            0 < count < REPORTING_FLOOR for count in status_counts.values()
        ):
            # Withhold the complete partition, including totals/means, so a
            # visible total cannot be subtracted to recover a small cell.
            result.append({"suppressed": True, "withheldLabel": WITHHELD_LABEL})
            continue
        scored = [row for row in rows if row.status == "scored" and row.mark is not None]
        marks = [row.mark for row in scored if row.mark is not None]
        mean = sum(marks, Decimal(0)) / len(marks) if len(marks) >= REPORTING_FLOOR else None
        mapped = [UUID(value) for value in assessment.concept_ids]
        level_rows = (
            list(
                await session.scalars(
                    select(StudentConceptLevelMastery)
                    .join(Concept, Concept.id == StudentConceptLevelMastery.concept_id)
                    .where(
                        StudentConceptLevelMastery.student_id.in_(
                            [row.student_id for row in scored]
                        ),
                        StudentConceptLevelMastery.concept_id.in_(mapped),
                        Concept.school_id == assessment.school_id,
                    )
                )
            )
            if mapped
            else []
        )
        comparisons: list[dict[str, object]] = []
        for concept_id in mapped:
            relevant = [row for row in level_rows if row.concept_id == concept_id]
            observed = {row.student_id for row in relevant if read.level_state(row) is not None}
            if len(observed) < REPORTING_FLOOR:
                comparisons.append({"suppressed": True, "withheldLabel": WITHHELD_LABEL})
                continue
            levels: dict[str, dict[str, int]] = {}
            for engine_level in ("knowledge", "application", "analysis"):
                counts = Counter(
                    read.level_state(row) for row in relevant if row.mastery_level == engine_level
                )
                levels[read.level_from_engine(engine_level)] = {
                    "reached": counts["reached"],
                    "working": counts["working"],
                    "not": counts["not"],
                    "no_evidence": len(scored)
                    - counts["reached"]
                    - counts["working"]
                    - counts["not"],
                }
            if any(
                0 < count < REPORTING_FLOOR
                for partition in levels.values()
                for count in partition.values()
            ):
                comparisons.append({"suppressed": True, "withheldLabel": WITHHELD_LABEL})
                continue
            comparisons.append(
                {
                    "conceptId": str(concept_id),
                    "suppressed": False,
                    "learnerCount": len(scored),
                    "learnersWithEvidence": len(observed),
                    "levels": levels,
                }
            )
        result.append(
            {
                "assessmentId": str(assessment.id),
                "title": assessment.title,
                "subject": assessment.subject,
                "academicPeriod": assessment.academic_period,
                "assessedOn": assessment.assessed_on.isoformat(),
                "maxMark": str(assessment.max_mark),
                "scale": assessment.scale,
                "suppressed": False,
                "learnerCount": len(rows),
                "statusCounts": dict(status_counts),
                "scoredMeanMark": float(mean) if mean is not None else None,
                "scoredMeanPercent": float(mean / assessment.max_mark * 100)
                if mean is not None
                else None,
                "comparison": {
                    "basis": "current_mastery_not_assessment_date",
                    "mappedConceptCount": len(mapped),
                    "concepts": comparisons,
                },
            }
        )
    return {
        "state": "available",
        "route": "school",
        "assessments": result,
        "coverage": coverage,
        "limitations": [
            "School marks are external evidence; they are never inferred from Nevo checks.",
            "Mastery is the current snapshot, not reconstructed performance at the exam date.",
            "Unentered marks and unobserved mastery are unknown; "
            "comparisons do not prove causation.",
            "Means stay within each assessment's scale; different assessments are not pooled.",
            "Small nonzero status/state cells withhold their whole partition and its totals.",
            "Initial result entry requires current class enrollment; existing results "
            "remain correctable after a same-school class move.",
        ],
    }
