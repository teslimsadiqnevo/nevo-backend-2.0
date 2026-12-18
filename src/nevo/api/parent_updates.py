"""S101: a school's updates to its parents (parent-73), by email and in-app.

A teacher of the class, or an administrator, writes an update to the parents
of a class or of one child. Each parent with an account gets it in their
Nevo inbox, and by email unless they turned off "Email updates" (the
school_updates switch on their settings screen, parent-70). The email goes
through the same sender every notification uses, which reads that switch.
"""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.api.auth import PrincipalDependency
from nevo.api.dependencies import DatabaseSession
from nevo.api.product_common import (
    require_class_access,
    require_school_actor,
    require_teaching_access,
)
from nevo.api.response_models import CamelResponse
from nevo.db.models.account import StudentClassEnrollment, User
from nevo.db.models.consent import ParentLink
from nevo.db.models.frontend_support import Notification
from nevo.domain.accounts.vocabulary import (
    NotificationCategory,
    NotificationType,
    UserRole,
    UserStatus,
)

router = APIRouter(prefix="/api/v1", tags=["parents"])

STAFF = {"teacher", "senco_admin", "other_admin"}


class ParentUpdateWrite(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    title: str = Field(min_length=1, max_length=120)
    message: str = Field(min_length=1, max_length=2000)


class ParentUpdateSent(CamelResponse):
    #: Parents with an account who were sent it.
    sent_count: int
    #: Linked parents with no account yet, who could not be.
    without_account_count: int


async def _send(
    session: AsyncSession, student_ids: list[UUID], payload: ParentUpdateWrite
) -> ParentUpdateSent:
    links = list(
        await session.execute(
            select(ParentLink.parent_id, User)
            .outerjoin(User, User.id == ParentLink.parent_id)
            .where(ParentLink.student_id.in_(student_ids))
        )
    )
    parents = {
        user.id: user
        for _, user in links
        if user is not None
        and user.role is UserRole.PARENT_GUARDIAN
        and user.status is UserStatus.ACTIVE
    }
    without = len({parent_id for parent_id, user in links if user is None or parent_id is None})
    for parent in parents.values():
        session.add(
            Notification(
                recipient_id=parent.id,
                recipient_role=parent.role.value,
                type=NotificationType.SCHOOL_UPDATE.value,
                title=payload.title.strip(),
                description=payload.message.strip(),
                navigates_to="/parent/notifications",
                category=NotificationCategory.SCHOOL_UPDATES.value,
            )
        )
    await session.commit()
    return ParentUpdateSent(sent_count=len(parents), without_account_count=without)


@router.post("/classes/{class_id}/parent-updates", response_model=ParentUpdateSent, status_code=201)
async def send_class_parent_update(
    class_id: UUID,
    payload: ParentUpdateWrite,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> ParentUpdateSent:
    """Every parent of every active child in the class, once each."""

    actor = await require_school_actor(session, principal, roles=STAFF)
    await require_class_access(session, actor, class_id)
    students = list(
        await session.scalars(
            select(StudentClassEnrollment.student_id)
            .join(User, User.id == StudentClassEnrollment.student_id)
            .where(StudentClassEnrollment.class_id == class_id, User.status == UserStatus.ACTIVE)
        )
    )
    if not students:
        raise HTTPException(
            status_code=409,
            detail={"code": "class_has_no_pupils", "message": "This class has no pupils yet."},
        )
    return await _send(session, students, payload)


@router.post(
    "/students/{student_id}/parent-updates", response_model=ParentUpdateSent, status_code=201
)
async def send_student_parent_update(
    student_id: UUID,
    payload: ParentUpdateWrite,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> ParentUpdateSent:
    """The parents of one child, from someone who teaches them or an admin."""

    await require_school_actor(session, principal, roles=STAFF)
    await require_teaching_access(session, principal, student_id)
    return await _send(session, [student_id], payload)
