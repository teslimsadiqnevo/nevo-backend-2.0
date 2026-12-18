"""What Nevo did for a child, dated, and who wrote what on the document.

Two things the learning support surface asked for and could not have.

A member of staff writes notes before the document is produced, and those
notes are the school's rather than Nevo's. They are stored as rows with a
named author and a time, and every passage the document renders says which of
the two wrote it, so a parent reading it is never unsure - and neither is a
regulator reading it afterwards.

And accommodations were inferred fresh every time anyone asked, so the surface
could say what is true today and never what changed in March or why. A change
is now a dated row. Both records are about the software: what it did, never
what the child is. There is no score, index, rating or forecast here.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from nevo.api.auth import PrincipalDependency
from nevo.api.casing import CAMEL_CONFIG
from nevo.api.dependencies import DatabaseSession
from nevo.api.learning_support import require_learning_support, require_learning_support_if_admin
from nevo.api.product_common import require_school_actor
from nevo.api.response_models import CamelResponse
from nevo.db.models.learning_support import ExportAnnotation
from nevo.domain.intelligence.vocabulary import AccommodationType
from nevo.domain.learning_support.vocabulary import AccommodationChangeAction, AnnotationOrigin
from nevo.learner_profiles.accommodation_history import (
    ADAPTATION_EVENTS,  # noqa: F401 - re-exported for callers/tests
    MAX_WEEKS,
    _current_accommodations,  # noqa: F401 - re-exported for tests
    accommodation_history,
    active_accommodations_by_student,
    every_week,  # noqa: F401 - re-exported for tests
    record_accommodation_changes,  # noqa: F401 - re-exported for callers
)
from nevo.learning_support import exports as export_service

router = APIRouter(prefix="/api/v1", tags=["learning support"])

STAFF_ROLES = {"teacher", "senco_admin", "other_admin"}


class AnnotationWrite(BaseModel):
    """What a member of staff sends. The author and the time are not theirs
    to state, so they are not in this shape."""

    model_config = CAMEL_CONFIG

    body: Annotated[str, Field(min_length=1, max_length=4000)]


class AnnotationResponse(CamelResponse):
    id: UUID
    export_id: UUID
    body: str
    author_user_id: UUID
    #: As it stood when they wrote it, so a shared document still names the
    #: author after they have left the school.
    author_name: str
    author_role: str
    created_at: datetime
    #: S93: when the author last edited it; null if never.
    edited_at: datetime | None = None
    #: Always school_staff on these rows. Stated rather than implied, because
    #: the whole point is that a reader can tell them from Nevo's own text.
    origin: AnnotationOrigin = AnnotationOrigin.SCHOOL_STAFF


class ExportComposition(CamelResponse):
    """The document, in blocks that each say who wrote them."""

    export_id: UUID
    student_id: UUID
    #: draft or final. A document cannot be shared with a parent before it is
    #: final, which the share endpoint already enforces.
    status: str
    nevo_text: str
    annotations: list[AnnotationResponse]
    #: The note whoever approved the document left, kept apart from the staff
    #: annotations because approving and annotating are different acts.
    review_note: str | None
    reviewed_by: UUID | None
    reviewed_at: datetime | None


class AccommodationChangeResponse(CamelResponse):
    accommodation: AccommodationType
    action: AccommodationChangeAction
    #: What Nevo saw. Never a description of the child.
    prompted_by: str
    observed_over_lessons: int | None
    occurred_at: datetime


class WeeklyCount(CamelResponse):
    #: The Monday of the week, so a client can label it without guessing.
    week_starting: date
    count: int


class DimensionPoint(CamelResponse):
    recorded_at: datetime
    #: The stored value as it was, not a rating derived from it.
    value: str | None
    confidence: str


class DimensionSeries(CamelResponse):
    dimension: str
    points: list[DimensionPoint]


class AccommodationHistory(CamelResponse):
    """A dated record of what Nevo did, and nothing about the learner."""

    student_id: UUID
    changes: list[AccommodationChangeResponse]
    #: Unsmoothed and with no projection: the weeks are the weeks.
    adaptations_per_week: list[WeeklyCount]
    series: list[DimensionSeries]


class StudentAccommodationSummary(CamelResponse):
    student_id: UUID
    student_name: str
    active: list[AccommodationType]
    last_changed_at: datetime | None


@router.get(
    "/accommodations",
    response_model=list[StudentAccommodationSummary],
)
async def list_active_accommodations(
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> list[StudentAccommodationSummary]:
    """Current inferred delivery adjustments across the caller's school."""
    actor = await require_school_actor(session, principal, roles=STAFF_ROLES)
    await require_learning_support(session, actor)
    rows = await active_accommodations_by_student(session, actor.school_id)
    return [
        StudentAccommodationSummary(
            student_id=student.id,
            student_name=" ".join(part for part in (student.first_name, student.last_name) if part)
            or "Student",
            active=active,
            last_changed_at=last_changed_at,
        )
        for student, active, last_changed_at in rows
    ]


def _annotation(row) -> AnnotationResponse:
    return AnnotationResponse(
        id=row.id,
        export_id=row.export_id,
        body=row.body,
        author_user_id=row.author_user_id,
        author_name=row.author_name,
        author_role=row.author_role,
        created_at=row.created_at,
        edited_at=row.edited_at,
    )


@router.post(
    "/exports/iep/{export_id}/annotations",
    response_model=AnnotationResponse,
    status_code=status.HTTP_201_CREATED,
)
async def add_annotation(
    export_id: UUID,
    payload: AnnotationWrite,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> AnnotationResponse:
    """A member of staff adds their own note to a child's document.

    The author and the timestamp are stamped here rather than accepted from
    the client: a note on a child's record that says whatever the caller
    claimed about who wrote it is not a record of anything.
    """

    actor = await require_school_actor(session, principal, roles=STAFF_ROLES)
    export = await export_service.export_for_actor(session, actor, export_id)
    if export.status.value == "final":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "export_already_final",
                "message": (
                    "This document has been approved. Annotations belong to the "
                    "draft; produce a new one to add to it."
                ),
            },
        )
    row = ExportAnnotation(
        export_id=export_id,
        student_id=export.student_id,
        author_user_id=actor.id,
        author_name=" ".join(part for part in (actor.first_name, actor.last_name) if part),
        author_role=actor.role.value,
        body=payload.body.strip(),
        created_at=datetime.now(UTC),
    )
    session.add(row)
    await session.commit()
    return _annotation(row)


@router.patch(
    "/exports/iep/{export_id}/annotations/{annotation_id}",
    response_model=AnnotationResponse,
    responses={
        403: {"description": "not_your_note: only the note's author can change it."},
        409: {"description": "export_already_final: notes belong to the draft."},
    },
)
async def edit_annotation(
    export_id: UUID,
    annotation_id: UUID,
    payload: AnnotationWrite,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> AnnotationResponse:
    """S93: the author changes their own note while the report is a draft."""

    actor = await require_school_actor(session, principal, roles=STAFF_ROLES)
    export = await export_service.export_for_actor(session, actor, export_id)
    row = await session.get(ExportAnnotation, annotation_id)
    if row is None or row.export_id != export_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Note not found")
    if row.author_user_id != actor.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "not_your_note", "message": "Only the note's author can change it."},
        )
    if export.status.value == "final":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "export_already_final",
                "message": "This document has been approved, so its notes can't change.",
            },
        )
    row.body = payload.body.strip()
    row.edited_at = datetime.now(UTC)
    await session.commit()
    return _annotation(row)


@router.get("/exports/iep/{export_id}/composition", response_model=ExportComposition)
async def read_composition(
    export_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> ExportComposition:
    """The document split by who wrote each part.

    One read, so a renderer never has to decide for itself which words came
    from where - which is how a parent ends up unsure whether their school or
    a piece of software said something about their child.
    """

    actor = await require_school_actor(session, principal, roles=STAFF_ROLES)
    export = await export_service.export_for_actor(session, actor, export_id)
    rows = await export_service.composition_annotations(session, export_id)
    return ExportComposition(
        export_id=export_id,
        student_id=export.student_id,
        status=export.status.value,
        nevo_text=export.export_content,
        annotations=[_annotation(row) for row in rows],
        review_note=export.review_note,
        reviewed_by=export.reviewed_by_user_id,
        reviewed_at=export.reviewed_at,
    )


@router.get(
    "/students/{student_id}/accommodation-history",
    response_model=AccommodationHistory,
)
async def read_accommodation_history(
    student_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    weeks: Annotated[int, Field(ge=1, le=MAX_WEEKS)] = 12,
) -> AccommodationHistory:
    """A dated record of what Nevo did for this child.

    Not a score over time. Every figure here is a count of the software's own
    actions or a value it already stores, and the weekly counts are raw: a
    smoothed line hides the week something changed, and the week something
    changed is the only week anybody opens this for.
    """

    actor = await require_school_actor(session, principal, roles=STAFF_ROLES)
    await export_service.student_for_record(session, actor, student_id)
    await require_learning_support_if_admin(session, actor)
    result = await accommodation_history(session, student_id, weeks)
    return AccommodationHistory(
        student_id=student_id,
        changes=[
            AccommodationChangeResponse(
                accommodation=row.accommodation,
                action=row.action,
                prompted_by=row.prompted_by,
                observed_over_lessons=row.observed_over_lessons,
                occurred_at=row.occurred_at,
            )
            for row in result.changes
        ],
        adaptations_per_week=[
            WeeklyCount(week_starting=row.week_starting, count=row.count)
            for row in result.adaptations_per_week
        ],
        series=[
            DimensionSeries(
                dimension=series.dimension,
                points=[
                    DimensionPoint(
                        recorded_at=point.recorded_at,
                        value=point.value,
                        confidence=point.confidence,
                    )
                    for point in series.points
                ],
            )
            for series in result.series
        ],
    )
