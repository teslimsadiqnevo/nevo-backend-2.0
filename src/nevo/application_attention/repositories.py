"""Persistence for the server-held away/return state of a lesson sitting."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.db.models.account import StudentClassEnrollment
from nevo.db.models.content import LessonSegment
from nevo.db.models.signal_event import LessonSession
from nevo.db.models.teacher_assignment import TeacherClassAssignment


async def active_sitting(session: AsyncSession, session_id: UUID) -> LessonSession | None:
    return await session.get(LessonSession, session_id, with_for_update=True)


async def segment_by_id(session: AsyncSession, segment_id: UUID) -> LessonSegment | None:
    return await session.get(LessonSegment, segment_id)


async def teacher_assigned_to_student(
    session: AsyncSession, teacher_id: UUID, student_id: UUID
) -> bool:
    assignment = await session.scalar(
        select(TeacherClassAssignment.id)
        .join(
            StudentClassEnrollment,
            StudentClassEnrollment.class_id == TeacherClassAssignment.class_id,
        )
        .where(
            TeacherClassAssignment.teacher_id == teacher_id,
            TeacherClassAssignment.removed_at.is_(None),
            StudentClassEnrollment.student_id == student_id,
        )
        .limit(1)
    )
    return assignment is not None


async def latest_active_sitting(session: AsyncSession, student_id: UUID) -> LessonSession | None:
    return await session.scalar(
        select(LessonSession)
        .where(
            LessonSession.student_id == student_id,
            LessonSession.session_type == "lesson",
            LessonSession.ended_at.is_(None),
            LessonSession.started_at >= datetime.now(UTC) - timedelta(hours=10),
        )
        .order_by(LessonSession.started_at.desc())
        .limit(1)
    )
