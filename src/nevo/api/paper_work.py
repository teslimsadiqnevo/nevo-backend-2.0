"""No-camera paper-work evidence, marked from approved steps without model judgment."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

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
    #: S138: the step as the child typed it, the step's prompt, and the
    #: expected answer. Null on work returned before 17 Dec.
    written: str | None = None
    prompt: str | None = None
    expected: str | None = None


class TypedPaperWorkResponse(CamelResponse):
    evidence_id: UUID
    #: S113: which check this was, so a list of returned work can be grouped.
    segment_id: UUID | None = None
    question_id: str | None = None
    #: S113: the teacher's note back, once sent. Null until then.
    teacher_note: str | None = None
    teacher_note_at: datetime | None = None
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
        segment_id=row.segment_id,
        question_id=row.question_id,
        teacher_note=row.teacher_note,
        teacher_note_at=row.teacher_note_at,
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


async def _returned_work(
    session: AsyncSession, student_id: UUID, lesson_id: UUID
) -> list[TypedPaperWorkResponse]:
    from sqlalchemy import select

    rows = await session.scalars(
        select(PaperWorkEvidence)
        .where(PaperWorkEvidence.student_id == student_id, PaperWorkEvidence.lesson_id == lesson_id)
        .order_by(PaperWorkEvidence.created_at)
    )
    return [_response(row) for row in rows]


@router.get(
    "/students/me/lessons/{lesson_id}/paper-work",
    response_model=list[TypedPaperWorkResponse],
)
async def my_returned_paper_work(
    lesson_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    consent: StudentLearningConsent = None,
) -> list[TypedPaperWorkResponse]:
    """S113: the child's own returned work on a lesson, with any note back."""

    del consent
    student = await actor_user(session, principal)
    if student.role.value != "student":
        raise HTTPException(403, detail={"code": "student_required"})
    return await _returned_work(session, student.id, lesson_id)


@router.get(
    "/students/{student_id}/lessons/{lesson_id}/paper-work",
    response_model=list[TypedPaperWorkResponse],
)
async def teacher_returned_paper_work(
    student_id: UUID,
    lesson_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> list[TypedPaperWorkResponse]:
    """S113: a child's returned paper work on one lesson, for their teacher.

    The marks per step, each with what the child typed and the expected line
    (S138). A photo is never stored at all (ADR 0009).
    """

    from nevo.api.product_common import require_teaching_access

    await require_teaching_access(session, principal, student_id)
    return await _returned_work(session, student_id, lesson_id)


class PaperWorkNoteWrite(BaseModel):
    model_config = CAMEL_CONFIG
    note: str = Field(min_length=1, max_length=1000)


@router.put(
    "/students/{student_id}/paper-work/{evidence_id}/note",
    response_model=TypedPaperWorkResponse,
)
async def send_paper_work_note(
    student_id: UUID,
    evidence_id: UUID,
    payload: PaperWorkNoteWrite,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> TypedPaperWorkResponse:
    """S113: "Send my note". A teacher of the child writes back on one piece
    of returned work; sending again replaces the note."""

    from datetime import UTC

    from nevo.api.product_common import require_teaching_access

    actor = await actor_user(session, principal)
    if actor.role.value != "teacher":
        raise HTTPException(403, detail={"code": "teacher_required"})
    await require_teaching_access(session, principal, student_id)
    row = await session.get(PaperWorkEvidence, evidence_id, with_for_update=True)
    if row is None or row.student_id != student_id:
        raise HTTPException(404, detail={"code": "paper_work_not_found"})
    row.teacher_note = payload.note.strip()
    row.teacher_note_by_user_id = actor.id
    row.teacher_note_at = datetime.now(UTC)
    await session.commit()
    await session.refresh(row)
    return _response(row)
