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

import hashlib
import json
from collections import defaultdict
from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import event, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from nevo.domain.ai_gateway.entities import AiGenerationRequest, AiRequestContext
from nevo.ai_gateway.errors import AiGatewayError
from nevo.ai_gateway.safety import POLICY_VERSION, LessonSafetyContext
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
from nevo.api.product_common import require_class_access, require_school_actor
from nevo.api.response_models import CamelResponse
from nevo.content_parsing.concept_names import readable_concept_name
from nevo.content_parsing.depth import DepthVariantError, _json_payload
from nevo.content_parsing.media_contracts import LessonMediaResponse
from nevo.db.models.account import StudentClassEnrollment, User
from nevo.db.models.ai_gateway import AiGatewayCall
from nevo.db.models.content import Lesson, LessonKeyPoint, LessonSegment
from nevo.db.models.deferred_media import DeferredLessonMedia
from nevo.db.models.frontend_support import Concept, LessonAssignment
from nevo.db.models.lesson_signoff import LessonReviewSignoff
from nevo.domain.ai_gateway.vocabulary import AiService
from nevo.domain.intelligence.vocabulary import KeyPointConfidence, KeyPointReviewState

router = APIRouter(prefix="/api/v1", tags=["learning product"])

REVIEW_ROLES = {"teacher", "senco_admin", "other_admin"}


def _lesson_safety_context(lesson, segment, *, review_status: str) -> LessonSafetyContext:
    return LessonSafetyContext(
        subject=lesson.subject or "unspecified",
        level=str((lesson.source_reference or {}).get("level") or "unspecified"),
        curriculum=str((lesson.source_reference or {}).get("curriculum") or "unspecified"),
        source_type=lesson.source_type.value,
        uploader_provenance="authenticated_account",
        review_status=review_status,
        lesson_id=str(lesson.id),
        section_id=str(segment.id),
    )


#: The states that mean a person has dealt with this point.
RESOLVED_STATES = {
    KeyPointReviewState.ACCEPTED,
    KeyPointReviewState.AMENDED,
    KeyPointReviewState.REMOVED,
}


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
    segment = await session.get(LessonSegment, segment_id, with_for_update=True)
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
    principal: PrincipalDependency,
    session: DatabaseSession,
    gateway: AiGatewayDependency,
) -> CalculationSupportResponse:
    lesson, actor = await _lesson_for_review(session, principal, lesson_id)
    segment = await session.get(LessonSegment, segment_id, with_for_update=True)
    if segment is None or segment.lesson_id != lesson.id:
        raise HTTPException(404, detail={"code": "lesson_section_not_found"})
    variant = dict(segment.calculation_variant or {})
    steps = [dict(step) for step in variant.get("steps", [])]
    target = next((step for step in steps if str(step.get("stepId")) == step_id), None)
    if target is None:
        raise HTTPException(404, detail={"code": "calculation_step_not_found"})
    support_text = "\n".join(
        [
            payload.concept_explanation or "",
            *(mini.prompt for mini in payload.mini_steps),
            *(option.label for mini in payload.mini_steps for option in mini.options),
            *(str(mini.answer) for mini in payload.mini_steps),
            *(str(answer) for mini in payload.mini_steps for answer in mini.accepted_answers),
        ]
    )
    try:
        await gateway.safety_guard.check(
            support_text,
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
    now = datetime.now(UTC)
    target["conceptExplanation"] = payload.concept_explanation
    target["miniSteps"] = [
        mini.model_dump(by_alias=True, exclude_none=True) for mini in payload.mini_steps
    ]
    target["supportReviewStatus"] = "approved"
    target["supportApprovedBy"] = str(actor.id)
    target["supportApprovedAt"] = now.isoformat()
    segment.calculation_variant = {**variant, "steps": steps}
    await session.commit()
    return CalculationSupportResponse(
        lesson_id=lesson.id,
        segment_id=segment.id,
        step_id=step_id,
        approved_by=actor.id,
        approved_at=now,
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
        owner = await session.scalar(
            select(LessonSegment)
            .where(
                LessonSegment.id == payload.segment_id,
                LessonSegment.lesson_id == lesson.id,
            )
            .with_for_update()
        )
        if owner is None:
            raise HTTPException(404, detail={"code": "lesson_segment_not_found"})
        questions = list(owner.comprehension_checkpoints or [])
    else:
        if payload.segment_id is not None:
            raise HTTPException(422, detail={"code": "assessment_has_no_segment"})
        owner = await session.get(Lesson, lesson.id, with_for_update=True)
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
    principal: PrincipalDependency,
    session: DatabaseSession,
    gateway: AiGatewayDependency,
) -> ClassPracticalResponse:
    lesson, actor = await _lesson_for_review(session, principal, lesson_id)
    segment = await session.get(LessonSegment, segment_id, with_for_update=True)
    if segment is None or segment.lesson_id != lesson.id:
        raise HTTPException(404, detail={"code": "lesson_section_not_found"})
    variant = dict(segment.interactive_variant or {})
    if not variant.get("steps"):
        raise HTTPException(409, detail={"code": "class_practical_requires_activity"})
    # A bare mark saves: the details are optional (Lydia's L121, 2 Dec). A
    # teacher working through a set of practicals needs to get through them,
    # and refusing the save turned an optional record into a toll.
    if payload.suitable and (payload.materials or payload.requirements):
        try:
            await gateway.safety_guard.check(
                "\n".join([*payload.materials, *payload.requirements]),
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
    at = datetime.now(UTC)
    record = {
        "suitable": payload.suitable,
        "materials": payload.materials if payload.suitable else [],
        "requirements": payload.requirements if payload.suitable else [],
        "safety": variant.get("safety") if payload.suitable else None,
        "approvedBy": str(actor.id),
        "approvedAt": at.isoformat(),
    }
    segment.interactive_variant = {**variant, "classPractical": record}
    await session.commit()
    return ClassPracticalResponse(
        lesson_id=lesson.id,
        segment_id=segment.id,
        **record,
    )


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
    actor = await require_school_actor(session, principal, roles=REVIEW_ROLES)
    await require_class_access(session, actor, class_id)
    children = select(StudentClassEnrollment.student_id).where(
        StudentClassEnrollment.class_id == class_id
    )
    lesson_ids = select(LessonAssignment.lesson_id).where(
        or_(LessonAssignment.class_id == class_id, LessonAssignment.student_id.in_(children)),
        LessonAssignment.status != "cancelled",
    )
    rows = (
        await session.execute(
            select(Lesson, LessonSegment)
            .join(LessonSegment, LessonSegment.lesson_id == Lesson.id)
            .where(Lesson.id.in_(lesson_ids), Lesson.school_id == actor.school_id)
            .order_by(Lesson.created_at, Lesson.id, LessonSegment.sequence_order)
        )
    ).all()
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


def _transfer_question(
    row: dict[str, Any], lesson_id: UUID, concept: Concept, concept_name: str, segment_id: UUID
) -> dict[str, Any]:
    """One generated transfer row as a stored end-of-lesson question."""

    kind = row["kind"]
    level = "application" if kind.startswith("application") else "analysis"
    question = {
        "id": f"transfer-{lesson_id.hex[:12]}-{concept.id.hex[:12]}-{kind}",
        "conceptId": str(concept.id),
        "conceptName": concept_name,
        "sourceSegmentId": str(segment_id),
        "transferKind": kind,
        "transferContext": str(row["context"]).strip(),
        "prompt": row["prompt"],
        "answerType": "single_choice",
        "options": row["options"],
        "answerKey": row["answerKey"],
        "explanation": row.get("explanation"),
        "authoredBy": "nevo",
        "masteryLevel": level,
        "masteryLevelAuthoredBy": "nevo",
    }
    normalized = checkpoint_payloads([question], segment_key="transfer", strict=True)[0]
    if len(normalized["options"]) < 3:
        raise ValueError("Transfer item needs at least three options")
    return question


def _check_transfer_set(questions: list[dict[str, Any]]) -> None:
    """The pairing: two application contexts that really differ, no repeats."""

    contexts = {
        str(item["transferKind"]): str(item.get("transferContext") or "").strip()
        for item in questions
    }
    first_context = set(contexts["application_a"].casefold().split())
    second_context = set(contexts["application_b"].casefold().split())
    overlap = len(first_context & second_context) / max(1, len(first_context | second_context))
    if any(len(value) < 12 for value in contexts.values()) or overlap >= 0.8:
        raise ValueError("Transfer contexts are missing or identical")
    if len({str(item["prompt"]).casefold().strip() for item in questions}) != len(questions):
        raise ValueError("Transfer items repeat a question")


def _transfer_hash(item: dict[str, Any]) -> str:
    """What a set approval stands behind: change any of it and it lapses."""

    return hashlib.sha256(
        json.dumps(
            {
                key: item.get(key)
                for key in (
                    "prompt",
                    "options",
                    "answerKey",
                    "transferKind",
                    "transferContext",
                    "masteryLevel",
                )
            },
            sort_keys=True,
            default=str,
        ).encode()
    ).hexdigest()


def set_approved(item: dict[str, Any]) -> bool:
    """S40: a transfer item stood behind by a set approval that still holds."""

    approval = item.get("setApproval")
    return (
        bool(item.get("transferKind"))
        and isinstance(approval, dict)
        and approval.get("contentHash") == _transfer_hash(item)
    )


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
    concept = await session.get(Concept, payload.concept_id)
    if concept is None or concept.school_id != lesson.school_id:
        raise HTTPException(404, detail={"code": "lesson_concept_not_found"})
    existing = [
        item
        for item in lesson.assessment or []
        if item.get("transferKind") and str(item.get("conceptId")) == str(concept.id)
    ]
    if existing:
        raise HTTPException(409, detail={"code": "transfer_items_exist"})
    segments = list(
        await session.scalars(
            select(LessonSegment)
            .where(
                LessonSegment.lesson_id == lesson.id,
                LessonSegment.concept_id == concept.id,
            )
            .order_by(LessonSegment.sequence_order)
        )
    )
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
    lesson = await session.get(Lesson, lesson_id, with_for_update=True)
    if any(
        item.get("transferKind") and str(item.get("conceptId")) == str(concept.id)
        for item in lesson.assessment or []
    ):
        raise HTTPException(409, detail={"code": "transfer_items_exist"})
    lesson.assessment = [*(lesson.assessment or []), *questions]
    await _invalidate_signoffs(session, lesson.id, "checks")
    await session.commit()
    audit = await session.get(AiGatewayCall, result.call_id)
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


def _transfer_set(lesson: Lesson, concept_id: UUID) -> list[dict[str, Any]]:
    return [
        item
        for item in lesson.assessment or []
        if item.get("transferKind") and str(item.get("conceptId")) == str(concept_id)
    ]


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
    concept = await session.get(Concept, concept_id)
    if current is None or concept is None:
        raise HTTPException(404, detail={"code": "transfer_item_not_found"})
    segments = list(
        await session.scalars(
            select(LessonSegment)
            .where(LessonSegment.lesson_id == lesson.id, LessonSegment.concept_id == concept.id)
            .order_by(LessonSegment.sequence_order)
        )
    )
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
    lesson = await session.get(Lesson, lesson_id, with_for_update=True)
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
    principal: PrincipalDependency,
    session: DatabaseSession,
    gateway: AiGatewayDependency,
):
    lesson, actor = await _lesson_for_review(session, principal, lesson_id)
    segments = list(
        await session.scalars(
            select(LessonSegment)
            .where(
                LessonSegment.lesson_id == lesson.id,
            )
            .order_by(LessonSegment.sequence_order)
            .with_for_update()
        )
    )
    tokens_in = tokens_out = generated = 0
    cost = 0
    for segment in segments:
        variant = segment.calculation_variant or {}
        eligible = [
            step
            for step in variant.get("steps", [])
            if not step.get("parts") and not step.get("pendingParts")
        ]
        if not eligible:
            continue
        result = await gateway.generate(
            AiGenerationRequest(
                requester_user_id=actor.id,
                lesson_safety_context=_lesson_safety_context(
                    lesson, segment, review_status="generation_pending_review"
                ),
                service=AiService.LESSON_GENERATION,
                prompt_name="calculation_parts.default",
                variables={
                    "source_text": segment.body[:8000],
                    "steps_json": json.dumps(
                        [
                            {
                                "stepId": step.get("stepId"),
                                "prompt": step.get("prompt"),
                                "answer": step.get("answer"),
                                "hint": step.get("hint"),
                            }
                            for step in eligible
                        ]
                    ),
                },
                max_output_tokens=2048,
                timeout_seconds=90,
                json_output=True,
            )
        )
        if result.fallback_used or result.stop_reason == "max_tokens":
            raise HTTPException(503, detail={"code": "calculation_parts_generation_unavailable"})
        try:
            payload = _json_payload(result.text)
            proposals = payload["steps"]
            if not isinstance(proposals, list):
                raise ValueError
            by_id = {str(item["stepId"]): item["parts"] for item in proposals}
            if len(by_id) != len(proposals):
                raise ValueError
            allowed = {str(step.get("stepId")) for step in eligible}
            if not set(by_id).issubset(allowed):
                raise ValueError
            for parts in by_id.values():
                if (
                    not isinstance(parts, list)
                    or len(parts) > 8
                    or any(
                        not isinstance(part, str) or not part.strip() or len(part) > 300
                        for part in parts
                    )
                ):
                    raise ValueError
        except (ValueError, KeyError, TypeError, DepthVariantError):
            raise HTTPException(502, detail={"code": "calculation_parts_invalid_output"}) from None
        updated = []
        for raw in variant["steps"]:
            step = dict(raw)
            parts = by_id.get(str(step.get("stepId")), [])
            if len(parts) >= 2:
                step["pendingParts"] = [part.strip() for part in parts]
                step["partsReviewStatus"] = "pending_review"
                generated += 1
            updated.append(step)
        segment.calculation_variant = {**variant, "steps": updated}
        audit = await session.get(AiGatewayCall, result.call_id)
        if audit:
            cost += audit.estimated_cost_usd
        tokens_in += result.input_tokens
        tokens_out += result.output_tokens
    await session.commit()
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
    principal: PrincipalDependency,
    session: DatabaseSession,
):
    lesson, actor = await _lesson_for_review(session, principal, lesson_id)
    segments = list(
        await session.scalars(
            select(LessonSegment)
            .where(
                LessonSegment.lesson_id == lesson.id,
            )
            .order_by(LessonSegment.sequence_order)
            .with_for_update()
        )
    )
    material, _ = _calculation_parts_material(segments)
    digest = _hash(material)
    if digest != payload.expected_content_hash:
        raise HTTPException(409, detail={"code": "review_content_changed"})
    pending = any(
        step.get("pendingParts")
        for segment in segments
        for step in (segment.calculation_variant or {}).get("steps", [])
    )
    if not pending:
        raise HTTPException(409, detail={"code": "no_calculation_parts_to_approve"})
    now = datetime.now(UTC)
    reviewer_name = " ".join(part for part in (actor.first_name, actor.last_name) if part)
    session.add(
        LessonReviewSignoff(
            lesson_id=lesson.id,
            kind="calculation_parts",
            approved_by=actor.id,
            approved_by_name=reviewer_name or actor.email or str(actor.id),
            approved_at=now,
            content_hash=digest,
            content_snapshot=material,
        )
    )
    for segment in segments:
        variant = segment.calculation_variant or {}
        if not variant:
            continue
        changed = False
        steps = []
        for raw in variant.get("steps", []):
            step = dict(raw)
            parts = step.pop("pendingParts", None)
            if parts:
                step["parts"] = parts
                step["partsReviewStatus"] = "approved"
                changed = True
            steps.append(step)
        if changed:
            segment.calculation_variant = {**variant, "steps": steps}
    await session.commit()
    return await _review_result(session, lesson)


class KeyPointAmendment(BaseModel):
    model_config = CAMEL_CONFIG

    text: Annotated[str, Field(min_length=1, max_length=400)]


async def _key_point_rows(
    session: AsyncSession,
    lesson_id: UUID,
) -> list[tuple[LessonKeyPoint, str | None]]:
    rows = await session.execute(
        select(LessonKeyPoint, LessonSegment.title)
        .join(LessonSegment, LessonSegment.id == LessonKeyPoint.segment_id)
        .where(LessonKeyPoint.lesson_id == lesson_id)
        .order_by(LessonSegment.sequence_order, LessonKeyPoint.position)
    )
    return [(point, title) for point, title in rows.all()]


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


async def _lesson_for_review(
    session: AsyncSession,
    principal: PrincipalDependency,
    lesson_id: UUID,
) -> tuple[Lesson, User]:
    actor = await require_school_actor(session, principal, roles=REVIEW_ROLES)
    lesson = await session.get(Lesson, lesson_id, with_for_update=True)
    if lesson is None or lesson.school_id != actor.school_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Lesson not found")
    return lesson, actor


async def _point_for_review(
    session: AsyncSession,
    lesson: Lesson,
    key_point_id: UUID,
) -> LessonKeyPoint:
    point = await session.get(LessonKeyPoint, key_point_id)
    if point is None or point.lesson_id != lesson.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Key point not found")
    return point


def _resolve(point: LessonKeyPoint, *, state: KeyPointReviewState, actor: User) -> None:
    point.review_state = state
    point.resolved_at = datetime.now(UTC)
    point.resolved_by = actor.id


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
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> LessonReviewResponse:
    """A teacher read the point and let it stand."""

    lesson, actor = await _lesson_for_review(session, principal, lesson_id)
    point = await _point_for_review(session, lesson, key_point_id)
    if point.review_state not in RESOLVED_STATES:
        _resolve(point, state=KeyPointReviewState.ACCEPTED, actor=actor)
        await session.commit()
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


async def _write_through(session: AsyncSession, point: LessonKeyPoint) -> None:
    """Put the teacher's decision into the variant a child is served."""

    segment = await session.get(LessonSegment, point.segment_id)
    if segment is None:
        return
    points = await session.scalars(
        select(LessonKeyPoint)
        .where(LessonKeyPoint.segment_id == point.segment_id)
        .order_by(LessonKeyPoint.position)
    )
    kept = [item.text for item in points if item.review_state is not KeyPointReviewState.REMOVED]
    segment.text_variant = {**(segment.text_variant or {}), "keyPoints": kept}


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


def _hash(snapshot: Any) -> str:
    return hashlib.sha256(json.dumps(snapshot, sort_keys=True, default=str).encode()).hexdigest()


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
    return list(
        await session.scalars(
            select(LessonSegment)
            .where(LessonSegment.lesson_id == lesson_id)
            .order_by(LessonSegment.sequence_order, LessonSegment.id)
        )
    )


async def _current_checks_signoff(
    session: AsyncSession, lesson: Lesson
) -> LessonReviewSignoff | None:
    """The checks sign-off that covers the lesson as it stands, if there is one."""

    record = await session.scalar(
        select(LessonReviewSignoff)
        .where(
            LessonReviewSignoff.lesson_id == lesson.id,
            LessonReviewSignoff.kind == "checks",
            LessonReviewSignoff.invalidated_at.is_(None),
        )
        .order_by(LessonReviewSignoff.approved_at.desc(), LessonReviewSignoff.id.desc())
        .limit(1)
    )
    if record is None:
        return None
    material, _ = _checks_material(await _lesson_segments(session, lesson.id), lesson)
    return record if record.content_hash in checks_signoff_hashes(material) else None


async def _invalidate_signoffs(session, lesson_id, kind):
    await session.execute(
        update(LessonReviewSignoff)
        .where(
            LessonReviewSignoff.lesson_id == lesson_id,
            LessonReviewSignoff.kind == kind,
            LessonReviewSignoff.invalidated_at.is_(None),
        )
        .values(invalidated_at=datetime.now(UTC))
    )
    forget_approvals(session, lesson_id)


async def _review_material(session, lesson):
    rows = await _key_point_rows(session, lesson.id)
    segments = list(
        await session.scalars(
            select(LessonSegment)
            .where(LessonSegment.lesson_id == lesson.id)
            .order_by(LessonSegment.sequence_order, LessonSegment.id)
        )
    )
    points = [
        {
            "id": str(point.id),
            "segmentId": str(point.segment_id),
            "text": point.text,
            "source": point.source_text,
            "omitted": point.review_state == KeyPointReviewState.REMOVED,
        }
        for point, _ in rows
    ]
    sources = [{"segmentId": str(segment.id), "body": segment.body} for segment in segments]
    key_material = [*sources, *points]
    rewrites = []
    for segment in segments:
        for kind in ("simplified", "expanded"):
            item = (segment.depth_variants or {}).get(kind)
            if isinstance(item, dict) and item.get("body"):
                rewrites.append(
                    {
                        "segmentId": str(segment.id),
                        "kind": kind,
                        "body": item["body"],
                        "source": segment.body,
                    }
                )
    return rows, segments, key_material, rewrites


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


def forget_approvals(session, lesson_id=None) -> None:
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
def _forget_approvals_on_write(session, flush_context, instances) -> None:
    if not session.info.get(_APPROVALS_MEMO):
        return
    for item in (*session.new, *session.dirty, *session.deleted):
        if isinstance(item, _APPROVAL_INPUTS):
            forget_approvals(session)
            return


def money(value: object) -> str:
    """A cost as a plain decimal string, never in scientific notation.

    str() on a Decimal uses exponent notation whenever the exponent makes it
    shorter, so a zero cost quantised to eight places came out as "0E-8" and
    a console rendered that to a teacher. Decimal keeps the arithmetic exact;
    only the spelling changes here.
    """
    from decimal import Decimal, InvalidOperation

    try:
        amount = Decimal(str(value or 0))
    except (InvalidOperation, ValueError):
        return "0.00"
    if amount == 0:
        return "0.00"
    # Trim the trailing zeros an 8-place column carries, but never below
    # whole pennies, so a real cost still reads as money.
    trimmed = amount.normalize()
    if -trimmed.as_tuple().exponent < 2:
        trimmed = trimmed.quantize(Decimal("0.01"))
    return f"{trimmed:f}"


async def _signed_off_by_its_own_learner(session, lesson) -> bool:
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
    author = await session.get(User, lesson.created_by_user_id)
    return author is not None and author.account_type == "individual"


async def approved_check_ids(session: Any, lesson_id: Any) -> Any:
    memo = session.info.setdefault(_APPROVALS_MEMO, {})
    key = ("checks", str(lesson_id))
    if key not in memo:
        memo[key] = await _approved_check_ids(session, lesson_id)
    return memo[key]


async def _approved_check_ids(session, lesson_id):
    from nevo.api.lesson_contracts import checkpoint_payloads

    segments = list(
        await session.scalars(
            select(LessonSegment)
            .where(LessonSegment.lesson_id == lesson_id)
            .order_by(LessonSegment.sequence_order, LessonSegment.id)
        )
    )
    lesson = await session.get(Lesson, lesson_id)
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
    approval = await session.scalar(
        select(LessonReviewSignoff)
        .where(
            LessonReviewSignoff.lesson_id == lesson_id,
            LessonReviewSignoff.kind == "checks",
            LessonReviewSignoff.invalidated_at.is_(None),
        )
        .order_by(LessonReviewSignoff.approved_at.desc(), LessonReviewSignoff.id.desc())
        .limit(1)
    )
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


async def approved_level_ids(session, lesson_id):
    """Question ids whose mastery level a person wrote or the current checks sign-off covers.

    Keys match approved_check_ids: (owner id, question id), where the owner of an
    end-of-lesson question is the lesson itself.
    """
    memo = session.info.setdefault(_APPROVALS_MEMO, {})
    key = ("levels", str(lesson_id))
    if key not in memo:
        memo[key] = await _approved_level_ids(session, lesson_id)
    return memo[key]


async def _approved_level_ids(session, lesson_id):
    lesson = await session.get(Lesson, lesson_id)
    if lesson is None:
        return set()
    segments = list(
        await session.scalars(
            select(LessonSegment)
            .where(LessonSegment.lesson_id == lesson_id)
            .order_by(LessonSegment.sequence_order, LessonSegment.id)
        )
    )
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
    approval = await session.scalar(
        select(LessonReviewSignoff)
        .where(
            LessonReviewSignoff.lesson_id == lesson_id,
            LessonReviewSignoff.kind == "checks",
            LessonReviewSignoff.invalidated_at.is_(None),
        )
        .order_by(LessonReviewSignoff.approved_at.desc(), LessonReviewSignoff.id.desc())
        .limit(1)
    )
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


async def review_complete_map(session, lesson_ids):
    """Calculate library readiness in three reads, without loading review media.

    require_checks used to be a parameter, and the library's can_assign flag
    passed it False - so a lesson whose questions nobody had approved was
    offered as assignable, and the child met fewer questions than the
    teacher had set. Lydia's ruling of 7 November leaves no case where
    checks are excluded, so there is no longer a way to ask for that.
    """
    if not lesson_ids:
        return {}
    lessons_by_id = {
        lesson.id: lesson
        for lesson in await session.scalars(select(Lesson).where(Lesson.id.in_(lesson_ids)))
    }
    segments_by_lesson = defaultdict(list)
    for segment in await session.scalars(
        select(LessonSegment)
        .where(LessonSegment.lesson_id.in_(lesson_ids))
        .order_by(LessonSegment.lesson_id, LessonSegment.sequence_order, LessonSegment.id)
    ):
        segments_by_lesson[segment.lesson_id].append(segment)
    points_by_lesson = defaultdict(list)
    for point in await session.scalars(
        select(LessonKeyPoint)
        .join(LessonSegment, LessonSegment.id == LessonKeyPoint.segment_id)
        .where(LessonKeyPoint.lesson_id.in_(lesson_ids))
        .order_by(LessonKeyPoint.lesson_id, LessonSegment.sequence_order, LessonKeyPoint.position)
    ):
        points_by_lesson[point.lesson_id].append(point)
    approvals_by_lesson = defaultdict(dict)
    for record in await session.scalars(
        select(LessonReviewSignoff)
        .where(LessonReviewSignoff.lesson_id.in_(lesson_ids))
        .order_by(
            LessonReviewSignoff.lesson_id,
            LessonReviewSignoff.approved_at.desc(),
            LessonReviewSignoff.id.desc(),
        )
    ):
        approvals_by_lesson[record.lesson_id].setdefault(record.kind, record)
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


async def _review_result(session, lesson):
    from nevo.api.deferred_media import _view as media_view
    from nevo.api.deferred_media import media_summary, reviewable_media

    rows, segments, points, rewrites = await _review_material(session, lesson)
    guided_material, guided_views, pending_guided_count = _guided_steps_material(segments)
    concept_names = {
        str(item.id): item.name
        for item in await session.scalars(select(Concept).where(Concept.lesson_id == lesson.id))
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
    for record in await session.scalars(
        select(LessonReviewSignoff)
        .where(LessonReviewSignoff.lesson_id == lesson.id)
        .order_by(LessonReviewSignoff.approved_at.desc(), LessonReviewSignoff.id.desc())
    ):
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
        }
    )


async def _bulk_approve(session, lesson, actor, payload, kind):
    rows, segments, points, rewrites = await _review_material(session, lesson)
    if lesson.status not in {"completed", "completed_with_review"} or not segments:
        raise HTTPException(
            409,
            detail={
                "code": "lesson_not_ready_for_review",
                "message": "Wait for the lesson to finish processing before approving.",
            },
        )
    material = points if kind == "key_points" else rewrites
    digest = _hash(material)
    if digest != payload.expected_content_hash:
        raise HTTPException(
            409,
            detail={
                "code": "review_content_changed",
                "message": "The lesson changed. Read it again before approving.",
            },
        )
    if kind == "key_points" and any(
        not any(point.segment_id == segment.id for point, _ in rows) for segment in segments
    ):
        raise HTTPException(
            409,
            detail={
                "code": "key_point_decision_required",
                "message": "Add or omit each missing key point before approving.",
            },
        )
    if kind == "rewrites" and not rewrites:
        raise HTTPException(
            409,
            detail={
                "code": "no_rewrites_to_approve",
                "message": "This lesson has no rewrites to approve.",
            },
        )
    if kind == "rewrites":
        from nevo.api.lesson_contracts import depth_retains_key_terms

        invalid = [
            {"segmentId": str(segment.id), "variant": key}
            for segment in segments
            for key in ("simplified", "expanded")
            if isinstance(item := (segment.depth_variants or {}).get(key), dict)
            and item.get("body")
            and not depth_retains_key_terms(item, segment.text_variant)
        ]
        if invalid:
            raise HTTPException(
                409,
                detail={
                    "code": "rewrite_missing_key_terms",
                    "message": (
                        "Edit the listed rewrites so they retain the lesson's key "
                        "terms before approval."
                    ),
                    "rewrites": invalid,
                },
            )
    latest = await session.scalar(
        select(LessonReviewSignoff)
        .where(LessonReviewSignoff.lesson_id == lesson.id, LessonReviewSignoff.kind == kind)
        .order_by(LessonReviewSignoff.approved_at.desc(), LessonReviewSignoff.id.desc())
        .limit(1)
    )
    now = datetime.now(UTC)
    reuse = (
        latest is not None
        and latest.content_hash == digest
        and latest.approved_by == actor.id
        and latest.invalidated_at is None
    )
    if not reuse:
        session.add(
            LessonReviewSignoff(
                lesson_id=lesson.id,
                kind=kind,
                approved_by=actor.id,
                approved_by_name=" ".join(
                    part for part in (actor.first_name, actor.last_name) if part
                )
                or actor.email
                or str(actor.id),
                approved_at=now,
                content_hash=digest,
                content_snapshot=material,
            )
        )
    else:
        now = latest.approved_at
    reviewer = latest.approved_by if reuse else actor.id
    if kind == "key_points":
        for point, _ in rows:
            if point.review_state != KeyPointReviewState.REMOVED:
                point.review_state = (
                    KeyPointReviewState.AMENDED
                    if point.amended_text
                    else KeyPointReviewState.ACCEPTED
                )
                point.resolved_by, point.resolved_at = reviewer, now
    else:
        for segment in segments:
            variants = dict(segment.depth_variants or {})
            for key in ("simplified", "expanded"):
                if isinstance(variants.get(key), dict) and variants[key].get("body"):
                    variants[key] = {
                        **variants[key],
                        "reviewStatus": "approved",
                        "reviewedBy": str(reviewer),
                        "reviewedAt": now.isoformat(),
                    }
            segment.depth_variants = variants
    await session.commit()
    return await _review_result(session, lesson)


@router.post(
    "/lessons/{lesson_id}/key-points/approve-all",
    response_model=LessonReviewResponse,
    responses={409: {"description": "review_content_changed or key_point_decision_required"}},
)
async def approve_all_key_points(
    lesson_id: UUID,
    payload: BulkReviewRequest,
    principal: PrincipalDependency,
    session: DatabaseSession,
):
    """One professional sign-off over the lesson's complete key-point set."""
    lesson, actor = await _lesson_for_review(session, principal, lesson_id)
    return await _bulk_approve(session, lesson, actor, payload, "key_points")


@router.post(
    "/lessons/{lesson_id}/rewrites/approve-all",
    response_model=LessonReviewResponse,
    responses={409: {"description": "review_content_changed or no_rewrites_to_approve"}},
)
async def approve_all_rewrites(
    lesson_id: UUID,
    payload: BulkReviewRequest,
    principal: PrincipalDependency,
    session: DatabaseSession,
):
    """One sign-off over all existing Simplify/Expand rewrites; no generation."""
    lesson, actor = await _lesson_for_review(session, principal, lesson_id)
    return await _bulk_approve(session, lesson, actor, payload, "rewrites")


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
    segments = list(
        await session.scalars(
            select(LessonSegment)
            .where(LessonSegment.lesson_id == lesson.id)
            .order_by(LessonSegment.sequence_order, LessonSegment.id)
            .with_for_update()
        )
    )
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
    session.add(
        LessonReviewSignoff(
            lesson_id=lesson.id,
            kind="checks",
            approved_by=actor.id,
            approved_by_name=reviewer_name or actor.email or str(actor.id),
            approved_at=datetime.now(UTC),
            content_hash=digest,
            content_snapshot=signoff_material,
        )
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
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> LessonReviewResponse:
    """Teacher sign-off over all generated, answer-bearing guided steps."""

    lesson, actor = await _lesson_for_review(session, principal, lesson_id)
    segments = list(
        await session.scalars(
            select(LessonSegment)
            .where(LessonSegment.lesson_id == lesson.id)
            .order_by(LessonSegment.sequence_order, LessonSegment.id)
            .with_for_update()
        )
    )
    material, _, pending_count = _guided_steps_material(segments)
    digest = _hash(material)
    if digest != payload.expected_content_hash:
        raise HTTPException(
            409,
            detail={
                "code": "review_content_changed",
                "message": "The lesson changed. Read the guided steps again before approving.",
            },
        )
    if not material:
        raise HTTPException(
            409,
            detail={
                "code": "no_guided_steps_to_approve",
                "message": "This lesson has no generated guided steps awaiting review.",
            },
        )
    latest = await session.scalar(
        select(LessonReviewSignoff)
        .where(
            LessonReviewSignoff.lesson_id == lesson.id,
            LessonReviewSignoff.kind == "guided_steps",
        )
        .order_by(LessonReviewSignoff.approved_at.desc(), LessonReviewSignoff.id.desc())
        .limit(1)
    )
    now = datetime.now(UTC)
    if pending_count:
        reviewer_name = (
            " ".join(part for part in (actor.first_name, actor.last_name) if part)
            or actor.email
            or str(actor.id)
        )
        session.add(
            LessonReviewSignoff(
                lesson_id=lesson.id,
                kind="guided_steps",
                approved_by=actor.id,
                approved_by_name=reviewer_name,
                approved_at=now,
                content_hash=digest,
                content_snapshot=material,
            )
        )
        for segment in segments:
            checkpoints = [dict(question) for question in segment.comprehension_checkpoints or []]
            changed = False
            for question in checkpoints:
                pending_steps = question.pop("pendingGuidedSteps", None)
                if pending_steps:
                    question["guidedSteps"] = pending_steps
                    question["guidedStepsReviewStatus"] = "approved"
                    changed = True
                elif (
                    question.get("guidedSteps")
                    and question.get("guidedStepsReviewStatus") == "pending_review"
                ):
                    question["guidedStepsReviewStatus"] = "approved"
                    changed = True
            if changed:
                segment.comprehension_checkpoints = checkpoints
    elif latest is None or latest.content_hash != digest or latest.invalidated_at is not None:
        raise HTTPException(
            409,
            detail={
                "code": "guided_steps_already_reviewed",
                "message": "These guided steps were already reviewed; refresh the lesson review.",
            },
        )
    await session.commit()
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
    segment = await session.get(LessonSegment, segment_id)
    if not segment or segment.lesson_id != lesson.id:
        raise HTTPException(404, detail="Segment not found")
    points = list(
        await session.scalars(select(LessonKeyPoint).where(LessonKeyPoint.segment_id == segment.id))
    )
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
        else LessonKeyPoint(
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
    segment = await session.get(LessonSegment, segment_id)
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
        variants[variant] = changed
        segment.depth_variants = variants
        await session.commit()
    return await _review_result(session, lesson)


async def outstanding_key_points(
    session: AsyncSession,
    lesson_ids: list[UUID],
) -> dict[UUID, int]:
    """How many points each lesson is still waiting on.

    Shared with the assignment gate, so "ready" means the same thing to the
    screen that counts down and to the endpoint that refuses.
    """

    if not lesson_ids:
        return {}
    rows = await session.execute(
        select(LessonKeyPoint.lesson_id, func.count(LessonKeyPoint.id))
        .where(
            LessonKeyPoint.lesson_id.in_(lesson_ids),
            LessonKeyPoint.review_state == KeyPointReviewState.UNSURE,
        )
        .group_by(LessonKeyPoint.lesson_id)
    )
    return dict(rows.all())  # type: ignore[arg-type]
