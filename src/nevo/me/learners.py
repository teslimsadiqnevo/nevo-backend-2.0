"""Loading the /me learner behind a principal, and their own lessons.

A thin persistence helper shared by the /me routers, so none of them reach
into ``nevo.db.models`` directly for the one row they all start from.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from nevo.db.models.account import User
from nevo.db.models.content import Lesson


async def load_learner(session: AsyncSession, user_id: UUID) -> User | None:
    return await session.get(User, user_id)


async def own_lesson(session: AsyncSession, user_id: UUID, lesson_id: UUID) -> User | None:
    """The learner, if this lesson is theirs and personal (not a school's)."""

    learner = await session.get(User, user_id)
    lesson = await session.get(Lesson, lesson_id)
    if (
        learner is None
        or lesson is None
        or lesson.created_by_user_id != learner.id
        or lesson.school_id is not None
    ):
        return None
    return learner
