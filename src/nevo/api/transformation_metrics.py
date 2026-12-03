"""What a cohort is learning to do, for a class and for a school."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, HTTPException, status

from nevo.api.auth import PrincipalDependency
from nevo.api.dependencies import DatabaseSession
from nevo.api.product_common import require_class_access, require_school_actor
from nevo.transformation_metrics.service import TransformationMetrics, metrics_for
from nevo.transformation_metrics import service

router = APIRouter(prefix="/api/metrics/transformation", tags=["insights"])


@router.get("/class/{class_id}", response_model=TransformationMetrics)
async def class_metrics(
    class_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> TransformationMetrics:
    """A class's figures, over the learners enrolled in it."""

    actor = await require_school_actor(session, principal)
    await require_class_access(session, actor, class_id)
    learners = await service.class_learner_ids(session, class_id)
    return await metrics_for(session, scope="class", scope_id=class_id, learners=learners)


@router.get("/school/{school_id}", response_model=TransformationMetrics)
async def school_metrics(
    school_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> TransformationMetrics:
    """A school's figures, over every learner in it."""

    actor = await require_school_actor(session, principal)
    if actor.school_id != school_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="School not found")
    learners = await service.school_learner_ids(session, school_id)
    return await metrics_for(session, scope="school", scope_id=school_id, learners=learners)


@router.get("/year-group/{year_group}", response_model=TransformationMetrics)
async def year_group_metrics(
    year_group: str,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> TransformationMetrics:
    """One year group's figures, over every learner in its classes.

    Lydia, 20 November: a head teacher asking where the school is weakest
    gets nothing from one whole-school number and cannot hold twenty classes
    in their head. A year group is the grain between the two.

    Named rather than identified, because there is no year_groups table -
    only the label a school wrote on each class - so this groups the classes
    carrying that label. Matched case-insensitively on a trimmed label, since
    "JSS 1" and "jss 1 " are one year group to everybody except a string
    comparison.

    The floor does more work here than it does on a whole school: a year
    group with one class of four is below it, and the answer is "too few to
    report" rather than a blank or a zero. T17.
    """

    actor = await require_school_actor(session, principal)
    label = " ".join(year_group.split())
    if not label:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Year group not found")
    learners = await service.year_group_learner_ids(session, actor.school_id, label)
    return await metrics_for(
        session,
        scope="year_group",
        scope_id=None,
        learners=learners,
        year_group=label,
    )
