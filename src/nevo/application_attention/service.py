"""Server-held learner away state; the browser reports visibility, not cognition."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from nevo.application_attention import repositories
from nevo.application_attention.errors import ActiveSessionNotFound, LessonSectionNotFound
from nevo.db.models.signal_event import LessonSession
from nevo.intelligence.away_time import transition


async def record_transition(
    session: AsyncSession,
    *,
    student_id: UUID,
    session_id: UUID,
    segment_id: UUID,
    action: str,
    client_event_id: str | None,
    client_away_duration_ms: int | None,
    client_visible_for_ms: int | None,
) -> LessonSession:
    sitting = await repositories.active_sitting(session, session_id)
    if (
        sitting is None
        or sitting.student_id != student_id
        or sitting.ended_at is not None
        or sitting.lesson_id is None
    ):
        raise ActiveSessionNotFound
    segment = await repositories.segment_by_id(session, segment_id)
    if segment is None or segment.lesson_id != sitting.lesson_id:
        raise LessonSectionNotFound
    transition(
        sitting,
        action=action,
        segment_id=str(segment.id),
        client_event_id=client_event_id,
        client_away_duration_ms=client_away_duration_ms,
        client_visible_for_ms=client_visible_for_ms,
    )
    await session.commit()
    return sitting


async def student_in_teachers_class(
    session: AsyncSession, teacher_id: UUID, student_id: UUID
) -> bool:
    return await repositories.teacher_assigned_to_student(session, teacher_id, student_id)


async def teacher_view_sitting(session: AsyncSession, student_id: UUID) -> LessonSession | None:
    return await repositories.latest_active_sitting(session, student_id)
