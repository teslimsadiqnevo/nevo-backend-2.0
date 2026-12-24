"""Named school staff enter external marks; no learner or shared-key writes."""

from datetime import date
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.api.auth import PrincipalDependency
from nevo.api.casing import CAMEL_CONFIG
from nevo.api.dependencies import DatabaseSession
from nevo.api.permissions import RequireAnyScope
from nevo.api.product_common import (
    require_class_access,
    require_school_actor,
    require_teacher_console_class,
)
from nevo.db.models.account import User
from nevo.db.models.school_results import SchoolAssessment, SchoolAssessmentResultRevision
from nevo.domain.auth.entities import AuthPrincipal
from nevo.domain.permissions.entities import PermissionSnapshot
from nevo.domain.permissions.vocabulary import PermissionScope
from nevo.school_results import service

router = APIRouter(prefix="/api/v1/school-assessments", tags=["school assessment results"])
AssessmentScope = Annotated[
    PermissionSnapshot,
    Depends(RequireAnyScope(PermissionScope.TEACHER, PermissionScope.OVERSIGHT)),
]


class AssessmentCreate(BaseModel):
    model_config = ConfigDict(**CAMEL_CONFIG, str_strip_whitespace=True)

    client_assessment_id: UUID
    class_id: UUID
    title: str = Field(min_length=1, max_length=160)
    academic_period: str = Field(min_length=1, max_length=80)
    subject: str = Field(min_length=1, max_length=120)
    scale: str = Field(default="marks", min_length=1, max_length=40)
    max_mark: Decimal = Field(gt=0, le=1_000_000, max_digits=10, decimal_places=3)
    period_start: date
    period_end: date
    assessed_on: date
    provenance: str = Field(min_length=1, max_length=500)
    concept_ids: list[UUID] = Field(default_factory=list, max_length=100)

    @field_validator("title", "academic_period", "subject", "scale", "provenance")
    @classmethod
    def normalize_text(cls, value: str) -> str:
        return " ".join(value.split())

    @model_validator(mode="after")
    def valid_definition(self) -> "AssessmentCreate":
        if not self.period_start <= self.assessed_on <= self.period_end:
            raise ValueError("Assessment date must be within its academic period.")
        if len(set(self.concept_ids)) != len(self.concept_ids):
            raise ValueError("Concept mappings must be unique.")
        return self


class ResultWrite(BaseModel):
    model_config = CAMEL_CONFIG

    student_id: UUID
    status: Literal["scored", "absent", "missing"]
    mark: Decimal | None = Field(default=None, ge=0, le=1_000_000, max_digits=10, decimal_places=3)
    expected_revision: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def mark_matches_status(self) -> "ResultWrite":
        if (self.status == "scored") != (self.mark is not None):
            raise ValueError("Only scored results carry a mark; absent/missing is not a zero.")
        return self


class ResultBatch(BaseModel):
    model_config = ConfigDict(**CAMEL_CONFIG, str_strip_whitespace=True)

    results: list[ResultWrite] = Field(min_length=1, max_length=500)
    reason: str | None = Field(default=None, min_length=1, max_length=500)


async def _class_actor(
    session: AsyncSession,
    principal: AuthPrincipal,
    capability: PermissionSnapshot,
    class_id: UUID,
) -> User:
    actor = await require_school_actor(
        session, principal, roles={"teacher", "senco_admin", "other_admin"}
    )
    await require_class_access(session, actor, class_id)
    # An oversight administrator reaches the school's classes. A teacher or
    # teacher-scope admin reaches only their assigned classes. A SENCO mask
    # alone does not confer teaching/assessment authority.
    if actor.role.value == "teacher" or PermissionScope.OVERSIGHT not in capability.assigned_scopes:
        await require_teacher_console_class(session, actor, class_id)
    return actor


async def _assessment(
    session: AsyncSession,
    principal: AuthPrincipal,
    capability: PermissionSnapshot,
    assessment_id: UUID,
) -> tuple[User, SchoolAssessment]:
    row = await session.get(SchoolAssessment, assessment_id)
    if row is None:
        raise HTTPException(404, detail={"code": "assessment_not_found"})
    actor = await _class_actor(session, principal, capability, row.class_id)
    if row.school_id != actor.school_id:
        raise HTTPException(404, detail={"code": "assessment_not_found"})
    return actor, row


@router.post("", status_code=201)
async def create_assessment(
    payload: AssessmentCreate,
    principal: PrincipalDependency,
    capability: AssessmentScope,
    session: DatabaseSession,
) -> dict[str, object]:
    actor = await _class_actor(session, principal, capability, payload.class_id)
    row = await service.create_assessment(
        session, actor, service.AssessmentDefinition(**payload.model_dump())
    )
    await session.commit()
    return service.definition_json(row)


@router.get("")
async def list_assessments(
    principal: PrincipalDependency,
    capability: AssessmentScope,
    session: DatabaseSession,
    class_id: Annotated[UUID, Query(alias="classId")],
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
    offset: Annotated[int, Query(ge=0, le=10000)] = 0,
) -> dict[str, object]:
    actor = await _class_actor(session, principal, capability, class_id)
    rows = list(
        await session.scalars(
            select(SchoolAssessment)
            .where(
                SchoolAssessment.school_id == actor.school_id, SchoolAssessment.class_id == class_id
            )
            .order_by(SchoolAssessment.assessed_on.desc(), SchoolAssessment.id)
            .offset(offset)
            .limit(limit + 1)
        )
    )
    return {
        "assessments": [service.definition_json(row) for row in rows[:limit]],
        "hasMore": len(rows) > limit,
        "nextOffset": offset + limit if len(rows) > limit else None,
    }


@router.get("/{assessment_id}")
async def get_assessment(
    assessment_id: UUID,
    principal: PrincipalDependency,
    capability: AssessmentScope,
    session: DatabaseSession,
) -> dict[str, object]:
    _, row = await _assessment(session, principal, capability, assessment_id)
    return service.definition_json(row)


@router.put("/{assessment_id}/results")
async def import_results(
    assessment_id: UUID,
    payload: ResultBatch,
    principal: PrincipalDependency,
    capability: AssessmentScope,
    session: DatabaseSession,
) -> dict[str, object]:
    actor, _ = await _assessment(session, principal, capability, assessment_id)
    rows = await service.write_results(
        session,
        actor,
        assessment_id,
        [service.ResultInput(**value.model_dump()) for value in payload.results],
        payload.reason,
    )
    await session.commit()
    return {"results": [service.result_json(row) for row in rows]}


@router.get("/{assessment_id}/results")
async def assessment_results(
    assessment_id: UUID,
    principal: PrincipalDependency,
    capability: AssessmentScope,
    session: DatabaseSession,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
    offset: Annotated[int, Query(ge=0, le=10000)] = 0,
) -> dict[str, object]:
    _, assessment = await _assessment(session, principal, capability, assessment_id)
    return await service.read_results(session, assessment, limit=limit, offset=offset)


@router.get("/{assessment_id}/history")
async def result_history(
    assessment_id: UUID,
    principal: PrincipalDependency,
    capability: AssessmentScope,
    session: DatabaseSession,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
    offset: Annotated[int, Query(ge=0, le=10000)] = 0,
) -> dict[str, object]:
    await _assessment(session, principal, capability, assessment_id)
    rows = list(
        await session.scalars(
            select(SchoolAssessmentResultRevision)
            .where(SchoolAssessmentResultRevision.assessment_id == assessment_id)
            .order_by(
                SchoolAssessmentResultRevision.recorded_at.desc(), SchoolAssessmentResultRevision.id
            )
            .offset(offset)
            .limit(limit + 1)
        )
    )
    return {
        "revisions": [
            {
                "studentId": str(row.student_id),
                "actorUserId": str(row.actor_user_id),
                "revision": row.revision,
                "previous": row.previous,
                "current": row.current,
                "reason": row.reason,
                "recordedAt": row.recorded_at.isoformat(),
            }
            for row in rows[:limit]
        ],
        "hasMore": len(rows) > limit,
        "nextOffset": offset + limit if len(rows) > limit else None,
    }
