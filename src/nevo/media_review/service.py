"""Moved out of `nevo.api.deferred_media` verbatim.

Logic and transaction boundaries are unchanged: each endpoint still issues
its own `session.commit()` after calling into this module, exactly as the
router did before the move. HTTPException is still raised directly from
these functions (not via a domain exception caught in the router), matching
the pre-existing convention elsewhere in this codebase (e.g.
`nevo.intelligence.learning_runtime`) and because `product_learning.py` and
`lesson_review.py` already import `media_summary`, `_view`, and
`reviewable_media` directly and rely on that behaviour, not on catching a
custom exception type.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import ColumnElement, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.ai_gateway.safety import POLICY_VERSION
from nevo.api.product_common import require_school_actor
from nevo.content_parsing.deferred_media import source_hash
from nevo.content_parsing.media_contracts import MediaCounts, MediaPreparation
from nevo.db.models.content import Lesson, LessonSegment
from nevo.db.models.deferred_media import DeferredLessonMedia

WITHDRAWAL_UNDO_WINDOW = timedelta(hours=24)
REVIEW_EXCLUDED_FAILURES = frozenset({"content_safety_blocked", "answer_revealing_content"})


def reviewable_media() -> ColumnElement[bool]:
    return or_(
        DeferredLessonMedia.failure_code.is_(None),
        DeferredLessonMedia.failure_code.notin_(REVIEW_EXCLUDED_FAILURES),
    )


def listed_media() -> ColumnElement[bool]:
    """S151: the review lists also show a picture safety refused, with its note.

    It comes back as failed with no asset; the summary counts and the retry
    and approve routes keep using reviewable_media(), so it is never counted,
    retried or approved.
    """

    return or_(
        reviewable_media(),
        and_(
            DeferredLessonMedia.kind == "image",
            DeferredLessonMedia.failure_code == "content_safety_blocked",
        ),
    )


async def media_summary(session: AsyncSession, lesson_id: UUID):
    counts = {"image": MediaCounts(), "audio": MediaCounts()}
    rows = await session.execute(
        select(
            DeferredLessonMedia.kind,
            DeferredLessonMedia.status,
            func.count(),
        )
        .where(DeferredLessonMedia.lesson_id == lesson_id, reviewable_media())
        .group_by(
            DeferredLessonMedia.kind,
            DeferredLessonMedia.status,
        )
    )
    for kind, state, total in rows:
        counts[kind].total += total
        setattr(counts[kind], state, total)
    total = sum(c.total for c in counts.values())
    pending = sum(c.queued + c.processing for c in counts.values())
    awaiting = sum(c.awaiting_review for c in counts.values())
    failed = sum(c.failed + c.stale for c in counts.values())
    phase = (
        "not_requested"
        if not total
        else "preparing"
        if pending
        else "awaiting_review"
        if awaiting
        else "complete_with_errors"
        if failed
        else "complete"
    )
    return MediaPreparation(
        phase=phase, generation_complete=not pending, images=counts["image"], audio=counts["audio"]
    )


async def _lesson(session: AsyncSession, principal, lesson_id: UUID):
    actor = await require_school_actor(
        session, principal, roles={"teacher", "senco_admin", "other_admin"}
    )
    lesson = await session.get(Lesson, lesson_id, with_for_update=True)
    if lesson is None or lesson.school_id != actor.school_id:
        raise HTTPException(404, detail="Lesson not found")
    return actor


def _restore_unavailable_reason(job, segment, now):
    if job.status != "withdrawn" or job.withdrawn_at is None:
        return "media_not_withdrawn"
    if job.restored_at is not None:
        return "media_withdrawal_already_restored"
    if now >= job.withdrawn_at + WITHDRAWAL_UNDO_WINDOW:
        return "media_withdrawal_undo_expired"
    if source_hash(segment) != job.source_hash:
        return "media_restore_source_changed"
    result = job.result or {}
    if job.kind == "image":
        image = result.get("image") or {}
        if image.get("safetyPolicyVersion") != POLICY_VERSION or not image.get("imageUrl"):
            return "media_restore_review_required"
    else:
        narrations = result.get("stepNarrations") or []
        has_narration = any(
            isinstance(item, dict)
            and isinstance(item.get("stepId"), str)
            and isinstance(item.get("audio"), dict)
            for item in narrations
        )
        if job.approved_at is None or not (
            (result.get("audio") or {}).get("audioUrl") or has_narration
        ):
            return "media_restore_review_required"
    return None


def _view(job, segment):
    from nevo.content_parsing.media_contracts import LessonMediaItem

    now = datetime.now(UTC)
    unavailable_reason = (
        _restore_unavailable_reason(job, segment, now) if job.status == "withdrawn" else None
    )
    can_undo = unavailable_reason is None and job.status == "withdrawn"
    undo_until = (
        job.withdrawn_at + WITHDRAWAL_UNDO_WINDOW if can_undo and job.withdrawn_at else None
    )
    return LessonMediaItem(
        id=job.id,
        requested_by=job.requested_by,
        remade_at=job.remade_at,
        segment_id=job.segment_id,
        kind=job.kind,
        status=job.status,
        asset=job.result if job.result and job.status in {"awaiting_review", "approved"} else None,
        source_changed=source_hash(segment) != job.source_hash,
        failure_code=job.failure_code,
        created_at=job.created_at,
        completed_at=job.completed_at,
        approved_at=job.approved_at,
        approved_by=job.approved_by,
        approved_by_name=job.approved_by_name,
        withdrawn_at=job.withdrawn_at,
        withdrawn_by=job.withdrawn_by,
        withdrawn_by_name=job.withdrawn_by_name,
        withdrawal_reason=job.withdrawal_reason,
        withdrawal_reason_by=job.withdrawal_reason_by,
        withdrawal_reason_at=job.withdrawal_reason_at,
        can_undo=can_undo,
        undo_unavailable_reason=unavailable_reason,
        undo_available_until=undo_until,
        restored_at=job.restored_at,
        restored_by=job.restored_by,
        restored_by_name=job.restored_by_name,
        review_notes=_review_notes(job, segment),
    )


def _review_notes(job: Any, segment: Any) -> list[dict[str, object]]:
    """S116: the upload's note for a picture safety refused, on the item."""

    if job.kind != "image" or job.failure_code != "content_safety_blocked":
        return []
    from nevo.content_parsing.service import VISUAL_BLOCKED_MESSAGE

    return [
        {
            "code": "visual_blocked_by_safety",
            "segment": segment.segment_key,
            "message": VISUAL_BLOCKED_MESSAGE,
        }
    ]


async def _job(
    session: AsyncSession,
    lesson_id: UUID,
    media_id: UUID,
    *,
    require_current=True,
    allow_answer_revealing_retry=False,
):
    job = await session.get(DeferredLessonMedia, media_id, with_for_update=True)
    excluded_failure = job.failure_code in REVIEW_EXCLUDED_FAILURES if job else False
    answer_revealing_retry = (
        allow_answer_revealing_retry and job and job.failure_code == "answer_revealing_content"
    )
    if (
        job is None
        or job.lesson_id != lesson_id
        or (excluded_failure and not answer_revealing_retry)
    ):
        raise HTTPException(404, detail="Media preparation not found")
    segment = await session.get(LessonSegment, job.segment_id, with_for_update=True)
    if segment is None or (require_current and source_hash(segment) != job.source_hash):
        raise HTTPException(
            409,
            detail={
                "code": "media_source_changed",
                "message": "The section changed. Prepare its media again before approval.",
            },
        )
    return job, segment


async def _approve(session: AsyncSession, actor, lesson_id: UUID, media_id: UUID):
    job, segment = await _job(session, lesson_id, media_id)
    if job.status == "approved":
        return _view(job, segment)
    if job.status != "awaiting_review":
        raise HTTPException(
            409,
            detail={
                "code": "media_not_ready",
                "message": "This media is not ready for review yet.",
            },
        )
    result = job.result or {}
    if result.get("safetyPolicyVersion") != POLICY_VERSION:
        raise HTTPException(409, detail={"code": "media_safety_review_required"})
    if job.kind == "image":
        image = result.get("image") or {}
        if image.get("safetyPolicyVersion") != POLICY_VERSION or not image.get("imageUrl"):
            raise HTTPException(409, detail={"code": "media_safety_review_required"})
        segment.visual_variant = image
    else:
        if not (result.get("audio") or {}).get("audioUrl") and not result.get("stepNarrations"):
            raise HTTPException(409, detail={"code": "media_not_ready"})
        if result.get("audio"):
            segment.audio_variant = result["audio"]
        if result.get("stepNarrations"):
            calculation = deepcopy(segment.calculation_variant or {})
            narrations = {item["stepId"]: item["audio"] for item in result["stepNarrations"]}
            for step in calculation.get("steps", []):
                if step.get("stepId") in narrations:
                    step["narrationAudio"] = narrations[step["stepId"]]
            segment.calculation_variant = calculation
    modality = "visual" if job.kind == "image" else "audio"
    segment.available_modalities = list(
        dict.fromkeys([*(segment.available_modalities or []), modality])
    )
    job.status, job.approved_at = "approved", datetime.now(UTC)
    job.approved_by = actor.id
    job.approved_by_name = " ".join(filter(None, [actor.first_name, actor.last_name]))
    # The next asset can lock/reload this same section; preserve both writes
    # inside the transaction even though request sessions disable autoflush.
    await session.flush()
    return _view(job, segment)


async def _withdraw(job, segment, actor):
    if job.status == "withdrawn":
        return _view(job, segment)
    if job.status != "approved":
        raise HTTPException(409, detail={"code": "media_not_live"})
    if job.kind == "image":
        segment.visual_variant = None
    else:
        segment.audio_variant = None
        calculation = deepcopy(segment.calculation_variant or {})
        for step in calculation.get("steps", []):
            step.pop("narrationAudio", None)
        if calculation:
            segment.calculation_variant = calculation
    modality = "visual" if job.kind == "image" else "audio"
    segment.available_modalities = [
        item for item in (segment.available_modalities or []) if item != modality
    ]
    job.status = "withdrawn"
    job.withdrawn_at = datetime.now(UTC)
    job.withdrawn_by = actor.id
    job.withdrawn_by_name = " ".join(filter(None, [actor.first_name, actor.last_name]))
    job.withdrawal_reason = None
    job.withdrawal_reason_by = None
    job.withdrawal_reason_at = None
    job.restored_at = None
    job.restored_by = None
    job.restored_by_name = None
    return _view(job, segment)
