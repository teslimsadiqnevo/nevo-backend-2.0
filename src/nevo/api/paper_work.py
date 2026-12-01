"""No-camera paper-work evidence, marked from approved steps without model judgment."""

from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.api.auth import PrincipalDependency
from nevo.api.casing import CAMEL_CONFIG
from nevo.api.consent import StudentLearningConsent
from nevo.api.dependencies import DatabaseSession
from nevo.api.lesson_review import approved_check_ids
from nevo.api.product_common import actor_user
from nevo.api.response_models import CamelResponse
from nevo.content_parsing.answers import answer_matches
from nevo.db.models.account import User
from nevo.db.models.content import LessonSegment
from nevo.db.models.paper_work import PaperWorkEvidence
from nevo.db.models.product import LessonQuestionAttempt
from nevo.db.models.signal_event import LessonSession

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


def _matched(row: PaperWorkEvidence) -> bool:
    return all(mark["matched"] for mark in row.marks)


def _response(row: PaperWorkEvidence) -> TypedPaperWorkResponse:
    matched = _matched(row)
    return TypedPaperWorkResponse(
        evidence_id=row.id,
        status="matched" if matched else "needs_work",
        marks=[PaperStepMark.model_validate(mark) for mark in row.marks],
        recorded_at=row.created_at,
        counts_as_check_pass=matched,
    )


async def _record_check_pass(
    session: AsyncSession,
    student: User,
    sitting: LessonSession,
    segment: LessonSegment,
    question: dict[str, object],
    row: PaperWorkEvidence,
) -> None:
    """The matched paper work is the check's pass, recorded as the check's attempt.

    The same record an online answer makes, marked here, so the comprehension
    gate, the help ladder and mastery treat it as they treat a correct
    answer. The typed answers themselves are not kept: the attempt's answer
    names the paper-work evidence it rests on instead.
    """

    from nevo.api.lesson_contracts import marking_key_version
    from nevo.intelligence.comprehension import note_attempt
    from nevo.intelligence.learning_runtime import apply_marked_attempt

    attempt_number = int(
        await session.scalar(
            select(func.coalesce(func.max(LessonQuestionAttempt.attempt_number), 0) + 1).where(
                LessonQuestionAttempt.session_id == sitting.id,
                LessonQuestionAttempt.question_id == row.question_id,
            )
        )
        or 1
    )
    attempt = LessonQuestionAttempt(
        student_id=student.id,
        lesson_id=sitting.lesson_id,
        session_id=sitting.id,
        question_id=row.question_id,
        segment_id=segment.id,
        source="checkpoint",
        attempt_number=attempt_number,
        question_snapshot={**question, "answeredOn": "typed_paper_work"},
        answer={"typedPaperWorkEvidenceId": str(row.id)},
        marking_key_version=marking_key_version(question),
        server_verified_at=datetime.now(UTC),
        correct=True,
        hint_count=0,
    )
    session.add(attempt)
    await session.flush()
    if not question.get("isMiniStep"):
        await note_attempt(session, sitting, segment, attempt)
    await apply_marked_attempt(session, student, attempt)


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
    sitting = await session.get(LessonSession, payload.session_id)
    segment = await session.get(LessonSegment, payload.segment_id)
    if (
        sitting is None
        or sitting.student_id != student.id
        or sitting.lesson_id != lesson_id
        or sitting.ended_at is not None
        or segment is None
        or segment.lesson_id != lesson_id
    ):
        raise HTTPException(404, detail={"code": "lesson_work_not_found"})
    if payload.client_submission_id:
        existing = await session.scalar(
            select(PaperWorkEvidence).where(
                PaperWorkEvidence.client_submission_id == payload.client_submission_id,
            )
        )
        if existing is not None:
            if (
                existing.student_id != student.id
                or existing.session_id != sitting.id
                or existing.segment_id != segment.id
                or existing.question_id != payload.question_id
            ):
                raise HTTPException(409, detail={"code": "paper_work_submission_conflict"})
            return _response(existing)
    from nevo.intelligence.comprehension import require_gate

    await require_gate(session, sitting, segment.sequence_order - 1)
    approved = await approved_check_ids(session, lesson_id)
    if (str(segment.id), payload.question_id) not in approved:
        raise HTTPException(409, detail={"code": "paper_work_steps_not_approved"})
    question = next(
        (
            item
            for item in segment.comprehension_checkpoints or []
            if str(item.get("id")) == payload.question_id
        ),
        None,
    )
    expected = question.get("guidedSteps") if question else None
    if not expected or question.get("guidedStepsReviewStatus") != "approved":
        raise HTTPException(409, detail={"code": "paper_work_steps_not_approved"})
    if any(step.get("answerKey") is None for step in expected):
        raise HTTPException(409, detail={"code": "paper_work_steps_unmarkable"})
    expected_ids = [str(step.get("id")) for step in expected]
    submitted_ids = [step.step_id for step in payload.steps]
    if submitted_ids != expected_ids:
        raise HTTPException(422, detail={"code": "paper_work_steps_out_of_order"})
    marks = [
        {"stepId": step.step_id, "matched": answer_matches(step.answer, expected[index]) is True}
        for index, step in enumerate(payload.steps)
    ]
    row = PaperWorkEvidence(
        student_id=student.id,
        session_id=sitting.id,
        lesson_id=lesson_id,
        segment_id=segment.id,
        question_id=payload.question_id,
        client_submission_id=payload.client_submission_id,
        marks=marks,
    )
    session.add(row)
    await session.flush()
    if _matched(row) and question is not None:
        await _record_check_pass(session, student, sitting, segment, question, row)
    await session.commit()
    await session.refresh(row)
    return _response(row)
