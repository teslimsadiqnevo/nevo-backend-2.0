"""Application logic for the lesson review screen, pulled out of the router.

Every function here used to live inline in ``nevo.api.lesson_review``. Most
of it moved unchanged; the router still owns request parsing and response
shaping, and a chunk of the review-and-sign-off machinery (the "checks"
hashing/approval cluster, and anything the test suite inspects by source
text or monkeypatches by module attribute - see
``tests/test_a_level_change_keeps_the_signoff.py`` and
``tests/test_approvals_are_memoised_within_one_request.py``) deliberately
stayed in the router file rather than being relocated here, because moving
it would silently break those characterization tests without changing a
single behaviour. Only the SQL inside that remaining cluster was factored
out, into ``nevo.lesson_review.repositories``.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.ai_gateway.errors import AiGatewayError
from nevo.ai_gateway.safety import LessonSafetyContext
from nevo.api.auth import PrincipalDependency
from nevo.api.product_common import require_class_access, require_school_actor
from nevo.db.models.account import User
from nevo.db.models.content import Lesson, LessonKeyPoint, LessonSegment
from nevo.domain.intelligence.vocabulary import KeyPointReviewState
from nevo.lesson_review import repositories

#: Who may review a lesson at all.
REVIEW_ROLES = {"teacher", "senco_admin", "other_admin"}

#: The states that mean a person has dealt with this key point.
RESOLVED_STATES = {
    KeyPointReviewState.ACCEPTED,
    KeyPointReviewState.AMENDED,
    KeyPointReviewState.REMOVED,
}

#: The four transfer kinds a lesson's end-of-lesson set is built from.
TRANSFER_KINDS = ("application_a", "application_b", "comparison", "judgement")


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


def _hash(snapshot: Any) -> str:
    return hashlib.sha256(json.dumps(snapshot, sort_keys=True, default=str).encode()).hexdigest()


def money(value: object) -> str:
    """A cost as a plain decimal string, never in scientific notation.

    str() on a Decimal uses exponent notation whenever the exponent makes it
    shorter, so a zero cost quantised to eight places came out as "0E-8" and
    a console rendered that to a teacher. Decimal keeps the arithmetic exact;
    only the spelling changes here.
    """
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


async def lesson_for_review(
    session: AsyncSession,
    principal: PrincipalDependency,
    lesson_id: UUID,
) -> tuple[Lesson, User]:
    actor = await require_school_actor(session, principal, roles=REVIEW_ROLES)
    lesson = await repositories.get_lesson(session, lesson_id, for_update=True)
    if lesson is None or lesson.school_id != actor.school_id:
        raise HTTPException(status_code=404, detail="Lesson not found")
    return lesson, actor


async def point_for_review(
    session: AsyncSession,
    lesson: Lesson,
    key_point_id: UUID,
) -> LessonKeyPoint:
    point = await repositories.get_key_point(session, key_point_id)
    if point is None or point.lesson_id != lesson.id:
        raise HTTPException(status_code=404, detail="Key point not found")
    return point


def resolve(point: LessonKeyPoint, *, state: KeyPointReviewState, actor: User) -> None:
    point.review_state = state
    point.resolved_at = datetime.now(UTC)
    point.resolved_by = actor.id


async def write_through(session: AsyncSession, point: LessonKeyPoint) -> None:
    """Put the teacher's decision into the variant a child is served."""

    segment = await repositories.get_segment(session, point.segment_id)
    if segment is None:
        return
    points = await repositories.list_key_points_for_segment(session, point.segment_id, ordered=True)
    kept = [item.text for item in points if item.review_state is not KeyPointReviewState.REMOVED]
    segment.text_variant = {**(segment.text_variant or {}), "keyPoints": kept}


async def review_material(session: AsyncSession, lesson: Lesson):
    rows = await repositories.list_key_point_rows(session, lesson.id)
    segments = await repositories.list_segments(session, lesson.id)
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


#: ``_guided_steps_material`` and ``_calculation_parts_material`` stay
#: defined inline in the router (see module docstring): each also renders
#: the API's pydantic ``*ReviewItem`` views, which this module deliberately
#: does not import. ``approve_all_guided_steps``/``approve_calculation_parts``
#: below need the *same* hashed material the review screen hashed, so they
#: import the one true implementation lazily (breaking the import cycle at
#: call time, once both modules have finished loading) rather than
#: duplicating hash-sensitive logic - duplicating it is exactly the kind of
#: drift SCRUM-308 was caused by.


def transfer_question(
    row: dict[str, Any], lesson_id: UUID, concept, concept_name: str, segment_id: UUID
) -> dict[str, Any]:
    """One generated transfer row as a stored end-of-lesson question."""
    from nevo.api.lesson_contracts import checkpoint_payloads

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


def check_transfer_set(questions: list[dict[str, Any]]) -> None:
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


def transfer_hash(item: dict[str, Any]) -> str:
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
        and approval.get("contentHash") == transfer_hash(item)
    )


def transfer_set(lesson: Lesson, concept_id: UUID) -> list[dict[str, Any]]:
    return [
        item
        for item in lesson.assessment or []
        if item.get("transferKind") and str(item.get("conceptId")) == str(concept_id)
    ]


async def outstanding_key_points(session: AsyncSession, lesson_ids: list[UUID]) -> dict[UUID, int]:
    """How many points each lesson is still waiting on.

    Shared with the assignment gate, so "ready" means the same thing to the
    screen that counts down and to the endpoint that refuses.
    """

    if not lesson_ids:
        return {}
    return await repositories.count_outstanding_key_points(session, lesson_ids)


# --------------------------------------------------------------------------
# Handlers whose full mutation logic is independent of the checks/sign-off
# cluster (no call into _invalidate_signoffs, forget_approvals or the
# checks-material hashing), so they can live here without the risk of a
# circular import back into the router. Each still leaves the final
# response shaping (and, where relevant, the trailing _review_result call)
# to the router.
# --------------------------------------------------------------------------


async def write_calculation_support(
    session: AsyncSession,
    gateway,
    lesson: Lesson,
    actor: User,
    segment_id: UUID,
    step_id: str,
    payload,
) -> tuple[LessonSegment, datetime]:
    from nevo.api.ai_gateway import public_ai_error

    segment = await repositories.get_segment(session, segment_id, for_update=True)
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
            context=_ai_request_context(actor),
        )
    except AiGatewayError as error:
        raise public_ai_error(error, audience="teacher") from error
    now = datetime.now(UTC)
    target["conceptExplanation"] = payload.concept_explanation
    target["miniSteps"] = [
        mini.model_dump(by_alias=True, exclude_none=True) for mini in payload.mini_steps
    ]
    target["supportReviewStatus"] = "approved"
    # S117: saving is the review of anything Nevo proposed for this step.
    target.pop("proposedSupport", None)
    target["supportApprovedBy"] = str(actor.id)
    target["supportApprovedAt"] = now.isoformat()
    segment.calculation_variant = {**variant, "steps": steps}
    await session.commit()
    return segment, now


async def approve_class_practical(
    session: AsyncSession,
    gateway,
    lesson: Lesson,
    actor: User,
    segment_id: UUID,
    payload,
) -> dict[str, Any]:
    from nevo.api.ai_gateway import public_ai_error

    segment = await repositories.get_segment(session, segment_id, for_update=True)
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
                context=_ai_request_context(actor),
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
    return {"segment_id": segment.id, **record}


def _ai_request_context(actor: User):
    from nevo.domain.ai_gateway.entities import AiRequestContext

    return AiRequestContext(requester_user_id=actor.id, school_id=actor.school_id, student_id=None)


async def class_practicals_rows(
    session: AsyncSession,
    principal: PrincipalDependency,
    class_id: UUID,
) -> list[tuple[Lesson, LessonSegment]]:
    """The class practicals on the lessons a class has (C26, S63 part 1).

    A practical is saved on the lesson section (PUT .../segments/{id}/
    class-practical), not on a class: one decision covers every class that
    is given that lesson. This read gathers, for one class, the decisions on
    the lessons it has open (assigned to the class, or to any child in it,
    and not cancelled).
    """
    actor = await require_school_actor(session, principal, roles=REVIEW_ROLES)
    await require_class_access(session, actor, class_id)
    return await repositories.class_practical_rows(session, class_id, actor.school_id)


async def generate_calculation_parts(
    session: AsyncSession,
    gateway,
    lesson: Lesson,
    actor: User,
) -> tuple[int, int, int, Any]:
    """Generate pending calculation parts for every eligible step. Returns
    (generated_step_count, input_tokens, output_tokens, cost)."""
    from nevo.content_parsing.depth import DepthVariantError, _json_payload
    from nevo.domain.ai_gateway.entities import AiGenerationRequest
    from nevo.domain.ai_gateway.vocabulary import AiService

    segments = await repositories.list_segments(session, lesson.id, for_update=True)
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
        audit = await repositories.get_ai_gateway_call(session, result.call_id)
        if audit:
            cost += audit.estimated_cost_usd
        tokens_in += result.input_tokens
        tokens_out += result.output_tokens
    await session.commit()
    return generated, tokens_in, tokens_out, cost


async def approve_calculation_parts(
    session: AsyncSession, lesson: Lesson, actor: User, payload
) -> None:
    from nevo.api.lesson_review import _calculation_parts_material

    segments = await repositories.list_segments(session, lesson.id, for_update=True)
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
    await repositories.create_signoff(
        session,
        lesson_id=lesson.id,
        kind="calculation_parts",
        approved_by=actor.id,
        approved_by_name=reviewer_name or actor.email or str(actor.id),
        approved_at=now,
        content_hash=digest,
        content_snapshot=material,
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


async def approve_all_guided_steps(
    session: AsyncSession, lesson: Lesson, actor: User, payload
) -> None:
    from nevo.api.lesson_review import _guided_steps_material

    segments = await repositories.list_segments(session, lesson.id, for_update=True)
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
    latest = await repositories.latest_signoff(
        session, lesson.id, "guided_steps", only_active=False
    )
    now = datetime.now(UTC)
    if pending_count:
        reviewer_name = (
            " ".join(part for part in (actor.first_name, actor.last_name) if part)
            or actor.email
            or str(actor.id)
        )
        await repositories.create_signoff(
            session,
            lesson_id=lesson.id,
            kind="guided_steps",
            approved_by=actor.id,
            approved_by_name=reviewer_name,
            approved_at=now,
            content_hash=digest,
            content_snapshot=material,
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


async def bulk_approve(
    session: AsyncSession, lesson: Lesson, actor: User, payload, kind: str
) -> None:
    """Approve all key points, or all rewrites, in one professional sign-off."""

    rows, segments, points, rewrites = await review_material(session, lesson)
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
        # S115: a rewrite flagged for a closer look is held out of the
        # sign-off until someone edits it or clears the flag.
        flagged = [
            {"segmentId": str(segment.id), "variant": key}
            for segment in segments
            for key in ("simplified", "expanded")
            if isinstance(item := (segment.depth_variants or {}).get(key), dict)
            and item.get("flag")
        ]
        if flagged:
            raise HTTPException(
                409,
                detail={
                    "code": "rewrite_flagged",
                    "message": "Look again at the flagged rewrites before approving.",
                    "rewrites": flagged,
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
    latest = await repositories.latest_signoff(session, lesson.id, kind, only_active=False)
    now = datetime.now(UTC)
    reuse = (
        latest is not None
        and latest.content_hash == digest
        and latest.approved_by == actor.id
        and latest.invalidated_at is None
    )
    if not reuse:
        await repositories.create_signoff(
            session,
            lesson_id=lesson.id,
            kind=kind,
            approved_by=actor.id,
            approved_by_name=(
                " ".join(part for part in (actor.first_name, actor.last_name) if part)
                or actor.email
                or str(actor.id)
            ),
            approved_at=now,
            content_hash=digest,
            content_snapshot=material,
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


async def accept_key_point(
    session: AsyncSession, lesson: Lesson, actor: User, key_point_id: UUID
) -> None:
    """A teacher read the point and let it stand."""

    point = await point_for_review(session, lesson, key_point_id)
    if point.review_state not in RESOLVED_STATES:
        resolve(point, state=KeyPointReviewState.ACCEPTED, actor=actor)
        await session.commit()
