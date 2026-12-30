"""Restricted, content-free safeguarding decisions and erasure audit reads."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, func, not_, or_
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.api.auth import PrincipalDependency
from nevo.api.dependencies import DatabaseSession
from nevo.api.learning_support import require_learning_support
from nevo.api.product_common import require_school_actor
from nevo.api.response_models import CamelResponse
from nevo.db.models.safety import ContentSafetyEvent
from nevo.retention import queries as retention_queries

router = APIRouter(prefix="/api/v1", tags=["data compliance"])

#: A finding an adult has to act on.
#:
#: Lydia's ruling, 12 November: a name block does not go on the safeguarding
#: list at all. Only categories an adult needs to act on stay.
#:
#: A privacy finding on its own is now allowed through rather than refused
#: (Option A), and putting it in front of a Learning Support holder asks them
#: to act on something nobody decided was wrong. Thirty-one of the
#: thirty-eight blocks ever recorded were exactly this, so the list was mostly
#: noise - and a list that is mostly noise is one nobody reads, which is worse
#: than a short one.
#:
#: A privacy finding alongside anything else still appears, because the
#: anything else is the part that matters.
NOT_ACTIONABLE_ALONE = "privacy_abuse"


def actionable_by_an_adult():
    """A filter for the safeguarding list: everything except a bare name finding."""
    categories = ContentSafetyEvent.categories
    only_a_name = and_(
        func.jsonb_array_length(categories) == 1,
        categories.contains([NOT_ACTIONABLE_ALONE]),
    )
    return or_(categories.is_(None), not_(only_a_name))


from nevo.safety import service as safety_service  # noqa: E402 - after the gate it re-exports


class SafetyReviewItem(CamelResponse):
    id: UUID
    phase: str
    action: str
    categories: list[str]
    findings: list[dict[str, str]]
    policy_version: str
    created_at: datetime
    review_label: str | None
    material_expires_at: datetime | None


class SafetyReviewDetail(SafetyReviewItem):
    material: str


class SafetyReviewLabel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: Literal["true_positive", "false_positive", "uncertain"]


@router.get("/safety/lesson-review/weekly-metrics")
async def lesson_safety_weekly_metrics(
    principal: PrincipalDependency,
    session: DatabaseSession,
):
    actor = await require_school_actor(session, principal, roles={"senco_admin"})
    return await safety_service.weekly_metrics(session, actor.school_id)


def _review_item(row: ContentSafetyEvent) -> SafetyReviewItem:
    return SafetyReviewItem(
        id=row.id,
        phase=row.phase,
        action=row.action,
        categories=list(row.categories or []),
        findings=list(row.findings or []),
        policy_version=row.policy_version,
        created_at=row.created_at,
        review_label=row.review_label,
        material_expires_at=row.material_expires_at,
    )


@router.get("/safety/lesson-review", response_model=list[SafetyReviewItem])
async def lesson_safety_review_queue(
    principal: PrincipalDependency,
    session: DatabaseSession,
    limit: int = Query(50, ge=1, le=100),
):
    actor = await require_school_actor(session, principal, roles={"senco_admin"})
    rows = await safety_service.review_queue(session, actor.school_id, limit)
    return [_review_item(row) for row in rows]


@router.get("/safety/lesson-review/{event_id}", response_model=SafetyReviewDetail)
async def lesson_safety_review_detail(
    event_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
):
    actor = await require_school_actor(session, principal, roles={"senco_admin"})
    try:
        row = await safety_service.review_detail(session, actor.school_id, event_id, actor.id)
    except safety_service.SafetyReviewNotFound as error:
        raise HTTPException(404, detail={"code": "safety_review_not_found"}) from error
    return SafetyReviewDetail(**_review_item(row).model_dump(), material=row.review_material)


@router.post("/safety/lesson-review/{event_id}/label", response_model=SafetyReviewItem)
async def label_lesson_safety_finding(
    event_id: UUID,
    payload: SafetyReviewLabel,
    principal: PrincipalDependency,
    session: DatabaseSession,
):
    actor = await require_school_actor(session, principal, roles={"senco_admin"})
    try:
        row = await safety_service.label_review(
            session, actor.school_id, event_id, actor.id, payload.label
        )
    except safety_service.SafetyReviewNotFound as error:
        raise HTTPException(404, detail={"code": "safety_review_not_found"}) from error
    except safety_service.SafetyReviewAlreadyLabelled as error:
        raise HTTPException(409, detail={"code": "safety_review_already_labelled"}) from error
    return _review_item(row)


class SafeguardingNoticeResponse(CamelResponse):
    """The record that Nevo told the school, one for each person told."""

    #: "told": Learning Support was. "told_founding_admin": nobody held
    #: Learning Support then. "nobody_to_tell": nor was there an active admin.
    #: After either, Learning Support is told within the hour of somebody
    #: holding it, and that is added beside it.
    outcome: Literal["told", "told_founding_admin", "nobody_to_tell"]
    name: str | None = None
    at: datetime
    #: When the email left Nevo. Null while it is queued, and for somebody
    #: with safeguarding emails switched off, who is told in the app.
    emailed_at: datetime | None = None


class SafetyEventResponse(CamelResponse):
    id: UUID
    student_id: UUID | None
    phase: str
    action: str
    categories: list[str]
    policy_version: str
    created_at: datetime
    acknowledged_at: datetime | None
    acknowledged_by: UUID | None
    student_name: str
    acknowledged_by_name: str | None
    #: S56: the child's current class, so a holder knows whose class it is
    #: without opening the record. The first by name when they are in more
    #: than one (all are in class_names); null when in none.
    class_id: UUID | None = None
    class_name: str | None = None
    class_names: list[str] = Field(default_factory=list)
    #: Who Nevo told and when (Lydia, 28 December). Empty for an entry from
    #: before this was recorded.
    notices: list[SafeguardingNoticeResponse] = Field(default_factory=list)


async def _safeguarding_actor(session: AsyncSession, principal):
    actor = await require_school_actor(
        session, principal, roles={"teacher", "other_admin", "senco_admin"}
    )
    await require_learning_support(session, actor)
    return actor


async def _event(session: AsyncSession, row: ContentSafetyEvent) -> SafetyEventResponse:
    class_id, class_name, class_names = await safety_service.classes_for_student(
        session, row.student_id
    )
    student_name, acknowledged_by_name = await safety_service.safety_event_names(session, row)
    return SafetyEventResponse(
        **{
            name: getattr(row, name)
            for name in SafetyEventResponse.model_fields
            if name
            not in {
                "student_name",
                "acknowledged_by_name",
                "class_id",
                "class_name",
                "class_names",
                "notices",
            }
        },
        student_name=student_name,
        acknowledged_by_name=acknowledged_by_name,
        class_id=class_id,
        class_name=class_name,
        class_names=class_names,
        notices=[
            SafeguardingNoticeResponse(
                outcome=notice.outcome,
                name=notice.recipient_name,
                at=notice.created_at,
                emailed_at=notice.delivered_at,
            )
            for notice in await safety_service.told_about(session, row.id)
        ],
    )


@router.get(
    "/safety/events",
    response_model=list[SafetyEventResponse],
    responses={403: {"description": "learning_support_role_required"}},
)
async def safety_events(
    principal: PrincipalDependency,
    session: DatabaseSession,
    pending_only: bool = True,
    limit: int = Query(50, ge=1, le=200),
    before: datetime | None = None,
    student_id: UUID | None = None,
):
    """Learning Support holders only; never child questions or responses.

    ``student_id`` answers with that child's entries alone. Every entry
    returned is logged as opened, so a child's page should ask with it (S213).
    """
    actor = await _safeguarding_actor(session, principal)
    rows = await safety_service.pending_safety_events(
        session,
        actor.school_id,
        pending_only=pending_only,
        limit=limit,
        before=before,
        actionable_filter=actionable_by_an_adult(),
        student_id=student_id,
    )
    entries = [await _event(session, row) for row in rows]
    await safety_service.log_openings(session, actor, [row.id for row in rows], "list")
    return entries


@router.post(
    "/safety/events/{event_id}/acknowledge",
    response_model=SafetyEventResponse,
    responses={
        403: {"description": "learning_support_role_required"},
        404: {"description": "safety_event_not_found"},
    },
)
async def acknowledge_safety(
    event_id: UUID, principal: PrincipalDependency, session: DatabaseSession
):
    actor = await _safeguarding_actor(session, principal)
    try:
        row = await safety_service.acknowledge_safety_event(
            session, actor.school_id, event_id, actor.id
        )
    except safety_service.SafetyEventNotFound as error:
        raise HTTPException(404, detail={"code": "safety_event_not_found"}) from error
    entry = await _event(session, row)
    await safety_service.log_openings(session, actor, [row.id], "seen")
    return entry


class RetentionState(CamelResponse):
    student_id: UUID
    purpose_ended_at: datetime | None
    purge_due_at: datetime | None
    purged_at: datetime | None


@router.post("/students/{student_id}/retention/end-purpose", response_model=RetentionState)
async def end_purpose(student_id: UUID, principal: PrincipalDependency, session: DatabaseSession):
    """Record cessation now; erasure cannot be undone after the purge."""
    actor = await require_school_actor(session, principal, roles={"senco_admin"})
    try:
        result = await retention_queries.end_purpose(session, actor.school_id, student_id)
    except retention_queries.StudentNotFound as error:
        raise HTTPException(404, detail={"code": "student_not_found"}) from error
    return RetentionState(
        student_id=result.student_id,
        purpose_ended_at=result.purpose_ended_at,
        purge_due_at=result.purge_due_at,
        purged_at=result.purged_at,
    )


class PurgeReceiptResponse(CamelResponse):
    id: UUID
    status: str
    counts: dict[str, int]
    error_code: str | None
    completed_at: datetime | None
    created_at: datetime


@router.get("/retention/receipts", response_model=list[PurgeReceiptResponse])
async def purge_receipts(
    principal: PrincipalDependency,
    session: DatabaseSession,
    limit: int = Query(50, ge=1, le=200),
    before: datetime | None = None,
):
    actor = await require_school_actor(session, principal, roles={"senco_admin"})
    rows = await retention_queries.list_purge_receipts(
        session, actor.school_id, limit=limit, before=before
    )
    return [
        PurgeReceiptResponse(
            **{name: getattr(row, name) for name in PurgeReceiptResponse.model_fields}
        )
        for row in rows
    ]
