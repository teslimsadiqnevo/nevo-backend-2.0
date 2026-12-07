"""No-camera paper-work evidence, marked from approved steps without model judgment."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, field_validator

from nevo.api.auth import PrincipalDependency
from nevo.api.casing import CAMEL_CONFIG
from nevo.api.consent import StudentLearningConsent
from nevo.api.dependencies import DatabaseSession
from nevo.api.product_common import actor_user
from nevo.api.response_models import CamelResponse
from nevo.db.models.paper_work import PaperWorkEvidence
from nevo.paper_work import service as paper_work_service

router = APIRouter(prefix="/api/v1", tags=["learning product"])


class TypedPaperStep(BaseModel):
    model_config = CAMEL_CONFIG
    step_id: str = Field(min_length=1, max_length=120)
    answer: str | int | float

    @field_validator("answer")
    @classmethod
    def bounded_answer(cls, answer):
        if isinstance(answer, bool) or len(str(answer)) > 500:
            raise ValueError("A paper step answer must be a short text or number")
        return answer


class TypedPaperWorkWrite(BaseModel):
    model_config = CAMEL_CONFIG
    session_id: UUID
    segment_id: UUID
    question_id: str = Field(min_length=1, max_length=160)
    client_submission_id: UUID | None = None
    steps: list[TypedPaperStep] = Field(min_length=1, max_length=8)


class PaperStepMark(CamelResponse):
    step_id: str
    matched: bool


class TypedPaperWorkResponse(CamelResponse):
    evidence_id: UUID
    status: Literal["matched", "needs_work"]
    marks: list[PaperStepMark]
    recorded_at: datetime
    #: True when every step matched: the server has recorded the check as
    #: passed, as a marked attempt like an online answer (S38, L94, L103).
    #: The app never decides this.
    counts_as_check_pass: bool = False
    source: Literal["typed_no_camera"] = "typed_no_camera"


def _response(row: PaperWorkEvidence) -> TypedPaperWorkResponse:
    matched = paper_work_service.matched(row)
    return TypedPaperWorkResponse(
        evidence_id=row.id,
        status="matched" if matched else "needs_work",
        marks=[PaperStepMark.model_validate(mark) for mark in row.marks],
        recorded_at=row.created_at,
        counts_as_check_pass=matched,
    )


@router.post(
    "/students/me/lessons/{lesson_id}/paper-work/typed",
    response_model=TypedPaperWorkResponse,
    status_code=201,
)
async def submit_typed_paper_work(
    lesson_id: UUID,
    payload: TypedPaperWorkWrite,
    principal: PrincipalDependency,
    session: DatabaseSession,
    consent: StudentLearningConsent = None,
) -> TypedPaperWorkResponse:
    del consent
    student = await actor_user(session, principal)
    if student.role.value != "student":
        raise HTTPException(403, detail={"code": "student_required"})
    try:
        row = await paper_work_service.submit_typed_paper_work(
            session,
            student,
            lesson_id=lesson_id,
            session_id=payload.session_id,
            segment_id=payload.segment_id,
            question_id=payload.question_id,
            client_submission_id=payload.client_submission_id,
            steps=[(step.step_id, step.answer) for step in payload.steps],
        )
    except paper_work_service.LessonWorkNotFound as error:
        raise HTTPException(404, detail={"code": "lesson_work_not_found"}) from error
    except paper_work_service.SubmissionConflict as error:
        raise HTTPException(409, detail={"code": "paper_work_submission_conflict"}) from error
    except paper_work_service.StepsNotApproved as error:
        raise HTTPException(409, detail={"code": "paper_work_steps_not_approved"}) from error
    except paper_work_service.StepsUnmarkable as error:
        raise HTTPException(409, detail={"code": "paper_work_steps_unmarkable"}) from error
    except paper_work_service.StepsOutOfOrder as error:
        raise HTTPException(422, detail={"code": "paper_work_steps_out_of_order"}) from error
    await session.commit()
    await session.refresh(row)
    return _response(row)
