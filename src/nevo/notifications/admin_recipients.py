"""Which of a school's administrators a notice goes to (S144).

Lydia, 19 Dec: scope them. Billing notices to admins holding Billing,
consent and roster notices to Roster, SSO to IT & SSO, because an admin who
gets everything stops reading any of it.

One rule on top: when no active admin at the school holds the scope a
notice belongs to, it goes to every admin rather than being dropped. A
notice that reaches nobody is worse than one that reaches too many, and it
fails quietly.

A notice with no scope here (children needing support, a welcome, a PIN
reset) still goes to whoever its producer chose.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.db.models.account import StudentClassEnrollment, User
from nevo.db.models.permission import Admin, AdminScopeAssignment
from nevo.db.models.teacher_assignment import TeacherClassAssignment
from nevo.domain.accounts.vocabulary import (
    NotificationCategory,
    NotificationType,
    UserRole,
    UserStatus,
)
from nevo.domain.permissions.vocabulary import IMPLICIT_SCOPES_BY_ROLE, PermissionScope

#: The scope each admin notice belongs to.
ADMIN_NOTICE_SCOPE: dict[NotificationType, PermissionScope] = {
    NotificationType.INVOICE_ISSUED: PermissionScope.BILLING,
    NotificationType.PAYMENT_CLEARED: PermissionScope.BILLING,
    NotificationType.PAYMENT_REVERSED: PermissionScope.BILLING,
    NotificationType.CONSENT_ACTION_REQUIRED: PermissionScope.ROSTER,
    NotificationType.ROSTER_SYNC_COMPLETED: PermissionScope.ROSTER,
    NotificationType.ROSTER_SYNC_NEEDS_ATTENTION: PermissionScope.ROSTER,
    NotificationType.SSO_NEEDS_ATTENTION: PermissionScope.IT_SSO,
}

#: The admin settings switches that only carry scoped notices, and the scope
#: that decides whether an admin receives them. Account stays for everyone:
#: SSO notices share it with notices every admin gets.
ADMIN_SWITCH_SCOPE: dict[NotificationCategory, PermissionScope] = {
    NotificationCategory.BILLING: PermissionScope.BILLING,
    NotificationCategory.CONSENT: PermissionScope.ROSTER,
    NotificationCategory.REPORTS: PermissionScope.ROSTER,
    #: A teacher asking for help with a learner's account
    #: (nevo.student_support_requests), the one message an admin is sent.
    NotificationCategory.MESSAGES: PermissionScope.ROSTER,
}

ADMIN_ROLES = (UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN)


async def _active_admins(
    session: AsyncSession, school_id: UUID
) -> list[tuple[UUID, UserRole | str]]:
    rows = await session.execute(
        select(User.id, User.role).where(
            User.school_id == school_id,
            User.role.in_(ADMIN_ROLES),
            User.status == UserStatus.ACTIVE,
        )
    )
    return [(user_id, role) for user_id, role in rows.all()]


async def holders_of(session: AsyncSession, school_id: UUID, scope: PermissionScope) -> set[UUID]:
    """The active admins at this school who hold ``scope``."""

    admins = await _active_admins(session, school_id)
    implicit = {
        user_id
        for user_id, role in admins
        if scope in IMPLICIT_SCOPES_BY_ROLE.get(UserRole(role).value, frozenset())
    }
    assigned = set(
        (
            await session.scalars(
                select(Admin.user_id)
                .join(AdminScopeAssignment, AdminScopeAssignment.admin_id == Admin.id)
                .where(
                    Admin.school_id == school_id,
                    AdminScopeAssignment.scope == scope,
                    AdminScopeAssignment.revoked_at.is_(None),
                )
            )
        ).all()
    )
    active = {user_id for user_id, _ in admins}
    return (implicit | assigned) & active


async def admin_recipients(
    session: AsyncSession, school_id: UUID, notification_type: NotificationType
) -> list[tuple[UUID, UserRole | str]]:
    """The admins a notice of this type goes to, falling back to every admin."""

    admins = await _active_admins(session, school_id)
    scope = ADMIN_NOTICE_SCOPE.get(notification_type)
    if scope is None:
        return admins
    holders = await holders_of(session, school_id, scope)
    scoped = [(user_id, role) for user_id, role in admins if user_id in holders]
    return scoped or admins


async def admin_receives(
    session: AsyncSession, *, school_id: UUID, user_id: UUID, category: NotificationCategory
) -> bool:
    """Whether this admin is sent anything under ``category``.

    True when they hold its scope, and also when nobody at the school does,
    since then the fallback sends it to every admin.
    """

    if category in {NotificationCategory.SAFEGUARDING, NotificationCategory.ATTENTION}:
        return await _receives_learning_support(session, school_id, user_id, category)
    scope = ADMIN_SWITCH_SCOPE.get(category)
    if scope is None:
        return True
    holders = await holders_of(session, school_id, scope)
    return not holders or user_id in holders


async def _receives_learning_support(
    session: AsyncSession, school_id: UUID, user_id: UUID, category: NotificationCategory
) -> bool:
    """S182: the two streams that follow Learning Support, as their senders do.

    Safeguarding goes to its holders and nobody else
    (nevo.notifications.safeguarding). A concern goes to its holders, or to one
    named administrator where there are none; and a learner whom no teacher
    teaches is every administrator's to hear about
    (nevo.intelligence.comprehension.notify_teacher).
    """

    from nevo.learning_support.grants import fallback_school_admin, holders

    held_by = {grant.holder_user_id for grant in await holders(session, school_id)}
    if user_id in held_by:
        return True
    if category is NotificationCategory.SAFEGUARDING:
        return False
    if not held_by:
        fallback = await fallback_school_admin(session, school_id)
        if fallback is not None and fallback.id == user_id:
            return True
    taught = (
        select(StudentClassEnrollment.id)
        .join(
            TeacherClassAssignment,
            TeacherClassAssignment.class_id == StudentClassEnrollment.class_id,
        )
        .where(
            StudentClassEnrollment.student_id == User.id,
            TeacherClassAssignment.removed_at.is_(None),
        )
    )
    untaught = await session.scalar(
        select(User.id)
        .where(
            User.school_id == school_id,
            User.role == UserRole.STUDENT,
            User.status == UserStatus.ACTIVE,
            ~taught.exists(),
        )
        .limit(1)
    )
    return untaught is not None
