"""Rebuilding a lesson in place from its own stored segment text."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.db.models.content import Lesson, LessonSegment


@dataclass(frozen=True)
class RegenerationSource:
    lesson: Lesson
    source_text: str


async def source_for_regeneration(
    session: AsyncSession, lesson_id: UUID, school_id: UUID | None
) -> RegenerationSource | None:
    """The lesson and its stored text, if it belongs to this school.

    None when the lesson is not found or not this school's; a lesson found
    but with no non-empty segment body is returned with an empty
    ``source_text``, for the caller to refuse with its own 409.
    """

    lesson = await session.get(Lesson, lesson_id)
    if lesson is None or lesson.school_id != school_id:
        return None
    segments = list(
        await session.scalars(
            select(LessonSegment)
            .where(LessonSegment.lesson_id == lesson_id)
            .order_by(LessonSegment.sequence_order)
        )
    )
    source_text = "\n\n".join(segment.body.strip() for segment in segments if segment.body.strip())
    return RegenerationSource(lesson=lesson, source_text=source_text)
