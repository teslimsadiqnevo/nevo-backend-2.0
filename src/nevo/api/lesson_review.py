"""The review a teacher has to perform before a lesson can be assigned.

The product told a teacher that parts of a lesson needed review and then gave
them nothing to review with: key points rendered as cards that could not be
opened, no source text behind them, and no accept, amend or remove anywhere.
Assignment stayed refused, which blocked the one action the product is sold
on.

Two rulings shape what is here. Only points Nevo could not ground in the
segment they came from are outstanding, so a teacher never clicks through a
whole lesson to assign it. And what a teacher writes is kept beside what Nevo
extracted rather than over it, so the screen can always show both.
"""

from collections.abc import Collection
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, cast
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from nevo.ai_gateway.errors import AiGatewayError
from nevo.ai_gateway.safety import POLICY_VERSION
from nevo.api.ai_gateway import AiGatewayDependency, public_ai_error
from nevo.api.auth import PrincipalDependency
from nevo.api.casing import CAMEL_CONFIG
from nevo.api.dependencies import DatabaseSession
from nevo.api.lesson_contracts import (
    CalculationMiniStep,
    GuidedCheckStep,
    checkpoint_payloads,
    depth_approved,
    explanation_reveals_answer,
)
from nevo.api.response_models import CamelResponse
from nevo.content_parsing.concept_names import readable_concept_name
from nevo.content_parsing.depth import DepthVariantError, _json_payload
from nevo.content_parsing.media_contracts import LessonMediaResponse
from nevo.db.models.content import Lesson, LessonKeyPoint, LessonSegment
from nevo.db.models.deferred_media import DeferredLessonMedia
from nevo.db.models.lesson_signoff import LessonReviewSignoff
from nevo.domain.ai_gateway.entities import AiGenerationRequest, AiRequestContext
from nevo.domain.ai_gateway.vocabulary import AiService
from nevo.domain.intelligence.vocabulary import KeyPointConfidence, KeyPointReviewState
from nevo.lesson_review import repositories, service
from nevo.lesson_review.service import (
    RESOLVED_STATES,  # noqa: F401 - re-exported: tests import it from this module
    _hash,
    _lesson_safety_context,
    money,
    set_approved,
)
from nevo.lesson_review.service import check_transfer_set as _check_transfer_set
from nevo.lesson_review.service import lesson_for_review as _lesson_for_review
from nevo.lesson_review.service import point_for_review as _point_for_review
from nevo.lesson_review.service import resolve as _resolve
from nevo.lesson_review.service import review_material as _review_material
from nevo.lesson_review.service import transfer_hash as _transfer_hash
from nevo.lesson_review.service import transfer_question as _transfer_question
from nevo.lesson_review.service import transfer_set as _transfer_set
from nevo.lesson_review.service import write_through as _write_through
from nevo.lesson_review.wiring import LessonForReview

router = APIRouter(prefix="/api/v1", tags=["learning product"])

#: outstanding_key_points moved into the service layer; re-exported here
#: because other modules (and the tests) still import it as
#: ``nevo.api.lesson_review.outstanding_key_points``. review_complete_map
#: stays defined below, inline - see the note above _current_signoff.
outstanding_key_points = service.outstanding_key_points


class KeyPointResponse(CamelResponse):
    """One key point, and everything the card needs when it is expanded."""

    id: UUID
    segment_id: UUID
    segment_title: str | None
    position: int
    #: What the lesson says now: the teacher's wording where they wrote one.
    text: str
    #: What Nevo read, kept even after a teacher rewrites it.
    extracted_text: str
    #: The teacher's wording, or null if they have not written one.
    amended_text: str | None
    #: The segment text this was drawn from, as it was when it was drawn.
    source_text: str
    confidence: KeyPointConfidence
    review_state: KeyPointReviewState
    #: True while this point is what stands between the lesson and a class.
    outstanding: bool
    resolved_at: datetime | None
    resolved_by: UUID | None


class ReviewSignoffResponse(CamelResponse):
    id: UUID
    kind: Literal["key_points", "rewrites", "guided_steps", "checks", "calculation_parts"]
    approved_by: UUID | None
    approved_by_name: str
    approved_at: datetime
    content_hash: str
    current: bool


class GuidedStepsReviewItem(CamelResponse):
    segment_id: UUID
    segment_title: str | None
    question_id: str
    question_prompt: str
    question_answer_type: str | None = None
    question_options: list[dict[str, object]] = Field(default_factory=list)
    question_answer_key: object | None = None
    review_status: Literal["pending_review", "approved"]
    guided_questions: list[str] = Field(default_factory=list)
    steps: list[GuidedCheckStep]
    answer_leakage_step_ids: list[str] = Field(default_factory=list)


class CalculationPartsReviewItem(CamelResponse):
    segment_id: UUID
    segment_title: str | None
    step_id: str
    prompt: str
    parts: list[str]
    review_status: Literal["pending_review", "approved"]


class CheckReviewItem(CamelResponse):
    segment_id: UUID | None
    scope: Literal["checkpoint", "assessment"] = "checkpoint"
    segment_title: str | None
    question_id: str
    concept_id: UUID | None = None
    concept_name: str | None = None
    question_prompt: str
    question_answer_type: str
    question_options: list[dict[str, object]] = Field(default_factory=list)
    question_answer_key: object
    mastery_level: Literal["knowledge", "application", "analysis"] | None = None
    #: Who wrote the answer. "person" means it was found in the teacher's own
    #: file; "nevo" means the parser wrote it. With
    #: masteryLevelAuthoredBy this separates the three cases the review has to
    #: show differently: a check that is entirely the teacher's, one that is
    #: theirs with a level Nevo picked, and one Nevo wrote outright. The
    #: screen could not tell the second from the third.
    authored_by: Literal["person", "nevo"] = "nevo"
    mastery_level_authored_by: Literal["person", "nevo"] | None = None
    transfer_kind: str | None = None
    transfer_context: str | None = None
    source_segment_id: UUID | None = None
    teacher_reviewed: bool = False
    markable: bool = True


class FlaggedRewrite(CamelResponse):
    segment_id: UUID
    variant: Literal["simplified", "expanded"]
    note: str | None = None
    flagged_by: UUID | None = None
    flagged_by_name: str | None = None
    flagged_at: datetime | None = None


class LessonReviewResponse(CamelResponse):
    lesson_id: UUID
    title: str
    outstanding_count: int
    key_point_count: int
    ready_to_assign: bool
    #: Which review steps are still outstanding, in the order the review
    #: screen presents them. A teacher told only that they cannot assign does
    #: not know whether it is pictures, checks or rewrites. Lydia's ruling of
    #: 7 November: the refusal has to say which.
    outstanding_review_steps: list[str] = Field(default_factory=list)
    key_points: list[KeyPointResponse]
    key_points_content_hash: str = ""
    rewrites_content_hash: str = ""
    key_point_approval: ReviewSignoffResponse | None = None
    rewrite_approval: ReviewSignoffResponse | None = None
    guided_steps_approval: ReviewSignoffResponse | None = None
    calculation_parts_approval: ReviewSignoffResponse | None = None
    calculation_parts_content_hash: str = ""
    calculation_parts: list[CalculationPartsReviewItem] = Field(default_factory=list)
    checks_approval: ReviewSignoffResponse | None = None
    checks_content_hash: str = ""
    checks: list[CheckReviewItem] = Field(default_factory=list)
    guided_steps_content_hash: str = ""
    guided_steps: list[GuidedStepsReviewItem] = Field(default_factory=list)
    pending_guided_step_count: int = 0
    missing_key_point_segment_ids: list[UUID] = Field(default_factory=list)
    rewrite_count: int = 0
    pending_rewrite_count: int = 0
    #: S115: rewrites flagged for a closer look. While any is here,
    #: approve-all answers 409 rewrite_flagged.
    flagged_rewrites: list[FlaggedRewrite] = Field(default_factory=list)
    review_complete: bool = False
    media: LessonMediaResponse | None = None


class GuidedStepsBulkReviewRequest(BaseModel):
    model_config = CAMEL_CONFIG

    expected_content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class GuidedReaskWrite(BaseModel):
    model_config = CAMEL_CONFIG
    reask_prompt: str = Field(min_length=8, max_length=500)


@router.put(
    "/lessons/{lesson_id}/segments/{segment_id}/guided-steps/{step_id}/reask",
    response_model=LessonReviewResponse,
)
async def write_guided_reask(
    lesson_id: UUID,
    segment_id: UUID,
    step_id: str,
    payload: GuidedReaskWrite,
    principal: PrincipalDependency,
    session: DatabaseSession,
    gateway: AiGatewayDependency,
) -> LessonReviewResponse:
    lesson, actor = await _lesson_for_review(session, principal, lesson_id)
    segment = await repositories.get_segment(session, segment_id, for_update=True)
    if segment is None or segment.lesson_id != lesson.id:
        raise HTTPException(404, detail={"code": "lesson_section_not_found"})
    text = " ".join(payload.reask_prompt.split())
    try:
        await gateway.safety_guard.check(
            text,
            phase="lesson_source",
            lesson_context=_lesson_safety_context(
                lesson, segment, review_status="teacher_edit_pending"
            ),
            context=AiRequestContext(
                requester_user_id=actor.id,
                school_id=actor.school_id,
                student_id=None,
            ),
        )
    except AiGatewayError as error:
        raise public_ai_error(error, audience="teacher") from error
    checkpoints = [dict(question) for question in segment.comprehension_checkpoints or []]
    changed = False
    for question in checkpoints:
        steps = [
            dict(step)
            for step in (question.get("pendingGuidedSteps") or question.get("guidedSteps") or [])
        ]
        for step in steps:
            if str(step.get("id")) != step_id:
                continue
            if explanation_reveals_answer({**step, "explanation": text}):
                raise HTTPException(422, detail={"code": "reask_reveals_answer"})
            step["reaskPrompt"] = text
            question["pendingGuidedSteps"] = steps
            question["guidedStepsReviewStatus"] = "pending_review"
            changed = True
            break
        if changed:
            break
    if not changed:
        raise HTTPException(404, detail={"code": "guided_step_not_found"})
    segment.comprehension_checkpoints = checkpoints
    await _invalidate_signoffs(session, lesson.id, "guided_steps")
    await session.commit()
    return await _review_result(session, lesson)


class CalculationPartsGenerationResponse(CamelResponse):
    lesson_id: UUID
    generated_step_count: int
    input_tokens: int
    output_tokens: int
    estimated_cost_usd: str
    review: "LessonReviewResponse"


class CalculationSupportWrite(BaseModel):
    model_config = CAMEL_CONFIG

    concept_explanation: str | None = Field(default=None, min_length=12, max_length=1000)
    mini_steps: list[CalculationMiniStep] = Field(default_factory=list, max_length=8)

    @model_validator(mode="after")
    def has_support(self):
        if not self.concept_explanation and not self.mini_steps:
            raise ValueError("Provide a concept explanation or answerable mini-steps")
        ids = [item.id for item in self.mini_steps]
        if len(ids) != len(set(ids)):
            raise ValueError("Mini-step IDs must be unique within the step")
        return self


class CalculationSupportResponse(CamelResponse):
    lesson_id: UUID
    segment_id: UUID
    step_id: str
    approved_by: UUID
    approved_at: datetime


@router.put(
    "/lessons/{lesson_id}/segments/{segment_id}/calculation-steps/{step_id}/support",
    response_model=CalculationSupportResponse,
)
async def write_calculation_support(
    lesson_id: UUID,
    segment_id: UUID,
    step_id: str,
    payload: CalculationSupportWrite,
    lesson_actor: LessonForReview,
    session: DatabaseSession,
    gateway: AiGatewayDependency,
) -> CalculationSupportResponse:
    lesson, actor = lesson_actor
    segment, approved_at = await service.write_calculation_support(
        session, gateway, lesson, actor, segment_id, step_id, payload
    )
    return CalculationSupportResponse(
        lesson_id=lesson.id,
        segment_id=segment.id,
        step_id=step_id,
        approved_by=actor.id,
        approved_at=approved_at,
    )


class TransferGenerationRequest(BaseModel):
    model_config = CAMEL_CONFIG
    concept_id: UUID


class CheckLevelWrite(BaseModel):
    model_config = CAMEL_CONFIG
    scope: Literal["checkpoint", "assessment"]
    segment_id: UUID | None = None
    mastery_level: Literal["knowledge", "application", "analysis"]


@router.put("/lessons/{lesson_id}/checks/{question_id}/level", response_model=LessonReviewResponse)
async def set_check_level(
    lesson_id: UUID,
    question_id: str,
    payload: CheckLevelWrite,
    principal: PrincipalDependency,
    session: DatabaseSession,
):
    """A teacher corrects an inferred level without changing the held answer."""
    lesson, _actor = await _lesson_for_review(session, principal, lesson_id)
    if payload.scope == "checkpoint":
        if payload.segment_id is None:
            raise HTTPException(422, detail={"code": "segment_id_required"})
        owner = await repositories.get_segment_in_lesson(
            session, lesson.id, payload.segment_id, for_update=True
        )
        if owner is None:
            raise HTTPException(404, detail={"code": "lesson_segment_not_found"})
        questions = list(owner.comprehension_checkpoints or [])
    else:
        if payload.segment_id is not None:
            raise HTTPException(422, detail={"code": "assessment_has_no_segment"})
        owner = await repositories.get_lesson(session, lesson.id, for_update=True)
        questions = list(owner.assessment or [])
    match = next(
        (index for index, item in enumerate(questions) if str(item.get("id")) == question_id), None
    )
    if match is None:
        raise HTTPException(404, detail={"code": "lesson_question_not_found"})
    question = dict(questions[match])
    if question.get("answerKey") is None:
        raise HTTPException(409, detail={"code": "unmarkable_question"})
    checkpoint_payloads([question], segment_key="level-review", strict=True)
    signed_off = await _current_checks_signoff(session, lesson)
    question["masteryLevel"] = payload.mastery_level
    question["masteryLevelAuthoredBy"] = "person"
    questions[match] = question
    if payload.scope == "checkpoint":
        owner.comprehension_checkpoints = questions
    else:
        owner.assessment = questions
    # S39. A level change keeps the checks sign-off (SCRUM-308): it used to
    # invalidate it here, which withdrew every check on a live lesson from
    # pupils mid-use. Only the level changed, so the sign-off is carried onto
    # the new material. That matters when the question is one a teacher
    # wrote: it was in the signed material only because Nevo had inferred its
    # level, so setting the level takes it out and changes the hash.
    if signed_off is not None:
        await session.flush()
        material, _ = _checks_material(await _lesson_segments(session, lesson.id), lesson)
        signed = checks_signoff_material(material)
        if signed_off.content_hash not in checks_signoff_hashes(material):
            signed_off.content_hash = _hash(signed)
            signed_off.content_snapshot = signed
    forget_approvals(session, lesson.id)
    await session.commit()
    return await _review_result(session, lesson)


class CheckAnswerWrite(BaseModel):
    """A teacher's correction of the answer Nevo marks a check against (S79)."""

    model_config = CAMEL_CONFIG
    scope: Literal["checkpoint", "assessment"]
    segment_id: UUID | None = None
    #: In the shape the check's answerType takes: one option value for
    #: single choice, a list for multiple choice, a number or text otherwise.
    answer_key: str | int | float | bool | list[str | int | float | bool] = Field(alias="answerKey")
    #: Other wordings that count as right, for a typed answer. Omitted keeps
    #: the ones the check has.
    accepted_answers: list[str] | None = Field(default=None, alias="acceptedAnswers", max_length=30)


@router.put(
    "/lessons/{lesson_id}/checks/{question_id}/answer",
    response_model=LessonReviewResponse,
    responses={
        404: {"description": "lesson_segment_not_found or lesson_question_not_found"},
        422: {"description": "answer_does_not_fit: the answer does not suit the check's type"},
    },
)
async def set_check_answer(
    lesson_id: UUID,
    question_id: str,
    payload: CheckAnswerWrite,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> LessonReviewResponse:
    """A teacher changes the answer a check is marked against (S79).

    Unlike a level, the answer is what Nevo marks a child against, so the
    checks sign-off lapses and the lesson's checks need approving again, as
    for any other change to them. Attempts already marked keep the mark they
    were given; the new answer applies from the next attempt.
    """
    lesson, _actor = await _lesson_for_review(session, principal, lesson_id)
    if payload.scope == "checkpoint":
        if payload.segment_id is None:
            raise HTTPException(422, detail={"code": "segment_id_required"})
        segment_row = await repositories.get_segment_in_lesson(
            session, lesson.id, payload.segment_id, for_update=True
        )
        if segment_row is None:
            raise HTTPException(404, detail={"code": "lesson_segment_not_found"})
        questions = list(segment_row.comprehension_checkpoints or [])
    else:
        if payload.segment_id is not None:
            raise HTTPException(422, detail={"code": "assessment_has_no_segment"})
        lesson_row = await repositories.get_lesson(session, lesson.id, for_update=True)
        if lesson_row is None:
            raise HTTPException(404, detail="Lesson not found")
        questions = list(lesson_row.assessment or [])
    match = next(
        (index for index, item in enumerate(questions) if str(item.get("id")) == question_id), None
    )
    if match is None:
        raise HTTPException(404, detail={"code": "lesson_question_not_found"})
    question = dict(questions[match])
    question["answerKey"] = payload.answer_key
    if payload.accepted_answers is not None:
        question["acceptedAnswers"] = payload.accepted_answers
    question["answerAuthoredBy"] = "person"
    options = {
        str(option.get("value"))
        for option in cast(list[object], question.get("options") or [])
        if isinstance(option, dict)
    }
    keys = payload.answer_key if isinstance(payload.answer_key, list) else [payload.answer_key]
    try:
        if options and not {str(key) for key in keys} <= options:
            raise ValueError("answer is not one of the check's options")
        checkpoint_payloads([question], segment_key="answer-review", strict=True)
    except ValueError as error:
        raise HTTPException(
            422,
            detail={
                "code": "answer_does_not_fit",
                "message": "That answer does not suit this check. Choose one of its options.",
            },
        ) from error
    questions[match] = question
    if payload.scope == "checkpoint":
        cast(LessonSegment, segment_row).comprehension_checkpoints = questions
    else:
        cast(Lesson, lesson_row).assessment = questions
    forget_approvals(session, lesson.id)
    await session.commit()
    result: LessonReviewResponse = await _review_result(session, lesson)
    return result


class TransferGenerationResponse(CamelResponse):
    lesson_id: UUID
    concept_id: UUID
    generated_count: int
    input_tokens: int
    output_tokens: int
    estimated_cost_usd: str
    ai_call_id: UUID
    review: "LessonReviewResponse"


class ClassPracticalWrite(BaseModel):
    model_config = CAMEL_CONFIG
    suitable: bool
    materials: list[str] = Field(default_factory=list, max_length=16)
    requirements: list[str] = Field(default_factory=list, max_length=12)

    @field_validator("materials", "requirements")
    @classmethod
    def bounded_entries(cls, entries):
        clean = [entry.strip() for entry in entries]
        if any(not entry or len(entry) > 240 for entry in clean):
            raise ValueError("Each entry must contain 1 to 240 characters")
        return clean


class ClassPracticalResponse(CamelResponse):
    lesson_id: UUID
    segment_id: UUID
    suitable: bool
    materials: list[str]
    requirements: list[str]
    safety: str | None
    approved_by: UUID
    approved_at: datetime


@router.put(
    "/lessons/{lesson_id}/segments/{segment_id}/class-practical",
    response_model=ClassPracticalResponse,
)
async def approve_class_practical(
    lesson_id: UUID,
    segment_id: UUID,
    payload: ClassPracticalWrite,
    lesson_actor: LessonForReview,
    session: DatabaseSession,
    gateway: AiGatewayDependency,
) -> ClassPracticalResponse:
    lesson, actor = lesson_actor
    record = await service.approve_class_practical(
        session, gateway, lesson, actor, segment_id, payload
    )
    return ClassPracticalResponse(lesson_id=lesson.id, **record)


class ClassPracticalEntry(CamelResponse):
    lesson_id: UUID
    lesson_title: str
    segment_id: UUID
    segment_title: str | None
    suitable: bool
    materials: list[str]
    requirements: list[str]
    safety: str | None
    approved_by: UUID
    approved_at: datetime


class ClassPracticalsResponse(CamelResponse):
    class_id: UUID
    #: Every recorded decision on the lessons this class has, suitable or
    #: not, in lesson then section order.
    practicals: list[ClassPracticalEntry]


@router.get(
    "/classes/{class_id}/practicals",
    response_model=ClassPracticalsResponse,
    responses={
        403: {"description": "Not a teacher or school administrator"},
        404: {"description": "Class not found, or not one of this teacher's classes"},
    },
)
async def class_practicals(
    class_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> ClassPracticalsResponse:
    """The class practicals on the lessons a class has (C26, S63 part 1).

    A practical is saved on the lesson section (PUT .../segments/{id}/
    class-practical), not on a class: one decision covers every class that
    is given that lesson. This read gathers, for one class, the decisions on
    the lessons it has open (assigned to the class, or to any child in it,
    and not cancelled).
    """
    rows = await service.class_practicals_rows(session, principal, class_id)
    practicals = []
    for lesson, segment in rows:
        record = (segment.interactive_variant or {}).get("classPractical")
        if not isinstance(record, dict):
            continue
        practicals.append(
            ClassPracticalEntry(
                lesson_id=lesson.id,
                lesson_title=lesson.title,
                segment_id=segment.id,
                segment_title=segment.title,
                suitable=bool(record.get("suitable")),
                materials=list(record.get("materials") or []),
                requirements=list(record.get("requirements") or []),
                safety=record.get("safety"),
                approved_by=record["approvedBy"],
                approved_at=record["approvedAt"],
            )
        )
    return ClassPracticalsResponse(class_id=class_id, practicals=practicals)


TRANSFER_KINDS = ("application_a", "application_b", "comparison", "judgement")


@router.post(
    "/lessons/{lesson_id}/transfer-items/generate",
    response_model=TransferGenerationResponse,
)
async def generate_transfer_items(
    lesson_id: UUID,
    payload: TransferGenerationRequest,
    principal: PrincipalDependency,
    session: DatabaseSession,
    gateway: AiGatewayDependency,
):
    """Generate one bounded, review-required transfer set for a lesson concept."""
    lesson, actor = await _lesson_for_review(session, principal, lesson_id)
    concept = await repositories.get_concept(session, payload.concept_id)
    if concept is None or concept.school_id != lesson.school_id:
        raise HTTPException(404, detail={"code": "lesson_concept_not_found"})
    existing = [
        item
        for item in lesson.assessment or []
        if item.get("transferKind") and str(item.get("conceptId")) == str(concept.id)
    ]
    if existing:
        raise HTTPException(409, detail={"code": "transfer_items_exist"})
    segments = await repositories.list_segments_by_concept(session, lesson.id, concept.id)
    if not segments:
        raise HTTPException(409, detail={"code": "concept_has_no_source_section"})
    source = "\n\n".join(segment.body for segment in segments)[:12000]
    segment_id = segments[0].id
    concept_name = readable_concept_name(concept.name)
    await session.commit()
    try:
        result = await gateway.generate(
            AiGenerationRequest(
                requester_user_id=actor.id,
                lesson_safety_context=_lesson_safety_context(
                    lesson, segments[0], review_status="generation_pending_review"
                ),
                service=AiService.LESSON_GENERATION,
                prompt_name="content_transfer.default",
                variables={"concept_name": concept_name, "source_text": source},
                max_output_tokens=4096,
                timeout_seconds=90,
                json_output=True,
            )
        )
    except AiGatewayError as error:
        raise public_ai_error(error, audience="teacher") from error
    if result.fallback_used or result.stop_reason == "max_tokens":
        raise HTTPException(503, detail={"code": "transfer_generation_unavailable"})
    try:
        rows = _json_payload(result.text)["items"]
        # Judgement, not diagnosis: SCRUM-295. The old name suggested a
        # separate diagnostic measurement when it is a fourth marked
        # question like the other three.
        kinds = {"application_a", "application_b", "comparison", "judgement"}
        if (
            not isinstance(rows, list)
            or len(rows) != 4
            or {row.get("kind") for row in rows if isinstance(row, dict)} != kinds
        ):
            raise ValueError("Expected four distinct transfer kinds")
        questions = [
            _transfer_question(row, lesson_id, concept, concept_name, segment_id) for row in rows
        ]
        _check_transfer_set(questions)
    except (KeyError, TypeError, ValueError, DepthVariantError) as error:
        raise HTTPException(502, detail={"code": "transfer_generation_invalid_output"}) from error
    lesson = await repositories.get_lesson(session, lesson_id, for_update=True)
    if any(
        item.get("transferKind") and str(item.get("conceptId")) == str(concept.id)
        for item in lesson.assessment or []
    ):
        raise HTTPException(409, detail={"code": "transfer_items_exist"})
    lesson.assessment = [*(lesson.assessment or []), *questions]
    await _invalidate_signoffs(session, lesson.id, "checks")
    await session.commit()
    audit = await repositories.get_ai_gateway_call(session, result.call_id)
    return TransferGenerationResponse(
        lesson_id=lesson_id,
        concept_id=concept.id,
        generated_count=len(questions),
        input_tokens=result.input_tokens,
        output_tokens=result.output_tokens,
        estimated_cost_usd=money(audit.estimated_cost_usd if audit else 0),
        ai_call_id=result.call_id,
        review=await _review_result(session, lesson),
    )


class TransferSetItem(CamelResponse):
    question_id: str
    kind: Literal["application_a", "application_b", "comparison", "judgement"]
    #: Covered by a set approval that still matches the item as it stands.
    approved: bool


class TransferSetResponse(CamelResponse):
    lesson_id: UUID
    concept_id: UUID
    #: Every item in the set is approved: one approval covers the set (C25).
    approved: bool
    items: list[TransferSetItem]
    review: "LessonReviewResponse"


async def _transfer_set_response(
    session: AsyncSession, lesson: Lesson, concept_id: UUID
) -> TransferSetResponse:
    items = _transfer_set(lesson, concept_id)
    rows = [
        TransferSetItem(
            question_id=str(item["id"]), kind=item["transferKind"], approved=set_approved(item)
        )
        for item in sorted(items, key=lambda item: TRANSFER_KINDS.index(item["transferKind"]))
    ]
    return TransferSetResponse(
        lesson_id=lesson.id,
        concept_id=concept_id,
        approved=bool(rows) and all(row.approved for row in rows),
        items=rows,
        review=await _review_result(session, lesson),
    )


@router.put(
    "/lessons/{lesson_id}/transfer-items/{concept_id}/approval",
    response_model=TransferSetResponse,
    responses={
        404: {"description": "transfer_set_not_found"},
        409: {"description": "transfer_set_incomplete: the set does not have all four parts"},
    },
)
async def approve_transfer_set(
    lesson_id: UUID,
    concept_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> TransferSetResponse:
    """One approval covers the set (C25, S40).

    The teacher stands behind all four parts at once. The approval is kept
    on each item with a hash of what it says, so changing any part later
    lapses that part's approval and nothing else.
    """
    lesson, actor = await _lesson_for_review(session, principal, lesson_id)
    items = _transfer_set(lesson, concept_id)
    if not items:
        raise HTTPException(404, detail={"code": "transfer_set_not_found"})
    if {item["transferKind"] for item in items} != set(TRANSFER_KINDS):
        raise HTTPException(409, detail={"code": "transfer_set_incomplete"})
    at = datetime.now(UTC).isoformat()
    lesson.assessment = [
        {
            **item,
            "setApproval": {
                "approvedBy": str(actor.id),
                "approvedAt": at,
                "contentHash": _transfer_hash(item),
            },
        }
        if item in items
        else item
        for item in lesson.assessment or []
    ]
    await session.commit()
    return await _transfer_set_response(session, lesson, concept_id)


@router.post(
    "/lessons/{lesson_id}/transfer-items/{concept_id}/{kind}/replace",
    response_model=TransferSetResponse,
    responses={
        404: {"description": "transfer_item_not_found"},
        502: {
            "description": (
                "transfer_generation_invalid_output, or transfer_pairing_invalid when the "
                "new part does not pair with the rest (contexts too alike, or a repeat)"
            )
        },
        503: {"description": "transfer_generation_unavailable"},
    },
)
async def replace_transfer_item(
    lesson_id: UUID,
    concept_id: UUID,
    kind: Literal["application_a", "application_b", "comparison", "judgement"],
    principal: PrincipalDependency,
    session: DatabaseSession,
    gateway: AiGatewayDependency,
) -> TransferSetResponse:
    """Change one (C25, S40): a new version of one part of the set.

    The part is generated again, re-checked against the three it is kept
    with (the two applications must still be in different contexts, and no
    part may repeat another), and reopened: its approval lapses while the
    other three keep theirs, so the set reads approved again only after the
    teacher approves it. Nothing changes if the new part does not pair.
    """
    lesson, actor = await _lesson_for_review(session, principal, lesson_id)
    items = _transfer_set(lesson, concept_id)
    current = next((item for item in items if item["transferKind"] == kind), None)
    concept = await repositories.get_concept(session, concept_id)
    if current is None or concept is None:
        raise HTTPException(404, detail={"code": "transfer_item_not_found"})
    segments = await repositories.list_segments_by_concept(session, lesson.id, concept.id)
    if not segments:
        raise HTTPException(409, detail={"code": "concept_has_no_source_section"})
    source = "\n\n".join(segment.body for segment in segments)[:12000]
    concept_name = readable_concept_name(concept.name)
    await session.commit()
    try:
        result = await gateway.generate(
            AiGenerationRequest(
                requester_user_id=actor.id,
                lesson_safety_context=_lesson_safety_context(
                    lesson, segments[0], review_status="generation_pending_review"
                ),
                service=AiService.LESSON_GENERATION,
                prompt_name="content_transfer.default",
                variables={"concept_name": concept_name, "source_text": source},
                max_output_tokens=4096,
                timeout_seconds=90,
                json_output=True,
            )
        )
    except AiGatewayError as error:
        raise public_ai_error(error, audience="teacher") from error
    if result.fallback_used or result.stop_reason == "max_tokens":
        raise HTTPException(503, detail={"code": "transfer_generation_unavailable"})
    try:
        rows = _json_payload(result.text)["items"]
        row = next(row for row in rows if isinstance(row, dict) and row.get("kind") == kind)
        replacement = _transfer_question(
            row,
            lesson_id,
            concept,
            concept_name,
            UUID(str(current.get("sourceSegmentId") or segments[0].id)),
        )
    except (KeyError, TypeError, ValueError, StopIteration, DepthVariantError) as error:
        raise HTTPException(502, detail={"code": "transfer_generation_invalid_output"}) from error
    try:
        _check_transfer_set(
            [replacement if item is current else item for item in items],
        )
    except (KeyError, ValueError) as error:
        raise HTTPException(502, detail={"code": "transfer_pairing_invalid"}) from error
    lesson = await repositories.get_lesson(session, lesson_id, for_update=True)
    lesson.assessment = [
        replacement
        if item.get("transferKind") == kind and str(item.get("conceptId")) == str(concept_id)
        else item
        for item in lesson.assessment or []
    ]
    await _invalidate_signoffs(session, lesson.id, "checks")
    await session.commit()
    return await _transfer_set_response(session, lesson, concept_id)


@router.post(
    "/lessons/{lesson_id}/calculation-parts/generate",
    response_model=CalculationPartsGenerationResponse,
)
async def generate_calculation_parts(
    lesson_id: UUID,
    lesson_actor: LessonForReview,
    session: DatabaseSession,
    gateway: AiGatewayDependency,
):
    lesson, actor = lesson_actor
    generated, tokens_in, tokens_out, cost = await service.generate_calculation_parts(
        session, gateway, lesson, actor
    )
    return CalculationPartsGenerationResponse(
        lesson_id=lesson.id,
        generated_step_count=generated,
        input_tokens=tokens_in,
        output_tokens=tokens_out,
        estimated_cost_usd=money(cost),
        review=await _review_result(session, lesson),
    )


@router.post(
    "/lessons/{lesson_id}/calculation-parts/approve-all",
    response_model=LessonReviewResponse,
)
async def approve_calculation_parts(
    lesson_id: UUID,
    payload: GuidedStepsBulkReviewRequest,
    lesson_actor: LessonForReview,
    session: DatabaseSession,
):
    lesson, actor = lesson_actor
    await service.approve_calculation_parts(session, lesson, actor, payload)
    return await _review_result(session, lesson)


class KeyPointAmendment(BaseModel):
    model_config = CAMEL_CONFIG

    text: Annotated[str, Field(min_length=1, max_length=400)]


def _view(point: LessonKeyPoint, segment_title: str | None) -> KeyPointResponse:
    return KeyPointResponse(
        id=point.id,
        segment_id=point.segment_id,
        segment_title=segment_title,
        position=point.position,
        text=point.text,
        extracted_text=point.extracted_text,
        amended_text=point.amended_text,
        source_text=point.source_text,
        confidence=point.confidence,
        review_state=point.review_state,
        outstanding=point.review_state is KeyPointReviewState.UNSURE,
        resolved_at=point.resolved_at,
        resolved_by=point.resolved_by,
    )


def _review(
    lesson: Lesson,
    rows: list[tuple[LessonKeyPoint, str | None]],
) -> LessonReviewResponse:
    views = [_view(point, title) for point, title in rows]
    outstanding = sum(1 for view in views if view.outstanding)
    return LessonReviewResponse(
        lesson_id=lesson.id,
        title=lesson.title,
        outstanding_count=outstanding,
        key_point_count=len(views),
        ready_to_assign=outstanding == 0,
        key_points=views,
    )


@router.get("/lessons/{lesson_id}/review", response_model=LessonReviewResponse)
async def read_lesson_review(
    lesson_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> LessonReviewResponse:
    """Everything the lesson page's needs-review state renders.

    One read rather than one per card: the screen shows the cards and the
    remaining count together, and a teacher opening a card should not cost a
    request to find out what Nevo read.
    """

    lesson, _ = await _lesson_for_review(session, principal, lesson_id)
    return await _review_result(session, lesson)


@router.post(
    "/lessons/{lesson_id}/key-points/{key_point_id}/accept",
    response_model=LessonReviewResponse,
    deprecated=True,
)
async def accept_key_point(
    lesson_id: UUID,
    key_point_id: UUID,
    lesson_actor: LessonForReview,
    session: DatabaseSession,
) -> LessonReviewResponse:
    """A teacher read the point and let it stand."""

    lesson, actor = lesson_actor
    await service.accept_key_point(session, lesson, actor, key_point_id)
    return await _review_result(session, lesson)


@router.patch(
    "/lessons/{lesson_id}/key-points/{key_point_id}",
    response_model=LessonReviewResponse,
)
async def amend_key_point(
    lesson_id: UUID,
    key_point_id: UUID,
    payload: KeyPointAmendment,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> LessonReviewResponse:
    """A teacher rewrote the point.

    The new wording goes in the segment the child reads as well, because a key
    point a teacher corrected and a child still sees the old version of is
    worse than no correction.
    """

    lesson, actor = await _lesson_for_review(session, principal, lesson_id)
    point = await _point_for_review(session, lesson, key_point_id)
    if point.text != payload.text.strip():
        await _invalidate_signoffs(session, lesson.id, "key_points")
    point.amended_text = payload.text.strip()
    _resolve(point, state=KeyPointReviewState.AMENDED, actor=actor)
    await _write_through(session, point)
    await session.commit()
    return await _review_result(session, lesson)


@router.delete(
    "/lessons/{lesson_id}/key-points/{key_point_id}",
    response_model=LessonReviewResponse,
)
async def remove_key_point(
    lesson_id: UUID,
    key_point_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> LessonReviewResponse:
    """A teacher took the point out of the lesson.

    The row stays, marked removed. A deleted row would lose the fact that Nevo
    read something a teacher rejected, which is the record that says whether
    the parser is getting better.
    """

    lesson, actor = await _lesson_for_review(session, principal, lesson_id)
    point = await _point_for_review(session, lesson, key_point_id)
    if point.review_state != KeyPointReviewState.REMOVED:
        await _invalidate_signoffs(session, lesson.id, "key_points")
    _resolve(point, state=KeyPointReviewState.REMOVED, actor=actor)
    await _write_through(session, point)
    await session.commit()
    return await _review_result(session, lesson)


class BulkReviewRequest(BaseModel):
    model_config = CAMEL_CONFIG

    expected_content_hash: str = Field(pattern=r"^[a-f0-9]{64}$")


class MissingKeyPointWrite(BaseModel):
    model_config = CAMEL_CONFIG

    action: Literal["add", "omit"]
    text: str | None = Field(default=None, max_length=400)

    @model_validator(mode="after")
    def valid_text(self):
        self.text = self.text.strip() if self.text is not None else None
        if self.action == "add" and not self.text:
            raise ValueError("Write a key point before adding it.")
        if self.action == "omit" and self.text:
            raise ValueError("Omitting a key point does not take text.")
        return self


class RewriteEdit(BaseModel):
    body: str = Field(min_length=1, max_length=50000)

    @field_validator("body")
    @classmethod
    def nonempty(cls, value):
        value = value.strip()
        if not value:
            raise ValueError("Rewrite wording cannot be blank.")
        return value


def _calculation_parts_material(segments):
    material, views = [], []
    for segment in segments:
        for step in (segment.calculation_variant or {}).get("steps", []):
            parts = step.get("pendingParts") or step.get("parts") or []
            state = step.get("partsReviewStatus")
            if not parts or state not in {"pending_review", "approved"}:
                continue
            item = {
                "segmentId": str(segment.id),
                "stepId": str(step.get("stepId")),
                "prompt": str(step.get("prompt")),
                "parts": parts,
            }
            material.append(item)
            views.append(
                CalculationPartsReviewItem(
                    segment_id=segment.id,
                    segment_title=segment.title,
                    step_id=item["stepId"],
                    prompt=item["prompt"],
                    parts=parts,
                    review_status=state,
                )
            )
    return material, views


#: What the checks sign-off is a sign-off of. The mastery level is left out
#: on purpose.
#:
#: SCRUM-308. The level is part of each check's material, and the sign-off is
#: a hash of that material, so correcting a wrongly tagged level invalidated
#: the checks approval - which pulled the questions back from children on a
#: lesson that was already live, and since SCRUM-307 also made that lesson
#: unassignable. A level change is an edit and nothing about it is a new
#: approval, so the approval stays in place. The level has its own sign-off
#: (reviewed_level_ids), which is where that decision belongs.
CHECKS_SIGNOFF_IGNORES = ("masteryLevel", "masteryLevelAuthoredBy")


def checks_signoff_material(material: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The checks material with the separately-approved level removed."""

    return [
        {key: value for key, value in item.items() if key not in CHECKS_SIGNOFF_IGNORES}
        for item in material
    ]


def checks_signoff_hashes(material: list[dict[str, Any]]) -> tuple[str, ...]:
    """Every hash that means "this material is signed off".

    SCRUM-308 moved the checks sign-off onto a projection with the mastery
    level removed, so a level correction would not revoke it. Approvals
    written before that stored the raw material. They approved the same
    questions - only the convention changed - so an approval is current if
    it matches either.

    Accepting only the new one silently stopped every lesson approved
    before 8 November from delivering its checks, which is the same outage
    as the one that change caused, arriving from the other side.
    """

    return (_hash(checks_signoff_material(material)), _hash(material))


def _current_signoff(record, material):
    if record.invalidated_at is not None:
        return False
    if record.content_hash == _hash(material):
        return True
    if record.kind == "checks" and record.content_hash in checks_signoff_hashes(material):
        return True
    if record.kind == "key_points" and isinstance(record.content_snapshot, list):
        return [item for item in record.content_snapshot if "mediaId" not in item] == material
    return False


async def _lesson_segments(session: AsyncSession, lesson_id: UUID) -> list[LessonSegment]:
    return await repositories.list_segments(session, lesson_id)


async def _current_checks_signoff(
    session: AsyncSession, lesson: Lesson
) -> LessonReviewSignoff | None:
    """The checks sign-off that covers the lesson as it stands, if there is one."""

    record = await repositories.latest_signoff(session, lesson.id, "checks", only_active=True)
    if record is None:
        return None
    material, _ = _checks_material(await _lesson_segments(session, lesson.id), lesson)
    return record if record.content_hash in checks_signoff_hashes(material) else None


async def _invalidate_signoffs(session: AsyncSession, lesson_id: UUID, kind):
    await repositories.invalidate_signoffs(session, lesson_id, kind)
    forget_approvals(session, lesson_id)


def _checks_material(
    segments: list[LessonSegment],
    lesson: Lesson | None = None,
    concept_names: dict[str, str] | None = None,
) -> tuple[list[dict[str, Any]], list[CheckReviewItem]]:
    from nevo.api.lesson_contracts import checkpoint_payloads

    material = []
    views = []
    segment_concepts = {str(segment.id): segment.concept_id for segment in segments}
    concept_names = concept_names or {}
    # The end-of-lesson questions are owned by the lesson's own id, as on main, so
    # a checks sign-off given before levels existed still matches its hash. Level
    # and transfer details join an item only where the question carries them.
    sources = [
        (
            segment.id,
            segment.title,
            segment.segment_key,
            segment.comprehension_checkpoints or [],
            "checkpoint",
        )
        for segment in segments
    ]
    if lesson is not None:
        sources.append(
            (
                lesson.id,
                "End-of-lesson check",
                "lesson-assessment",
                lesson.assessment or [],
                "assessment",
            )
        )
    for segment_id, segment_title, segment_key, raw_questions, scope in sources:
        raw_by_id = {str(item.get("id")): item for item in raw_questions if isinstance(item, dict)}
        questions = checkpoint_payloads(raw_questions, segment_key=segment_key)
        for question in questions:
            raw = raw_by_id.get(str(question["id"]), {})
            concept_id = question.get("conceptId") or segment_concepts.get(str(segment_id))
            item = {
                "segmentId": str(segment_id),
                "questionId": str(question["id"]),
                "questionPrompt": question["prompt"],
                "questionAnswerType": question["answerType"],
                "questionOptions": question.get("options") or [],
                "questionAnswerKey": question["answerKey"],
            }
            if question.get("masteryLevel") is not None:
                item["masteryLevel"] = question["masteryLevel"]
                item["masteryLevelAuthoredBy"] = question.get("masteryLevelAuthoredBy")
            if raw.get("transferKind"):
                item["transferKind"] = raw["transferKind"]
                item["transferContext"] = raw.get("transferContext")
                item["sourceSegmentId"] = raw.get("sourceSegmentId")
            authored = question.get("authoredBy") == "person" or set_approved(raw)
            inferred_level = (
                item.get("masteryLevel") is not None
                and item.get("masteryLevelAuthoredBy") != "person"
            )
            markable = bool(item["questionPrompt"] and item["questionAnswerKey"] is not None)
            if (not authored or inferred_level) and markable:
                material.append(item)
            views.append(
                CheckReviewItem(
                    segment_id=segment_id,
                    segment_title=segment_title,
                    scope=scope,
                    concept_id=concept_id,
                    # "or None" so a check with no concept stays null on the
                    # wire rather than becoming an empty string: the field is
                    # optional and the review screen distinguishes them.
                    concept_name=readable_concept_name(
                        raw.get("conceptName") or concept_names.get(str(concept_id))
                    )
                    or None,
                    question_id=item["questionId"],
                    question_prompt=item["questionPrompt"],
                    question_answer_type=item["questionAnswerType"],
                    question_options=item["questionOptions"],
                    question_answer_key=item["questionAnswerKey"],
                    mastery_level=item.get("masteryLevel"),
                    authored_by="person" if authored else "nevo",
                    mastery_level_authored_by=item.get("masteryLevelAuthoredBy"),
                    transfer_kind=item.get("transferKind"),
                    transfer_context=item.get("transferContext"),
                    source_segment_id=item.get("sourceSegmentId"),
                    teacher_reviewed=authored and not inferred_level and markable,
                    markable=markable,
                )
            )
    return material, views


#: Per-request memo for the two approval lookups below.
#:
#: Both load every segment of the lesson and re-render every question in it
#: to work out which ones a person stands behind. Answering one check calls
#: them three times for the same lesson - once to build the question, once
#: inside the comprehension gate, once in the mastery engine - and a nine
#: section lesson pays for all of it while the child waits to see a tick.
#:
#: The session is request-scoped, so this cache cannot outlive one call and
#: cannot be read by another child.
#:
#: Invalidation is a flush hook rather than a call at each write, because the
#: answer depends on the lesson's content as well as its sign-offs, and the
#: guided-steps review writes the sign-off and then edits the segments. Any
#: call placed by hand would be correct at the sign-off and stale eight lines
#: later. The hook fires whenever something that feeds the answer is about to
#: be written, whoever wrote it, so a review and a read in the same request
#: cannot disagree.
_APPROVALS_MEMO = "nevo_approvals_memo"

#: Anything approved_check_ids or approved_level_ids reads.
_APPROVAL_INPUTS = (Lesson, LessonSegment, LessonReviewSignoff)


def forget_approvals(session: Session | AsyncSession, lesson_id: UUID | None = None) -> None:
    """Drop memoised approvals after a sign-off or lesson content changes."""
    memo = session.info.get(_APPROVALS_MEMO)
    if not memo:
        return
    if lesson_id is None:
        memo.clear()
        return
    for kind in ("checks", "levels"):
        memo.pop((kind, str(lesson_id)), None)


@event.listens_for(Session, "before_flush")
def _forget_approvals_on_write(session: Session, flush_context, instances) -> None:
    if not session.info.get(_APPROVALS_MEMO):
        return
    for item in (*session.new, *session.dirty, *session.deleted):
        if isinstance(item, _APPROVAL_INPUTS):
            forget_approvals(session)
            return


async def _signed_off_by_its_own_learner(session: AsyncSession, lesson) -> bool:
    """A /me learner's own lesson stands as signed off, with no teacher to sign.

    The learner is author and audience, and there is no teacher in /me. The
    safety checker's holds still apply; this answers only the teacher-review
    question, and INDIVIDUAL_LESSONS_NEED_TEACHER_REVIEW (learner_scope.py)
    reverses it - an open product decision, default chosen 24 November 2026.
    School lessons never reach this: they always belong to a school.
    """

    from nevo.intelligence.learner_scope import INDIVIDUAL_LESSONS_NEED_TEACHER_REVIEW

    if INDIVIDUAL_LESSONS_NEED_TEACHER_REVIEW or lesson is None or lesson.school_id is not None:
        return False
    author = await repositories.get_user(session, lesson.created_by_user_id)
    return author is not None and author.account_type == "individual"


async def approved_check_ids(session: Any, lesson_id: Any) -> Any:
    memo = session.info.setdefault(_APPROVALS_MEMO, {})
    key = ("checks", str(lesson_id))
    if key not in memo:
        memo[key] = await _approved_check_ids(session, lesson_id)
    return memo[key]


async def _approved_check_ids(session: AsyncSession, lesson_id: UUID):
    from nevo.api.lesson_contracts import checkpoint_payloads

    segments = await repositories.list_segments(session, lesson_id)
    lesson = await repositories.get_lesson(session, lesson_id)
    material, _ = _checks_material(segments, lesson)
    authored = {
        (str(segment_id), str(question["id"]))
        for segment_id, _, segment_key, raw_questions in [
            *[
                (
                    segment.id,
                    segment.title,
                    segment.segment_key,
                    segment.comprehension_checkpoints or [],
                )
                for segment in segments
            ],
            *(
                [(lesson.id, "End-of-lesson check", "lesson-assessment", lesson.assessment or [])]
                if lesson is not None
                else []
            ),
        ]
        for question in checkpoint_payloads(raw_questions, segment_key=segment_key)
        if question.get("authoredBy") == "person" and question.get("answerKey") is not None
    }
    # S40: a transfer set approved as a set stands on its own approval.
    authored = authored | {
        (str(lesson.id), str(item.get("id")))
        for item in ((lesson.assessment or []) if lesson is not None else [])
        if isinstance(item, dict) and set_approved(item)
    }
    if not material:
        return authored
    if await _signed_off_by_its_own_learner(session, lesson):
        return authored | {(item["segmentId"], item["questionId"]) for item in material}
    approval = await repositories.latest_signoff(session, lesson_id, "checks", only_active=True)
    if approval is None:
        return authored
    # Against the same projection approve_all_checks hashed. SCRUM-308 took
    # the mastery level out of the sign-off so correcting a level would not
    # revoke it, and this comparison was left hashing the raw material - so
    # on any lesson whose checks carry a level, which is every new upload,
    # the hashes never matched, approved came back empty and every check
    # Nevo wrote was withheld from children after the teacher had signed it
    # off. Heat Transfer delivered no questions at all.
    if approval.content_hash in checks_signoff_hashes(material):
        approved = material
    else:
        legacy_material, _ = _checks_material(segments)
        approved = (
            legacy_material
            if approval.content_hash in checks_signoff_hashes(legacy_material)
            else []
        )
    return authored | {(item["segmentId"], item["questionId"]) for item in approved}


async def approved_level_ids(session: AsyncSession, lesson_id: UUID):
    """Question ids whose mastery level a person wrote or the current checks sign-off covers.

    Keys match approved_check_ids: (owner id, question id), where the owner of an
    end-of-lesson question is the lesson itself.
    """
    memo = session.info.setdefault(_APPROVALS_MEMO, {})
    key = ("levels", str(lesson_id))
    if key not in memo:
        memo[key] = await _approved_level_ids(session, lesson_id)
    return memo[key]


async def _approved_level_ids(session: AsyncSession, lesson_id: UUID):
    lesson = await repositories.get_lesson(session, lesson_id)
    if lesson is None:
        return set()
    segments = await repositories.list_segments(session, lesson_id)
    material, _ = _checks_material(segments, lesson)
    authored_levels = {
        (str(owner_id), str(question.get("id")))
        for owner_id, questions in [
            *((item.id, item.comprehension_checkpoints or []) for item in segments),
            (lesson.id, lesson.assessment or []),
        ]
        for question in questions
        if question.get("masteryLevel") in {"knowledge", "application", "analysis"}
        and question.get("masteryLevelAuthoredBy") == "person"
        and question.get("answerKey") is not None
    }
    if not material:
        return authored_levels
    if await _signed_off_by_its_own_learner(session, lesson):
        return authored_levels | {
            (item["segmentId"], item["questionId"])
            for item in material
            if item.get("masteryLevel") in {"knowledge", "application", "analysis"}
        }
    approval = await repositories.latest_signoff(session, lesson_id, "checks", only_active=True)
    # The same projection again, for the same reason.
    if approval is None or approval.content_hash not in checks_signoff_hashes(material):
        return authored_levels
    return authored_levels | {
        (item["segmentId"], item["questionId"])
        for item in material
        if item.get("masteryLevel") in {"knowledge", "application", "analysis"}
    }


def _guided_steps_material(segments):
    material = []
    views = []
    pending_count = 0
    for segment in segments:
        for question in segment.comprehension_checkpoints or []:
            state = question.get("guidedStepsReviewStatus")
            steps = question.get("pendingGuidedSteps") or question.get("guidedSteps") or []
            guided_questions = [
                str(value).strip()
                for value in question.get("guidedQuestions", [])
                if isinstance(value, str) and value.strip()
            ]
            if not steps or state not in {"pending_review", "approved"}:
                continue
            item = {
                "segmentId": str(segment.id),
                "questionId": str(question.get("id") or ""),
                "questionPrompt": str(question.get("prompt") or ""),
                "questionAnswerType": question.get("answerType"),
                "questionOptions": question.get("options") or [],
                "questionAnswerKey": question.get("answerKey"),
                "guidedQuestions": guided_questions,
                "steps": steps,
            }
            parsed_steps = [GuidedCheckStep.model_validate(step) for step in steps]
            material.append(item)
            views.append(
                GuidedStepsReviewItem(
                    segment_id=segment.id,
                    segment_title=segment.title,
                    question_id=item["questionId"],
                    question_prompt=item["questionPrompt"],
                    question_answer_type=item["questionAnswerType"],
                    question_options=item["questionOptions"],
                    question_answer_key=item["questionAnswerKey"],
                    review_status=state,
                    guided_questions=guided_questions,
                    steps=parsed_steps,
                    answer_leakage_step_ids=[
                        step.id for step in parsed_steps if explanation_reveals_answer(step)
                    ],
                )
            )
            if state == "pending_review":
                pending_count += len(steps)
    return material, views, pending_count


async def review_complete_map(session: AsyncSession, lesson_ids: Collection[UUID]):
    """Calculate library readiness in three reads, without loading review media.

    require_checks used to be a parameter, and the library's can_assign flag
    passed it False - so a lesson whose questions nobody had approved was
    offered as assignable, and the child met fewer questions than the
    teacher had set. Lydia's ruling of 7 November leaves no case where
    checks are excluded, so there is no longer a way to ask for that.
    """
    if not lesson_ids:
        return {}
    lessons_by_id = await repositories.lessons_by_id(session, lesson_ids)
    segments_by_lesson = await repositories.segments_by_lesson(session, lesson_ids)
    points_by_lesson = await repositories.points_by_lesson(session, lesson_ids)
    approvals_by_lesson = await repositories.signoffs_by_lesson(session, lesson_ids)
    result = {}
    for lesson_id in lesson_ids:
        segments = segments_by_lesson[lesson_id]
        points = points_by_lesson[lesson_id]
        key_material = [
            {"segmentId": str(segment.id), "body": segment.body} for segment in segments
        ] + [
            {
                "id": str(point.id),
                "segmentId": str(point.segment_id),
                "text": point.text,
                "source": point.source_text,
                "omitted": point.review_state == KeyPointReviewState.REMOVED,
            }
            for point in points
        ]
        rewrites = [
            {
                "segmentId": str(segment.id),
                "kind": kind,
                "body": item["body"],
                "source": segment.body,
            }
            for segment in segments
            for kind in ("simplified", "expanded")
            if isinstance(item := (segment.depth_variants or {}).get(kind), dict)
            and item.get("body")
        ]
        guided, _, _ = _guided_steps_material(segments)
        checks, _ = _checks_material(segments, lessons_by_id.get(lesson_id))
        calculation, _ = _calculation_parts_material(segments)
        materials = {
            "key_points": key_material,
            "rewrites": rewrites,
            "guided_steps": guided,
            "checks": checks,
            "calculation_parts": calculation,
        }
        approvals = approvals_by_lesson[lesson_id]
        result[lesson_id] = (
            bool(segments)
            and not any("safety_hold" in (segment.review_reasons or ()) for segment in segments)
            and all(
                not material or (kind in approvals and _current_signoff(approvals[kind], material))
                for kind, material in materials.items()
            )
            and "key_points" in approvals
            and _current_signoff(approvals["key_points"], key_material)
        )
    return result


async def _review_result(session: AsyncSession, lesson):
    from nevo.media_review.service import _view as media_view
    from nevo.media_review.service import media_summary, reviewable_media

    rows, segments, points, rewrites = await _review_material(session, lesson)
    guided_material, guided_views, pending_guided_count = _guided_steps_material(segments)
    concept_names = {
        str(item.id): item.name
        for item in await repositories.list_concepts_for_lesson(session, lesson.id)
    }
    checks_material, check_views = _checks_material(segments, lesson, concept_names)
    calculation_material, calculation_views = _calculation_parts_material(segments)
    result = _review(lesson, rows)
    hashes = {
        "key_points": _hash(points),
        "rewrites": _hash(rewrites),
        "guided_steps": _hash(guided_material),
        "checks": _hash(checks_signoff_material(checks_material)),
        "calculation_parts": _hash(calculation_material),
    }
    approvals = {}
    # Left as a direct query (not a repositories.* call): it is a join against
    # DeferredLessonMedia filtered by reviewable_media(), both owned by
    # nevo.api.deferred_media, so extracting it would mean reaching into that
    # module's own persistence rather than this one's.
    media_rows = await session.execute(
        select(DeferredLessonMedia, LessonSegment)
        .join(LessonSegment, LessonSegment.id == DeferredLessonMedia.segment_id)
        .where(DeferredLessonMedia.lesson_id == lesson.id, reviewable_media())
        .order_by(LessonSegment.sequence_order, DeferredLessonMedia.kind)
    )
    result.media = LessonMediaResponse(
        lesson_id=lesson.id,
        summary=await media_summary(session, lesson.id),
        items=[media_view(job, segment) for job, segment in media_rows],
    )
    for record in await repositories.list_signoffs(session, lesson.id):
        approvals.setdefault(
            record.kind,
            ReviewSignoffResponse(
                id=record.id,
                kind=record.kind,
                approved_by=record.approved_by,
                approved_by_name=record.approved_by_name,
                approved_at=record.approved_at,
                content_hash=record.content_hash,
                current=_current_signoff(
                    record,
                    {
                        "key_points": points,
                        "rewrites": rewrites,
                        "guided_steps": guided_material,
                        "checks": checks_material,
                        "calculation_parts": calculation_material,
                    }[record.kind],
                ),
            ),
        )

    def _settled(kind: str, *, required: bool) -> bool:
        """Whether this step is settled: nothing to review, or approved now."""

        if not required:
            return True
        approval = approvals.get(kind)
        return bool(approval and approval.current)

    # Checks and calculation parts were missing from this, so a lesson with
    # unreviewed questions in it was still assignable. The questions were
    # held back from delivery, which was right, and the result was a lesson
    # delivered with gaps rather than one that refused to be assigned.
    # Lydia's ruling of 7 November: a lesson with any unreviewed question is
    # not assignable at all, whoever wrote the question or the answer.
    #
    # Key points are always required. The other four are required only when
    # there is something of that kind in the lesson, because a lesson with
    # no calculations cannot have its calculation parts approved.
    required_by_step = {
        "key_points": True,
        "rewrites": bool(rewrites),
        "guided_steps": bool(guided_material),
        "checks": bool(checks_material),
        "calculation_parts": bool(calculation_material),
    }
    outstanding_steps = [
        step for step, required in required_by_step.items() if not _settled(step, required=required)
    ]
    if any("safety_hold" in (segment.review_reasons or ()) for segment in segments):
        outstanding_steps.append("safety_hold")
    if result.outstanding_count and "key_points" not in outstanding_steps:
        # Key points approved, but some segment still has none written.
        outstanding_steps.insert(0, "key_points")
    return result.model_copy(
        update={
            "ready_to_assign": not outstanding_steps,
            "outstanding_review_steps": outstanding_steps,
            "key_points_content_hash": hashes["key_points"],
            "rewrites_content_hash": hashes["rewrites"],
            "key_point_approval": approvals.get("key_points"),
            "rewrite_approval": approvals.get("rewrites"),
            "missing_key_point_segment_ids": [
                segment.id
                for segment in segments
                if not any(point.segment_id == segment.id for point, _ in rows)
            ],
            "rewrite_count": len(rewrites),
            "pending_rewrite_count": sum(
                not depth_approved((segment.depth_variants or {}).get(kind))
                for segment in segments
                for kind in ("simplified", "expanded")
                if isinstance((segment.depth_variants or {}).get(kind), dict)
                and (segment.depth_variants or {})[kind].get("body")
            ),
            "review_complete": bool(approvals.get("key_points") and approvals["key_points"].current)
            and (not rewrites or bool(approvals.get("rewrites") and approvals["rewrites"].current))
            and (
                not guided_material
                or bool(approvals.get("guided_steps") and approvals["guided_steps"].current)
            )
            and (
                not checks_material or bool(approvals.get("checks") and approvals["checks"].current)
            ),
            "checks": [
                item.model_copy(
                    update={
                        "teacher_reviewed": item.markable
                        and (
                            item.teacher_reviewed
                            or bool(approvals.get("checks") and approvals["checks"].current)
                        )
                    }
                )
                for item in check_views
            ],
            "checks_content_hash": hashes["checks"],
            "checks_approval": approvals.get("checks"),
            "guided_steps": guided_views,
            "guided_steps_content_hash": hashes["guided_steps"],
            "guided_steps_approval": approvals.get("guided_steps"),
            "calculation_parts_approval": approvals.get("calculation_parts"),
            "calculation_parts_content_hash": hashes["calculation_parts"],
            "calculation_parts": calculation_views,
            "pending_guided_step_count": pending_guided_count,
            "flagged_rewrites": [
                FlaggedRewrite(
                    segment_id=segment.id,
                    variant=cast(Literal["simplified", "expanded"], kind),
                    note=item["flag"].get("note"),
                    flagged_by=item["flag"].get("flaggedBy"),
                    flagged_by_name=item["flag"].get("flaggedByName"),
                    flagged_at=item["flag"].get("flaggedAt"),
                )
                for segment in segments
                for kind in ("simplified", "expanded")
                if isinstance(item := (segment.depth_variants or {}).get(kind), dict)
                and isinstance(item.get("flag"), dict)
            ],
        }
    )


@router.post(
    "/lessons/{lesson_id}/key-points/approve-all",
    response_model=LessonReviewResponse,
    responses={409: {"description": "review_content_changed or key_point_decision_required"}},
)
async def approve_all_key_points(
    lesson_id: UUID,
    payload: BulkReviewRequest,
    lesson_actor: LessonForReview,
    session: DatabaseSession,
):
    """One professional sign-off over the lesson's complete key-point set."""
    lesson, actor = lesson_actor
    await service.bulk_approve(session, lesson, actor, payload, "key_points")
    return await _review_result(session, lesson)


@router.post(
    "/lessons/{lesson_id}/rewrites/approve-all",
    response_model=LessonReviewResponse,
    responses={409: {"description": "review_content_changed or no_rewrites_to_approve"}},
)
async def approve_all_rewrites(
    lesson_id: UUID,
    payload: BulkReviewRequest,
    lesson_actor: LessonForReview,
    session: DatabaseSession,
):
    """One sign-off over all existing Simplify/Expand rewrites; no generation."""
    lesson, actor = lesson_actor
    await service.bulk_approve(session, lesson, actor, payload, "rewrites")
    return await _review_result(session, lesson)


@router.post(
    "/lessons/{lesson_id}/checks/approve-all",
    response_model=LessonReviewResponse,
    responses={409: {"description": "review_content_changed or no_checks_to_approve"}},
)
async def approve_all_checks(
    lesson_id: UUID,
    payload: BulkReviewRequest,
    principal: PrincipalDependency,
    session: DatabaseSession,
):
    """Sign off the questions and answer keys, separately from key points."""
    lesson, actor = await _lesson_for_review(session, principal, lesson_id)
    if lesson.status not in {"completed", "completed_with_review"}:
        raise HTTPException(409, detail={"code": "lesson_not_ready_for_review"})
    current_review = await _review_result(session, lesson)
    if not current_review.key_point_approval or not current_review.key_point_approval.current:
        raise HTTPException(409, detail={"code": "key_points_approval_required"})
    segments = await repositories.list_segments(session, lesson.id, for_update=True)
    material, _ = _checks_material(segments, lesson)
    # Hashed and stored without the mastery level, so a later level
    # correction is an edit rather than a change that revokes this.
    signoff_material = checks_signoff_material(material)
    digest = _hash(signoff_material)
    if digest != payload.expected_content_hash:
        raise HTTPException(409, detail={"code": "review_content_changed"})
    if not material:
        raise HTTPException(409, detail={"code": "no_checks_to_approve"})
    if any(
        not item.get("questionPrompt") or item.get("questionAnswerKey") is None for item in material
    ):
        raise HTTPException(409, detail={"code": "unmarkable_check"})
    reviewer_name = " ".join(part for part in (actor.first_name, actor.last_name) if part)
    await repositories.create_signoff(
        session,
        lesson_id=lesson.id,
        kind="checks",
        approved_by=actor.id,
        approved_by_name=reviewer_name or actor.email or str(actor.id),
        approved_at=datetime.now(UTC),
        content_hash=digest,
        content_snapshot=signoff_material,
    )
    await session.commit()
    return await _review_result(session, lesson)


@router.post(
    "/lessons/{lesson_id}/guided-steps/approve-all",
    response_model=LessonReviewResponse,
    responses={409: {"description": "review_content_changed or no_guided_steps_to_approve"}},
)
async def approve_all_guided_steps(
    lesson_id: UUID,
    payload: GuidedStepsBulkReviewRequest,
    lesson_actor: LessonForReview,
    session: DatabaseSession,
) -> LessonReviewResponse:
    """Teacher sign-off over all generated, answer-bearing guided steps."""

    lesson, actor = lesson_actor
    await service.approve_all_guided_steps(session, lesson, actor, payload)
    return await _review_result(session, lesson)


@router.put(
    "/lessons/{lesson_id}/segments/{segment_id}/key-point",
    response_model=LessonReviewResponse,
    responses={409: {"description": "key_point_already_exists"}},
)
async def resolve_missing_key_point(
    lesson_id: UUID,
    segment_id: UUID,
    payload: MissingKeyPointWrite,
    principal: PrincipalDependency,
    session: DatabaseSession,
):
    """Persist an authored point or an explicit omission where extraction found none."""
    lesson, actor = await _lesson_for_review(session, principal, lesson_id)
    segment = await repositories.get_segment(session, segment_id)
    if not segment or segment.lesson_id != lesson.id:
        raise HTTPException(404, detail="Segment not found")
    points = await repositories.list_key_points_for_segment(session, segment.id)
    if any(point.extracted_text for point in points):
        raise HTTPException(
            409,
            detail={
                "code": "key_point_already_exists",
                "message": "Edit the existing key point instead.",
            },
        )
    point = (
        points[0]
        if points
        else await repositories.create_key_point(
            session,
            lesson_id=lesson.id,
            segment_id=segment.id,
            position=0,
            extracted_text="",
            source_text=segment.body,
            confidence=KeyPointConfidence.LOW,
        )
    )
    if (
        not points
        or point.text != (payload.text or "")
        or (point.review_state == KeyPointReviewState.REMOVED) != (payload.action == "omit")
    ):
        await _invalidate_signoffs(session, lesson.id, "key_points")
    point.amended_text = payload.text if payload.action == "add" else None
    _resolve(
        point,
        state=KeyPointReviewState.AMENDED
        if payload.action == "add"
        else KeyPointReviewState.REMOVED,
        actor=actor,
    )
    session.add(point)
    await _write_through(session, point)
    await session.commit()
    return await _review_result(session, lesson)


@router.patch(
    "/lessons/{lesson_id}/segments/{segment_id}/rewrites/{variant}",
    response_model=LessonReviewResponse,
)
async def edit_rewrite(
    lesson_id: UUID,
    segment_id: UUID,
    variant: Literal["simplified", "expanded"],
    payload: RewriteEdit,
    principal: PrincipalDependency,
    session: DatabaseSession,
    gateway: AiGatewayDependency,
):
    """Save wording as pending; only the lesson-wide act approves it."""
    lesson, actor = await _lesson_for_review(session, principal, lesson_id)
    segment = await repositories.get_segment(session, segment_id)
    if not segment or segment.lesson_id != lesson.id:
        raise HTTPException(404, detail="Segment not found")
    variants = dict(segment.depth_variants or {})
    original = variants.get(variant)
    if not isinstance(original, dict) or not original.get("body"):
        raise HTTPException(404, detail="Rewrite not found")
    if original["body"] != payload.body:
        try:
            await gateway.check_content(
                payload.body,
                requester_user_id=actor.id,
                phase="lesson_rewrite",
                lesson_context=_lesson_safety_context(
                    lesson, segment, review_status="teacher_edit_pending"
                ),
            )
        except AiGatewayError as error:
            raise public_ai_error(error, audience="teacher") from error
        await _invalidate_signoffs(session, lesson.id, "rewrites")
        changed = {
            **original,
            "originalBody": original.get("originalBody", original["body"]),
            "body": payload.body,
            "safetyPolicyVersion": POLICY_VERSION,
            "reviewStatus": "pending",
            "reviewedBy": None,
            "reviewedAt": None,
            "reviewedByName": None,
            "editedBy": str(actor.id),
            "editedAt": datetime.now(UTC).isoformat(),
        }
        # Editing is the closer look a flag asked for (S115).
        changed.pop("flag", None)
        variants[variant] = changed
        segment.depth_variants = variants
        await session.commit()
    return await _review_result(session, lesson)


class RewriteFlagWrite(BaseModel):
    note: str | None = Field(default=None, max_length=1000)


async def _rewrite_for_flag(
    session: DatabaseSession,
    principal: Any,
    lesson_id: UUID,
    segment_id: UUID,
    variant: str,
) -> tuple[Lesson, Any, LessonSegment, dict[str, Any], dict[str, Any]]:
    lesson, actor = await _lesson_for_review(session, principal, lesson_id)
    segment = await repositories.get_segment(session, segment_id)
    if not segment or segment.lesson_id != lesson.id:
        raise HTTPException(404, detail="Segment not found")
    variants = dict(segment.depth_variants or {})
    original = variants.get(variant)
    if not isinstance(original, dict) or not original.get("body"):
        raise HTTPException(404, detail="Rewrite not found")
    return lesson, actor, segment, variants, original


@router.post(
    "/lessons/{lesson_id}/segments/{segment_id}/rewrites/{variant}/flag",
    response_model=LessonReviewResponse,
)
async def flag_rewrite(
    lesson_id: UUID,
    segment_id: UUID,
    variant: Literal["simplified", "expanded"],
    payload: RewriteFlagWrite,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> LessonReviewResponse:
    """S115: flag one rewrite for a closer look, with an optional note.

    The flag rides on the rewrite as depthVariants[variant].flag
    ({note, flaggedBy, flaggedByName, flaggedAt}). While any rewrite is
    flagged, approve-all answers 409 rewrite_flagged. Editing the rewrite,
    or DELETE on this path, clears it. Flagging again replaces the note.
    """

    lesson, actor, segment, variants, original = await _rewrite_for_flag(
        session, principal, lesson_id, segment_id, variant
    )
    note = (payload.note or "").strip() or None
    variants[variant] = {
        **original,
        "flag": {
            "note": note,
            "flaggedBy": str(actor.id),
            "flaggedByName": " ".join(filter(None, (actor.first_name, actor.last_name))) or None,
            "flaggedAt": datetime.now(UTC).isoformat(),
        },
    }
    segment.depth_variants = variants
    await session.commit()
    result: LessonReviewResponse = await _review_result(session, lesson)
    return result


@router.delete(
    "/lessons/{lesson_id}/segments/{segment_id}/rewrites/{variant}/flag",
    response_model=LessonReviewResponse,
)
async def clear_rewrite_flag(
    lesson_id: UUID,
    segment_id: UUID,
    variant: Literal["simplified", "expanded"],
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> LessonReviewResponse:
    """S115: clear a rewrite's flag after the closer look."""

    lesson, _, segment, variants, original = await _rewrite_for_flag(
        session, principal, lesson_id, segment_id, variant
    )
    if original.get("flag"):
        variants[variant] = {key: value for key, value in original.items() if key != "flag"}
        segment.depth_variants = variants
        await session.commit()
    result: LessonReviewResponse = await _review_result(session, lesson)
    return result
