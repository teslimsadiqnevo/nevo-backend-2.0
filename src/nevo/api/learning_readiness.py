from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from pydantic import Field

from nevo.api.auth import PrincipalDependency
from nevo.api.consent import StudentLearningConsent
from nevo.api.dependencies import DatabaseSession
from nevo.api.product_common import actor_user, require_school_actor
from nevo.api.response_models import CamelResponse
from nevo.intelligence import curriculum as curriculum_service
from nevo.intelligence.learning_runtime import (
    ONBOARDING_MODULES,
    onboarding_modules,
    onboarding_readiness,
)

router = APIRouter(prefix="/api/v1", tags=["intelligence"])


class OnboardingModule(CamelResponse):
    id: str
    completed: bool
    status: Literal["pending", "completed", "unavailable"] = "pending"


class OnboardingSubject(CamelResponse):
    subject_id: UUID
    name: str
    probe_available: bool


class LearningReadiness(CamelResponse):
    complete: bool
    modules: list[OnboardingModule]
    subjects: list[OnboardingSubject]
    next_module: str | None
    probe_subject_id: UUID | None = None
    probe_policy: Literal["one_available_subject"] = "one_available_subject"
    return_to: str | None = None
    lesson_probe_status: Literal["available", "unavailable", "subject_unmapped"] | None = None


@router.get("/students/me/onboarding", response_model=LearningReadiness)
async def readiness(
    principal: PrincipalDependency,
    session: DatabaseSession,
    consent: StudentLearningConsent = None,
    lesson_id: Annotated[UUID | None, Query(alias="lessonId")] = None,
):
    student = await actor_user(session, principal)
    if student.role != "student":
        raise HTTPException(403, detail="Student account required")
    subjects, available, lesson_id, preferred, lesson_status = await onboarding_readiness(
        session, student, lesson_id
    )
    completed = onboarding_modules(student.baseline_profile or {})
    unavailable = (student.baseline_profile or {}).get(
        "domain_probe_status"
    ) == "unavailable_at_onboarding"
    await session.commit()
    return LearningReadiness(
        complete=set(ONBOARDING_MODULES).issubset(completed),
        modules=[
            OnboardingModule(
                id=name,
                completed=name in completed,
                status="unavailable"
                if name == "domain_probe" and unavailable
                else "completed"
                if name in completed
                else "pending",
            )
            for name in ONBOARDING_MODULES
        ],
        subjects=[
            OnboardingSubject(
                subject_id=subject.id, name=subject.name, probe_available=subject.id in available
            )
            for subject in subjects
        ],
        next_module=next((name for name in ONBOARDING_MODULES if name not in completed), None),
        probe_subject_id=(preferred if preferred in available else None)
        if lesson_id
        else next((subject.id for subject in subjects if subject.id in available), None),
        return_to=f"/student/lessons/{lesson_id}"
        if lesson_id
        else (
            f"/student/lessons/{student.baseline_profile['onboarding_return_lesson_id']}"
            if student.baseline_profile.get("onboarding_return_lesson_id")
            else None
        ),
        lesson_probe_status=lesson_status,
    )


class CurriculumWrite(CamelResponse):
    curriculum_position: Annotated[float, Field(ge=0, le=1)]
    prerequisite_ids: list[UUID] = Field(default_factory=list, max_length=100)


class CurriculumResponse(CurriculumWrite):
    concept_id: UUID


class CurriculumFinding(CamelResponse):
    lesson_id: UUID
    segment_id: UUID
    code: Literal["assessed_concept_missing", "concept_not_in_school", "check_coverage_gap"]
    message: str


class CurriculumReadiness(CamelResponse):
    concept_count: int
    concepts_with_prerequisites: int
    prerequisite_review_required: bool
    findings: list[CurriculumFinding]


@router.get("/curriculum/readiness", response_model=CurriculumReadiness)
async def curriculum_readiness(principal: PrincipalDependency, session: DatabaseSession):
    actor = await require_school_actor(
        session, principal, roles={"teacher", "senco_admin", "other_admin"}
    )
    result = await curriculum_service.curriculum_readiness(session, actor.school_id)
    return CurriculumReadiness(
        concept_count=result.concept_count,
        concepts_with_prerequisites=result.concepts_with_prerequisites,
        prerequisite_review_required=result.prerequisite_review_required,
        findings=[
            CurriculumFinding(
                lesson_id=finding.lesson_id,
                segment_id=finding.segment_id,
                code=finding.code,
                message=finding.message,
            )
            for finding in result.findings
        ],
    )


class SegmentConceptWrite(CamelResponse):
    concept_id: UUID


@router.put("/segments/{segment_id}/concept", response_model=SegmentConceptWrite)
async def map_segment_concept(
    segment_id: UUID,
    payload: SegmentConceptWrite,
    principal: PrincipalDependency,
    session: DatabaseSession,
):
    actor = await require_school_actor(
        session, principal, roles={"teacher", "senco_admin", "other_admin"}
    )
    await curriculum_service.map_segment_concept(
        session, actor.school_id, segment_id, payload.concept_id
    )
    return payload


class NextWorkResponse(CamelResponse):
    lesson_id: UUID
    concept_id: UUID
    concept_name: str
    segment_id: UUID | None
    segment_position: int = Field(ge=0, description="Zero-based position in lesson delivery order.")
    kind: Literal["review", "new_work"]
    review_question_id: str | None = None


@router.get("/students/me/next-work", response_model=NextWorkResponse | None)
async def read_next_work(
    principal: PrincipalDependency,
    session: DatabaseSession,
    subject: str | None = None,
    consent: StudentLearningConsent = None,
):
    from nevo.intelligence.learning_runtime import ensure_onboarding
    from nevo.intelligence.progression import next_work

    student = await actor_user(session, principal)
    if student.role != "student":
        raise HTTPException(403, detail="Student account required")
    await ensure_onboarding(session, student)
    await session.commit()
    return await next_work(session, student, subject)


class DueConceptResponse(CamelResponse):
    concept_id: UUID
    concept_name: str
    subject: str | None = None
    due_at: datetime
    #: Where the return starts, as nextWork gives it for a review.
    lesson_id: UUID
    segment_id: UUID | None = None
    segment_position: int = Field(ge=0, description="Zero-based position in lesson delivery order.")


class DueConceptsResponse(CamelResponse):
    #: Soonest due first, across every subject. Empty when nothing is due.
    concepts: list[DueConceptResponse]


@router.get("/students/me/due-concepts", response_model=DueConceptsResponse)
async def read_due_concepts(
    principal: PrincipalDependency,
    session: DatabaseSession,
    subject: str | None = None,
    consent: StudentLearningConsent = None,
) -> DueConceptsResponse:
    """Every concept due for a return now, across all subjects. S51.

    nextWork picks one; this lists them all under the same rules (assigned,
    available, reviewed content, prerequisites met). ``subject`` narrows it
    the way it narrows nextWork.
    """
    from nevo.intelligence.learning_runtime import ensure_onboarding
    from nevo.intelligence.progression import due_concepts

    student = await actor_user(session, principal)
    if student.role != "student":
        raise HTTPException(403, detail="Student account required")
    await ensure_onboarding(session, student)
    await session.commit()
    items = await due_concepts(session, student, subject)
    return DueConceptsResponse(concepts=[DueConceptResponse.model_validate(i) for i in items])


@router.put("/concepts/{concept_id}/curriculum", response_model=CurriculumResponse)
async def set_curriculum(
    concept_id: UUID,
    payload: CurriculumWrite,
    principal: PrincipalDependency,
    session: DatabaseSession,
):
    actor = await require_school_actor(
        session, principal, roles={"teacher", "senco_admin", "other_admin"}
    )
    concept = await curriculum_service.set_curriculum(
        session,
        actor.school_id,
        concept_id,
        curriculum_position=payload.curriculum_position,
        prerequisite_ids=payload.prerequisite_ids,
    )
    return CurriculumResponse(concept_id=concept.id, **payload.model_dump())


@router.get("/concepts/{concept_id}/curriculum", response_model=CurriculumResponse)
async def read_curriculum(
    concept_id: UUID, principal: PrincipalDependency, session: DatabaseSession
):
    actor = await require_school_actor(
        session, principal, roles={"teacher", "senco_admin", "other_admin"}
    )
    concept = await curriculum_service.read_curriculum(session, actor.school_id, concept_id)
    return CurriculumResponse(
        concept_id=concept.id,
        curriculum_position=concept.curriculum_position,
        prerequisite_ids=concept.prerequisite_ids,
    )
