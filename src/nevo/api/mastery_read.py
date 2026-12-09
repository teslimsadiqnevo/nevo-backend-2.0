"""The mastery read for school staff: per learner, per class, and per year group.

S21, section 7 of the engine specification. The data is nevo.mastery.read;
this is two of its three views. The third, a learner's own, is GET /me/mastery.

Teacher and admin, per learner: all three level states for each concept, as
drawn in the By Level design, with reading beside them and never as a level.

Class teacher, per class (S29): the same per-learner read for every pupil in
one class at once, in a fixed number of queries, with the class's own state
per level per concept beside them (S60). Only a teacher assigned to the
class may read it.

Reports, per year group on a concept: how many learners stand at each level,
under the same floor as every other year-group figure. Below it the counts
are withheld and say so, rather than reading as zeros, and the learner count
and the floor are left out as well (S37).

No probability, score or percentage is returned by either.
"""

from __future__ import annotations

import re
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, status
from pydantic import Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.api.auth import PrincipalDependency
from nevo.api.dependencies import DatabaseSession
from nevo.api.product_common import require_school_actor, require_student_access
from nevo.api.response_models import CamelResponse
from nevo.content_parsing.concept_names import readable_concept_name
from nevo.db.models.account import Class, StudentClassEnrollment, User
from nevo.db.models.frontend_support import Concept
from nevo.db.models.mastery import StudentConceptLevelMastery
from nevo.db.models.teacher_assignment import TeacherClassAssignment
from nevo.mastery import read
from nevo.transformation_metrics.service import REPORTING_FLOOR, WITHHELD_LABEL

router = APIRouter(prefix="/api/v1", tags=["mastery"])

STAFF_ROLES = {"teacher", "senco_admin", "other_admin"}

Level = Literal["knowing_and_understanding", "application", "analysis_and_evaluation"]
LevelState = Literal["reached", "working", "not"]
ReadingState = Literal["at", "support", "none"]


class ConceptMasteryRead(CamelResponse):
    concept_id: UUID
    concept_name: str
    #: One entry per level something was observed at. A level with no entry
    #: has nothing observed, which is not the same as `not`.
    levels: dict[Level, LevelState]
    #: Beside the levels, never one of them. Omitted when nothing is observed.
    reading: ReadingState | None = None


class LearnerMasteryRead(CamelResponse):
    student_id: UUID
    concepts: list[ConceptMasteryRead]


class ClassLearnerMasteryRead(CamelResponse):
    student_id: UUID
    first_name: str | None = None
    last_name: str | None = None
    concepts: list[ConceptMasteryRead]


class ClassMasteryRead(CamelResponse):
    class_id: UUID
    #: The class's own state per level per concept, decided by the engine
    #: (S60, L113), in the same shape as a pupil's so one component draws
    #: both. A concept appears when any pupil has evidence on it; a level
    #: appears when any pupil was observed at it. See nevo.mastery.read for
    #: the rule.
    concepts: list[ConceptMasteryRead] = Field(default_factory=list)
    #: Every pupil enrolled in the class, evidence or not.
    students: list[ClassLearnerMasteryRead]


class CohortMasteryRead(CamelResponse):
    year_group: str
    concept_id: UUID
    concept_name: str
    #: Learners in the year group with any evidence on the concept. Omitted
    #: when suppressed: the number under the floor is what is withheld (S37).
    learner_count: int | None = None
    #: The floor the counts are held to. Omitted when suppressed too, so a
    #: withheld answer carries nothing to work the number back out from.
    reporting_floor: int | None = None
    suppressed: bool
    #: Each learner once, at the highest level reached in order. Null when
    #: suppressed.
    at_level: dict[Level, int] | None = None
    #: Learners with evidence and no level reached yet. Null when suppressed.
    not_yet: int | None = None
    withheld_label: str | None = None


def concept_read(item: read.ConceptRead) -> ConceptMasteryRead:
    return ConceptMasteryRead(
        concept_id=item.concept_id,
        concept_name=item.concept_name,
        levels=dict(item.levels),
        reading=item.reading,
    )


@router.get(
    "/students/{student_id}/mastery",
    response_model=LearnerMasteryRead,
    response_model_exclude_none=True,
)
async def learner_mastery(
    student_id: UUID, principal: PrincipalDependency, session: DatabaseSession
) -> LearnerMasteryRead:
    """Every concept a learner has evidence on, a state per level."""

    if principal.role not in STAFF_ROLES:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail={"code": "staff_role_required"})
    actor = await require_student_access(session, principal, student_id)
    learner = await session.get(User, student_id)
    if learner is None or learner.school_id != actor.school_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Student not found")
    items = await read.read_learner(
        session, student_id, concepts=Concept.school_id == actor.school_id
    )
    return LearnerMasteryRead(student_id=student_id, concepts=[concept_read(i) for i in items])


@router.get(
    "/classes/{class_id}/mastery",
    response_model=ClassMasteryRead,
    response_model_exclude_none=True,
)
async def class_mastery(
    class_id: UUID, principal: PrincipalDependency, session: DatabaseSession
) -> ClassMasteryRead:
    """Every pupil in a class, each concept they have evidence on, a state per level."""

    if principal.role != "teacher":
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail={"code": "class_teacher_required"})
    actor = await require_school_actor(session, principal)
    school_class = await session.get(Class, class_id)
    if school_class is None or school_class.school_id != actor.school_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Class not found")
    assigned = await session.scalar(
        select(TeacherClassAssignment.id)
        .where(
            TeacherClassAssignment.class_id == class_id,
            TeacherClassAssignment.teacher_id == actor.id,
            TeacherClassAssignment.removed_at.is_(None),
        )
        .limit(1)
    )
    if assigned is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail={"code": "class_not_assigned"})
    pupils = list(
        await session.scalars(
            select(User)
            .join(StudentClassEnrollment, StudentClassEnrollment.student_id == User.id)
            .where(
                StudentClassEnrollment.class_id == class_id,
                User.school_id == actor.school_id,
            )
            .order_by(User.last_name, User.first_name, User.id)
        )
    )
    reads = await read.read_learners(
        session, [pupil.id for pupil in pupils], concepts=Concept.school_id == actor.school_id
    )
    return ClassMasteryRead(
        class_id=class_id,
        concepts=[concept_read(item) for item in read.class_concepts(reads)],
        students=[
            ClassLearnerMasteryRead(
                student_id=pupil.id,
                first_name=pupil.first_name,
                last_name=pupil.last_name,
                concepts=[concept_read(item) for item in reads[pupil.id]],
            )
            for pupil in pupils
        ],
    )


@router.get(
    "/reports/year-groups/{year_group}/concepts/{concept_id}/mastery",
    response_model=CohortMasteryRead,
    response_model_exclude_none=True,
)
async def year_group_concept_mastery(
    year_group: str,
    concept_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> CohortMasteryRead:
    """How many learners in a year group stand at each level on one concept.

    The year group is the label a school wrote on its classes, matched as
    the other year-group reports match it: trimmed, any case.
    """

    actor = await require_school_actor(session, principal)
    label = " ".join(year_group.split())
    concept = await session.get(Concept, concept_id)
    if not label or concept is None or concept.school_id != actor.school_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Not found")
    learners = list(
        await session.scalars(
            select(StudentClassEnrollment.student_id)
            .join(Class, Class.id == StudentClassEnrollment.class_id)
            .where(
                Class.school_id == actor.school_id,
                Class.archived_at.is_(None),
                func.lower(func.btrim(Class.year_group)) == label.casefold(),
            )
            .distinct()
        )
    )
    counts = await read.cohort_counts(session, learners, concept_id)
    name = readable_concept_name(concept.name)
    if counts.learner_count < REPORTING_FLOOR:
        return CohortMasteryRead(
            year_group=label,
            concept_id=concept_id,
            concept_name=name,
            suppressed=True,
            withheld_label=WITHHELD_LABEL,
        )
    return CohortMasteryRead(
        year_group=label,
        concept_id=concept_id,
        concept_name=name,
        learner_count=counts.learner_count,
        reporting_floor=REPORTING_FLOOR,
        suppressed=False,
        at_level=dict(counts.at_level),
        not_yet=counts.not_yet,
    )


# D09d, Year Group Counts (S122). The shape agreed in
# docs/plans/year_group_counts_shape.md, with Lydia's answers of 8 Dec.


class YearGroupLevelCounts(CamelResponse):
    knowing_and_understanding: int
    application: int
    analysis_and_evaluation: int
    #: Children with data and no level reached yet ("Not yet at any level").
    not_yet: int
    #: Children for whom reading is likely in the way.
    reading: int


class YearGroupCountsRow(CamelResponse):
    year_group: str
    suppressed: bool
    #: Absent on a withheld row: no number under the floor leaves (S37).
    counts: YearGroupLevelCounts | None = None
    #: The words drawn in a withheld row's cells.
    withheld_label: str | None = None


class ConceptYearGroupsRead(CamelResponse):
    concept_id: UUID
    concept_name: str
    #: Every year group on the school's active classes, in natural order.
    #: Empty when no child in any of them has data on the concept: the
    #: screen's empty state, not a column of withheld rows.
    rows: list[YearGroupCountsRow]


class ReportConcept(CamelResponse):
    concept_id: UUID
    concept_name: str


class ReportConceptsRead(CamelResponse):
    #: Concepts at least one child in a year group has data on, by name.
    concepts: list[ReportConcept]


def _label(value: str) -> str:
    return " ".join(value.split())


def _natural(label: str) -> list[tuple[int, int | str]]:
    """JSS 2 before JSS 10, and Primary before SS only by the letters."""

    return [
        (0, int(part)) if part.isdigit() else (1, part)
        for part in re.split(r"(\d+)", label.casefold())
        if part
    ]


async def _year_groups(session: AsyncSession, school_id: UUID) -> dict[str, tuple[str, set[UUID]]]:
    """casefolded label -> (label as first written, its learners)."""

    rows = (
        await session.execute(
            select(Class.year_group, User.id)
            .outerjoin(StudentClassEnrollment, StudentClassEnrollment.class_id == Class.id)
            .outerjoin(
                User,
                (User.id == StudentClassEnrollment.student_id) & (User.school_id == school_id),
            )
            .where(
                Class.school_id == school_id,
                Class.archived_at.is_(None),
                Class.year_group.is_not(None),
            )
        )
    ).all()
    groups: dict[str, tuple[str, set[UUID]]] = {}
    for raw, learner in rows:
        label = _label(raw or "")
        if label:
            group = groups.setdefault(label.casefold(), (label, set()))[1]
            if learner is not None:
                group.add(learner)
    return groups


@router.get(
    "/reports/concepts",
    response_model=ReportConceptsRead,
)
async def report_concepts(
    principal: PrincipalDependency, session: DatabaseSession
) -> ReportConceptsRead:
    """The concepts the year-group counts can be read on: the screen's picker."""

    actor = await require_school_actor(session, principal, roles=STAFF_ROLES)
    assert actor.school_id is not None
    learners = {
        learner
        for _, group in (await _year_groups(session, actor.school_id)).values()
        for learner in group
    }
    if not learners:
        return ReportConceptsRead(concepts=[])
    concepts = (
        await session.scalars(
            select(Concept).where(
                Concept.school_id == actor.school_id,
                Concept.id.in_(
                    select(StudentConceptLevelMastery.concept_id).where(
                        StudentConceptLevelMastery.student_id.in_(learners),
                        StudentConceptLevelMastery.practice_count > 0,
                    )
                ),
            )
        )
    ).all()
    items = [
        ReportConcept(concept_id=concept.id, concept_name=readable_concept_name(concept.name))
        for concept in concepts
    ]
    return ReportConceptsRead(concepts=sorted(items, key=lambda item: item.concept_name.casefold()))


@router.get(
    "/reports/concepts/{concept_id}/year-groups",
    response_model=ConceptYearGroupsRead,
    response_model_exclude_none=True,
)
async def concept_year_groups(
    concept_id: UUID, principal: PrincipalDependency, session: DatabaseSession
) -> ConceptYearGroupsRead:
    """Every year group's counts on one concept (D09d).

    A child counts at every level they have reached; children with data and
    none reached have their own column; reading counts the children it is
    likely in the way for. A row with fewer than five children with data is
    withheld, and once it shows every count shows.
    """

    actor = await require_school_actor(session, principal, roles=STAFF_ROLES)
    concept = await session.get(Concept, concept_id)
    if concept is None or concept.school_id != actor.school_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Not found")
    assert actor.school_id is not None
    groups = await _year_groups(session, actor.school_id)
    reads = await read.read_learners(
        session,
        {learner for _, group in groups.values() for learner in group},
        concepts=Concept.id == concept_id,
    )
    rows: list[YearGroupCountsRow] = []
    anyone = False
    for label, group in sorted(groups.values(), key=lambda item: _natural(item[0])):
        counts = read.year_group_counts(
            item for learner in group for item in reads.get(learner, [])
        )
        anyone = anyone or counts.learner_count > 0
        if counts.learner_count < REPORTING_FLOOR:
            rows.append(
                YearGroupCountsRow(year_group=label, suppressed=True, withheld_label=WITHHELD_LABEL)
            )
            continue
        rows.append(
            YearGroupCountsRow(
                year_group=label,
                suppressed=False,
                counts=YearGroupLevelCounts(
                    knowing_and_understanding=counts.reached["knowing_and_understanding"],
                    application=counts.reached["application"],
                    analysis_and_evaluation=counts.reached["analysis_and_evaluation"],
                    not_yet=counts.not_yet,
                    reading=counts.reading_in_the_way,
                ),
            )
        )
    return ConceptYearGroupsRead(
        concept_id=concept.id,
        concept_name=readable_concept_name(concept.name),
        rows=rows if anyone else [],
    )
