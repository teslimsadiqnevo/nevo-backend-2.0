"""Server-held learner away state; the browser reports visibility, not cognition."""

from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.api.auth import PrincipalDependency
from nevo.api.consent import StudentLearningConsent
from nevo.api.dependencies import DatabaseSession
from nevo.api.product_common import actor_user
from nevo.api.response_models import CamelResponse
from nevo.application_attention import service
from nevo.application_attention.errors import ActiveSessionNotFound, LessonSectionNotFound
from nevo.db.models.content import LessonSegment
from nevo.db.models.signal_event import LessonSession

router = APIRouter(prefix="/api/v1", tags=["learning product"])


class AttentionTransition(BaseModel):
    action: Literal["away", "return"]
    segment_id: UUID = Field(alias="segmentId")
    client_event_id: UUID | None = Field(default=None, alias="clientEventId")
    client_away_duration_ms: int | None = Field(
        default=None,
        alias="clientAwayDurationMs",
        ge=0,
        le=36_000_000,
        description="Elapsed away time measured on the device; only valid on return.",
    )
    client_visible_for_ms: int | None = Field(
        default=None,
        alias="clientVisibleForMs",
        ge=0,
        le=36_000_000,
        description=(
            "How long the page has been visible when this return was sent. "
            "Lets the server date the return as arrival minus this, instead of "
            "as arrival, which is what a first return waiting 8 to 12 seconds "
            "for the sitting id needs. Only valid on return."
        ),
    )


class AttentionState(CamelResponse):
    session_id: UUID
    student_id: UUID
    away: bool
    state: Literal["away", "returned", "unknown"]
    segment_id: UUID | None = None
    away_since: datetime | None = None
    recorded_at: datetime | None = None
    timing_source: Literal["server_arrival", "client_elapsed_duration"] | None = None
    source: Literal["browser_visibility_report"] = "browser_visibility_report"


def _view(sitting: LessonSession) -> AttentionState:
    attention = (sitting.delivery_state or {}).get("attention") or {}
    current = attention.get("open") or {}
    latest = (attention.get("intervals") or [{}])[-1]
    recorded = current.get("awayAt") or latest.get("returnedAt")
    fresh = bool(
        recorded and datetime.fromisoformat(recorded) >= datetime.now(UTC) - timedelta(minutes=5)
    )
    return AttentionState(
        session_id=sitting.id,
        student_id=sitting.student_id,
        away=bool(current) and fresh,
        state="away" if current and fresh else "returned" if recorded and fresh else "unknown",
        segment_id=current.get("segmentId"),
        away_since=current.get("awayAt"),
        recorded_at=recorded,
        timing_source=(current or latest).get("timingSource", "server_arrival")
        if recorded
        else None,
    )


@router.post("/students/me/sessions/{session_id}/attention", response_model=AttentionState)
async def record_attention_transition(
    session_id: UUID,
    payload: AttentionTransition,
    principal: PrincipalDependency,
    session: DatabaseSession,
    consent: StudentLearningConsent = None,
) -> AttentionState:
    del consent
    student = await actor_user(session, principal)
    if student.role.value != "student":
        raise HTTPException(403, detail={"code": "student_required"})
    if payload.client_away_duration_ms is not None and payload.action != "return":
        raise HTTPException(422, detail={"code": "away_duration_requires_return"})
    if payload.client_visible_for_ms is not None and payload.action != "return":
        raise HTTPException(422, detail={"code": "visible_for_requires_return"})
    try:
        sitting = await service.record_transition(
            session,
            student_id=student.id,
            session_id=session_id,
            segment_id=payload.segment_id,
            action=payload.action,
            client_event_id=str(payload.client_event_id) if payload.client_event_id else None,
            client_away_duration_ms=payload.client_away_duration_ms,
            client_visible_for_ms=payload.client_visible_for_ms,
        )
    except ActiveSessionNotFound as error:
        raise HTTPException(404, detail={"code": "active_session_not_found"}) from error
    except LessonSectionNotFound as error:
        raise HTTPException(404, detail={"code": "lesson_section_not_found"}) from error
    return _view(sitting)


@router.get("/teachers/students/{student_id}/attention", response_model=AttentionState | None)
async def teacher_student_attention(
    student_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> AttentionState | None:
    if principal.role != "teacher":
        raise HTTPException(403, detail={"code": "class_teacher_required"})
    if not await service.student_in_teachers_class(session, principal.user_id, student_id):
        raise HTTPException(404, detail={"code": "student_not_in_teachers_class"})
    sitting = await service.teacher_view_sitting(session, student_id)
    return _view(sitting) if sitting is not None else None


class ClassAttentionRow(CamelResponse):
    student_id: UUID
    first_name: str | None = None
    last_name: str | None = None
    #: Null when the child is not in a lesson now.
    attention: AttentionState | None = None
    #: S139: which lesson, and which part of it, for C22's "Lesson paused at
    #: {the part}". Null with no sitting, or where it is not recorded.
    lesson_id: UUID | None = None
    lesson_title: str | None = None
    segment_title: str | None = None


@router.get("/classes/{class_id}/attention", response_model=list[ClassAttentionRow])
async def class_attention(
    class_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> list[ClassAttentionRow]:
    """S112: who in a class has stepped away, for C22.

    The per-child read for every child in a class the teacher teaches, in
    one call. The same rule applies: a teacher of the class only. Still as
    good as the focus timing behind it (S30).
    """

    from sqlalchemy import select

    from nevo.db.models.account import StudentClassEnrollment, User
    from nevo.db.models.content import Lesson
    from nevo.db.models.teacher_assignment import TeacherClassAssignment

    if principal.role != "teacher":
        raise HTTPException(403, detail={"code": "class_teacher_required"})
    teaches = await session.scalar(
        select(TeacherClassAssignment.id).where(
            TeacherClassAssignment.class_id == class_id,
            TeacherClassAssignment.teacher_id == principal.user_id,
            TeacherClassAssignment.removed_at.is_(None),
        )
    )
    if teaches is None:
        raise HTTPException(404, detail={"code": "class_not_taught"})
    children = await session.scalars(
        select(User)
        .join(StudentClassEnrollment, StudentClassEnrollment.student_id == User.id)
        .where(StudentClassEnrollment.class_id == class_id)
        .order_by(User.first_name, User.last_name)
    )
    rows = []
    for child in children:
        sitting = await service.teacher_view_sitting(session, child.id)
        view = _view(sitting) if sitting is not None else None
        lesson = (
            await session.get(Lesson, sitting.lesson_id)
            if sitting is not None and sitting.lesson_id
            else None
        )
        segment = await _segment(session, view.segment_id if view else None)
        rows.append(
            ClassAttentionRow(
                student_id=child.id,
                first_name=child.first_name,
                last_name=child.last_name,
                attention=view,
                lesson_id=lesson.id if lesson else None,
                lesson_title=lesson.title if lesson else None,
                segment_title=segment.title
                if segment is not None and lesson is not None and segment.lesson_id == lesson.id
                else None,
            )
        )
    return rows


async def _segment(session: AsyncSession, segment_id: UUID | str | None) -> LessonSegment | None:
    """The part a child stepped away from; its id is stored as text."""

    try:
        return await session.get(LessonSegment, UUID(str(segment_id))) if segment_id else None
    except ValueError:
        return None
