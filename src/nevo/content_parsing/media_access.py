"""Whether a signed-in account may be re-issued a URL for stored lesson media."""

from __future__ import annotations

from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.ai_gateway.safety import POLICY_VERSION
from nevo.api.product_common import require_school_actor
from nevo.db.models.content import Lesson, LessonSegment
from nevo.db.models.deferred_media import DeferredLessonMedia
from nevo.intelligence.learner_scope import review_gate_applies


async def _matching_segments(session: AsyncSession, lookup_path: str) -> list[LessonSegment]:
    return list(
        await session.scalars(
            select(LessonSegment).where(
                or_(
                    LessonSegment.visual_variant["storagePath"].astext == lookup_path,
                    LessonSegment.audio_variant["storagePath"].astext == lookup_path,
                    LessonSegment.calculation_variant["steps"].contains(
                        [{"narrationAudio": {"storagePath": lookup_path}}]
                    ),
                )
            )
        )
    )


async def _pending_for_school(session: AsyncSession, school_id: UUID, lookup_path: str) -> bool:
    pending = await session.scalar(
        select(DeferredLessonMedia.id)
        .join(Lesson, Lesson.id == DeferredLessonMedia.lesson_id)
        .where(
            Lesson.school_id == school_id,
            DeferredLessonMedia.status.in_(["awaiting_review", "approved"]),
            DeferredLessonMedia.result["safetyPolicyVersion"].astext == POLICY_VERSION,
            or_(
                DeferredLessonMedia.result["image"]["storagePath"].astext == lookup_path,
                DeferredLessonMedia.result["audio"]["storagePath"].astext == lookup_path,
                DeferredLessonMedia.result["stepNarrations"].contains(
                    [{"audio": {"storagePath": lookup_path}}]
                ),
            ),
        )
        .limit(1)
    )
    return pending is not None


async def media_access_permitted(
    session: AsyncSession, principal, *, path: str, lookup_path: str
) -> bool:
    from nevo.api.product_learning import _lesson_for_actor

    for segment in await _matching_segments(session, lookup_path):
        try:
            actor, _ = await _lesson_for_actor(segment.lesson_id, principal, session)
        except HTTPException as error:
            if error.status_code in {403, 404, 409}:
                continue
            raise
        if actor.role == "student":
            if review_gate_applies(actor) and segment.needs_review and segment.approved_at is None:
                continue
            if (
                path.startswith("images/")
                and (segment.visual_variant or {}).get("safetyPolicyVersion") != POLICY_VERSION
            ):
                continue
        return True
    if principal.role in {"teacher", "senco_admin", "other_admin"}:
        actor = await require_school_actor(session, principal)
        return await _pending_for_school(session, actor.school_id, lookup_path)
    return False
