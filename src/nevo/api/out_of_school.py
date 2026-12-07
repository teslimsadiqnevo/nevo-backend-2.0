"""A learner may report outside work without creating fabricated mastery evidence."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from nevo.api.auth import PrincipalDependency
from nevo.api.casing import CAMEL_CONFIG
from nevo.api.consent import StudentLearningConsent
from nevo.api.dependencies import DatabaseSession
from nevo.api.product_common import actor_user
from nevo.api.response_models import CamelResponse
from nevo.out_of_school import service
from nevo.out_of_school.errors import ConceptNotFound, OutsideWorkEventConflict

router = APIRouter(prefix="/api/v1", tags=["learning product"])
ActivityKind = Literal["reading", "practice", "discussion", "paper_work"]


class OutsideWorkWrite(BaseModel):
    model_config = CAMEL_CONFIG
    concept_id: UUID
    activity_kind: ActivityKind
    client_event_id: UUID | None = None


class OutsideWorkResponse(CamelResponse):
    id: UUID
    concept_id: UUID
    activity_kind: ActivityKind
    recorded_at: datetime
    source: Literal["learner_report"] = "learner_report"


@router.post(
    "/students/me/out-of-school-learning", response_model=OutsideWorkResponse, status_code=201
)
async def report_outside_work(
    payload: OutsideWorkWrite,
    principal: PrincipalDependency,
    session: DatabaseSession,
    consent: StudentLearningConsent = None,
) -> OutsideWorkResponse:
    del consent
    student = await actor_user(session, principal)
    if student.role.value != "student":
        raise HTTPException(403, detail={"code": "student_required"})
    try:
        row = await service.report_outside_work(
            session,
            student_id=student.id,
            school_id=student.school_id,
            concept_id=payload.concept_id,
            activity_kind=payload.activity_kind,
            client_event_id=payload.client_event_id,
        )
    except ConceptNotFound as error:
        raise HTTPException(404, detail={"code": "concept_not_found"}) from error
    except OutsideWorkEventConflict as error:
        raise HTTPException(409, detail={"code": "outside_work_event_conflict"}) from error
    return OutsideWorkResponse(
        id=row.id,
        concept_id=row.concept_id,
        activity_kind=row.activity_kind,
        recorded_at=row.created_at,
    )
