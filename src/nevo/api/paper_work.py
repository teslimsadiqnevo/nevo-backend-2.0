"""Paper-work evidence: typed steps, steps read from a photo, or no photo.

Every route marks against the approved steps the same way. A photo is read
once and never kept (ADR 0009): it arrives as the request body, is held in
memory for the read, and nothing here can put it anywhere.
"""

from datetime import datetime
from typing import Annotated, Any, Literal, cast
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.api.ai_gateway import AiGatewayDependency
from nevo.api.auth import PrincipalDependency
from nevo.api.casing import CAMEL_CONFIG
from nevo.api.consent import StudentLearningConsent
from nevo.api.dependencies import DatabaseSession
from nevo.api.product_common import actor_user
from nevo.api.response_models import CamelResponse
from nevo.db.models.paper_work import PaperWorkEvidence
from nevo.paper_work import service as paper_work_service

router = APIRouter(prefix="/api/v1", tags=["learning product"])


PaperSource = Literal["typed_no_camera", "photo", "no_photo"]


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
    status: Literal["matched", "needs_work", "no_photo"]
    marks: list[PaperStepMark]
    recorded_at: datetime
    #: True when every step matched: the server has recorded the check as
    #: passed, as a marked attempt like an online answer (S38, L94, L103).
    #: The app never decides this.
    counts_as_check_pass: bool = False
    #: no_photo: the child continued without one. For the teacher, a fact
    #: ("no photo for this check"), never that the child skipped (Lydia, 21 Dec).
    source: PaperSource = "typed_no_camera"


def _response(row: PaperWorkEvidence) -> TypedPaperWorkResponse:
    matched = paper_work_service.matched(row)
    no_photo = row.source == "no_photo"
    return TypedPaperWorkResponse(
        evidence_id=row.id,
        status="no_photo" if no_photo else "matched" if matched else "needs_work",
        source=cast(PaperSource, row.source),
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


def _work_errors(error: paper_work_service.PaperWorkError) -> HTTPException:
    codes: list[tuple[type[paper_work_service.PaperWorkError], int, str]] = [
        (paper_work_service.LessonWorkNotFound, 404, "lesson_work_not_found"),
        (paper_work_service.SubmissionConflict, 409, "paper_work_submission_conflict"),
        (paper_work_service.StepsNotApproved, 409, "paper_work_steps_not_approved"),
        (paper_work_service.StepsUnmarkable, 409, "paper_work_steps_unmarkable"),
        (paper_work_service.StepsOutOfOrder, 422, "paper_work_steps_out_of_order"),
    ]
    for kind, status, code in codes:
        if isinstance(error, kind):
            return HTTPException(status, detail={"code": code})
    return HTTPException(409, detail={"code": "paper_work_error"})


class PhotoPaperWorkResponse(CamelResponse):
    """What Nevo made of one photo. The photo itself is already gone."""

    #: type_instead: the safety check stopped the photo and would stop it every
    #: time. Offer typing, never another photo (Lydia, 26 Dec).
    outcome: Literal["person_in_photo", "unreadable", "type_instead", "keep_going", "read"]
    #: Lydia's words for the child (21, 23 and 26 Dec). A line break in message
    #: separates its two lines. heading is null only once the page is read.
    heading: str | None = None
    message: str | None = None
    #: Every outcome but read leaves the typed route and Continue without it
    #: open (ADR 0009: a refusal always leaves a way forward).
    typed_route_available: bool = True
    #: Only when read: the work, marked as typed work is.
    work: TypedPaperWorkResponse | None = None


PHOTO_KINDS = ("image/jpeg", "image/png", "image/webp")


@router.post(
    "/students/me/lessons/{lesson_id}/paper-work/photo",
    response_model=PhotoPaperWorkResponse,
    responses={
        503: {"description": "photo_reader_unavailable: Nevo failed, not the photo; send it again"}
    },
)
async def submit_paper_work_photo(
    lesson_id: UUID,
    request: Request,
    principal: PrincipalDependency,
    session: DatabaseSession,
    gateway: AiGatewayDependency,
    session_id: Annotated[UUID, Query(alias="sessionId")],
    segment_id: Annotated[UUID, Query(alias="segmentId")],
    question_id: Annotated[str, Query(alias="questionId", min_length=1, max_length=160)],
    client_submission_id: Annotated[UUID | None, Query(alias="clientSubmissionId")] = None,
    consent: StudentLearningConsent = None,
) -> PhotoPaperWorkResponse:
    """T5: the photo is the request body (image/jpeg, png or webp), held for
    the read and then gone. Nothing is kept but the lines Nevo read."""

    from nevo.domain.ai_gateway.entities import MAX_IMAGE_BYTES, ProviderImage
    from nevo.paper_work import photo

    del consent
    student = await actor_user(session, principal)
    if student.role.value != "student":
        raise HTTPException(403, detail={"code": "student_required"})
    kind = (request.headers.get("content-type") or "").split(";")[0].strip().lower()
    if kind not in PHOTO_KINDS:
        raise HTTPException(415, detail={"code": "photo_kind_not_accepted"})
    where: dict[str, Any] = {
        "lesson_id": lesson_id,
        "session_id": session_id,
        "segment_id": segment_id,
        "question_id": question_id,
        "client_submission_id": client_submission_id,
    }
    try:
        steps = await paper_work_service.photo_steps(session, student, **where)
    except paper_work_service.PaperWorkError as error:
        raise _work_errors(error) from error
    if isinstance(steps, PaperWorkEvidence):
        return PhotoPaperWorkResponse(
            outcome="read",
            message=photo.READ_LINE,
            typed_route_available=False,
            work=_response(steps),
        )
    held = bytearray()
    async for chunk in request.stream():
        held += chunk
        if len(held) > MAX_IMAGE_BYTES:
            raise HTTPException(413, detail={"code": "photo_too_large"})
    if not held:
        raise HTTPException(422, detail={"code": "photo_missing"})
    try:
        read = await photo.read_photo(
            gateway,
            student_id=student.id,
            image=ProviderImage(data=bytes(held), media_type=kind),
            steps=steps,
        )
    except photo.PhotoReaderUnavailable as error:
        raise HTTPException(503, detail={"code": "photo_reader_unavailable"}) from error
    finally:
        held.clear()
    if read.outcome == "person_in_photo":
        return PhotoPaperWorkResponse(
            outcome=read.outcome, heading=photo.PERSON_HEADING, message=photo.PERSON_LINE
        )
    if read.outcome == "keep_going":
        return PhotoPaperWorkResponse(
            outcome=read.outcome, heading=photo.KEEP_GOING_HEADING, message=photo.KEEP_GOING_LINE
        )
    if read.outcome == "unreadable":
        return PhotoPaperWorkResponse(
            outcome=read.outcome, heading=photo.UNREADABLE_HEADING, message=photo.UNREADABLE_LINE
        )
    if read.outcome == "type_instead":
        return PhotoPaperWorkResponse(
            outcome=read.outcome,
            heading=photo.TYPE_INSTEAD_HEADING,
            message=photo.TYPE_INSTEAD_LINE,
        )
    try:
        row = await paper_work_service.submit_typed_paper_work(
            session,
            student,
            steps=[(str(step.get("id")), read.written[str(step.get("id"))]) for step in steps],
            source="photo",
            **where,
        )
    except paper_work_service.PaperWorkError as error:
        raise _work_errors(error) from error
    await session.commit()
    await session.refresh(row)
    return PhotoPaperWorkResponse(
        outcome="read", message=photo.READ_LINE, typed_route_available=False, work=_response(row)
    )


class NoPhotoWrite(BaseModel):
    model_config = CAMEL_CONFIG
    session_id: UUID
    segment_id: UUID
    question_id: str = Field(min_length=1, max_length=160)
    client_submission_id: UUID | None = None


@router.post(
    "/students/me/lessons/{lesson_id}/paper-work/no-photo",
    status_code=204,
)
async def continue_without_a_photo(
    lesson_id: UUID,
    payload: NoPhotoWrite,
    principal: PrincipalDependency,
    session: DatabaseSession,
    consent: StudentLearningConsent = None,
) -> None:
    """Continue without it (Lydia, 21 Dec). The check is recorded as not
    completed; the teacher sees there is no photo for it. Nothing comes back
    for the child to see, and no confirmation is asked for first."""

    del consent
    student = await actor_user(session, principal)
    if student.role.value != "student":
        raise HTTPException(403, detail={"code": "student_required"})
    try:
        await paper_work_service.record_no_photo(
            session,
            student,
            lesson_id=lesson_id,
            session_id=payload.session_id,
            segment_id=payload.segment_id,
            question_id=payload.question_id,
            client_submission_id=payload.client_submission_id,
        )
    except paper_work_service.PaperWorkError as error:
        raise _work_errors(error) from error
    await session.commit()


async def _returned_work(
    session: AsyncSession, student_id: UUID, lesson_id: UUID, *, for_child: bool = False
) -> list[TypedPaperWorkResponse]:
    from sqlalchemy import select

    query = select(PaperWorkEvidence).where(
        PaperWorkEvidence.student_id == student_id, PaperWorkEvidence.lesson_id == lesson_id
    )
    if for_child:
        # The child sees nothing about continuing without a photo.
        query = query.where(PaperWorkEvidence.source != "no_photo")
    rows = await session.scalars(query.order_by(PaperWorkEvidence.created_at))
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
    return await _returned_work(session, student.id, lesson_id, for_child=True)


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
