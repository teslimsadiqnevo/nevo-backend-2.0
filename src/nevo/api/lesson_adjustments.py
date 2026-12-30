"""The switch that stops Nevo adjusting one learner's lessons (S196)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from nevo.api.auth import PrincipalDependency
from nevo.api.dependencies import DatabaseSession
from nevo.api.product_common import require_school_actor
from nevo.api.response_models import CamelResponse
from nevo.db.models.account import User
from nevo.domain.accounts.vocabulary import UserRole
from nevo.intelligence.adjustments import set_stopped, stopped

router = APIRouter(prefix="/api/v1", tags=["students"])

#: PROPOSED: the school, because an objection is sent to it to answer. Lydia is
#: to say who sets this (L233, part 3).
MAY_SET = {UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN}

_NOT_FOUND: dict[int | str, dict[str, Any]] = {404: {"description": "student_not_found"}}


class LessonAdjustments(CamelResponse):
    student_id: UUID
    #: True while Nevo does not adjust this learner's lessons.
    stopped: bool
    stopped_at: datetime | None = None
    stopped_by_name: str | None = None


class LessonAdjustmentsWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stopped: Annotated[bool, Field(strict=True)]


async def _held(
    session: DatabaseSession, principal: PrincipalDependency, student_id: UUID, *, lock: bool
) -> tuple[User, User]:
    actor = await require_school_actor(session, principal, roles=MAY_SET)
    student = await session.get(User, student_id, with_for_update=lock or None)
    if (
        student is None
        or student.school_id != actor.school_id
        or student.role is not UserRole.STUDENT
    ):
        raise HTTPException(404, detail={"code": "student_not_found"})
    return actor, student


def _view(student: User) -> LessonAdjustments:
    return LessonAdjustments(
        student_id=student.id,
        stopped=stopped(student),
        stopped_at=student.adjustments_stopped_at,
        stopped_by_name=student.adjustments_stopped_by_name,
    )


@router.get(
    "/students/{student_id}/lesson-adjustments",
    response_model=LessonAdjustments,
    responses=_NOT_FOUND,
)
async def lesson_adjustments(
    student_id: UUID, principal: PrincipalDependency, session: DatabaseSession
) -> LessonAdjustments:
    _, student = await _held(session, principal, student_id, lock=False)
    return _view(student)


@router.put(
    "/students/{student_id}/lesson-adjustments",
    response_model=LessonAdjustments,
    responses=_NOT_FOUND,
)
async def set_lesson_adjustments(
    student_id: UUID,
    payload: LessonAdjustmentsWrite,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> LessonAdjustments:
    """Stop adjusting this learner's lessons, or start again.

    Stopping reaches a lesson already open. Starting again takes effect from
    the next lesson they open.
    """

    actor, student = await _held(session, principal, student_id, lock=True)
    name = " ".join(part for part in (actor.first_name, actor.last_name) if part) or None
    await set_stopped(session, student, stop=payload.stopped, by_name=name)
    await session.commit()
    return _view(student)
