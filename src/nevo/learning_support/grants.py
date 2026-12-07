"""Learning Support access, provenance, and the one-holder invariant (L86).

Moved out of `nevo.api.learning_support` verbatim (logic unchanged). The two
gate functions (`require_learning_support`, `require_learning_support_if_admin`)
stay in the router module: several tests pin their exact source text as the
guarantee that the gate is enforced, so they are not moved.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.db.models.account import School, User
from nevo.db.models.auth import AuthAuditEvent
from nevo.db.models.permission import Admin, AdminScopeAssignment, LearningSupportGrant
from nevo.domain.accounts.vocabulary import UserRole, UserStatus
from nevo.domain.permissions.vocabulary import AdminAccessLevel, PermissionScope

ADMIN_ROLES = {"senco_admin", "other_admin"}

LAST_ADMIN_HOLDER = {
    "code": "last_admin_learning_support_holder",
    "message": (
        "At least one administrator must hold Learning Support. Grant it to "
        "another administrator first."
    ),
}


class LearningSupportError(Exception):
    pass


class SelfGrantForbidden(LearningSupportError):
    pass


class HolderNotInSchool(LearningSupportError):
    pass


class InvalidHandover(LearningSupportError):
    pass


class NotAHolder(LearningSupportError):
    pass


async def holders(session: AsyncSession, school_id: UUID | None) -> list[LearningSupportGrant]:
    rows = await session.scalars(
        select(LearningSupportGrant)
        .join(User, User.id == LearningSupportGrant.holder_user_id)
        .where(
            LearningSupportGrant.school_id == school_id,
            LearningSupportGrant.revoked_at.is_(None),
            User.school_id == school_id,
            User.status == UserStatus.ACTIVE,
            User.role.in_([UserRole.TEACHER, UserRole.OTHER_ADMIN, UserRole.SENCO_ADMIN]),
        )
        .order_by(LearningSupportGrant.granted_at)
    )
    return list(rows)


async def fallback_school_admin(session: AsyncSession, school_id: UUID) -> User | None:
    return await session.scalar(
        select(User)
        .join(Admin, Admin.user_id == User.id)
        .where(
            Admin.school_id == school_id,
            User.school_id == school_id,
            User.status == UserStatus.ACTIVE,
        )
        .order_by((Admin.access_level == AdminAccessLevel.SENIOR).desc(), Admin.created_at, User.id)
        .limit(1)
    )


async def holds_learning_support(session: AsyncSession, user: User) -> bool:
    """Whether this person may open the learning support surface.

    Asked by the endpoints that serve it, so the gate is the API's. Hiding the
    navigation is not a gate: the data is one request away from anyone who
    knows the path.
    """

    grant = await session.scalar(
        select(LearningSupportGrant.id)
        .join(User, User.id == LearningSupportGrant.holder_user_id)
        .where(
            LearningSupportGrant.school_id == user.school_id,
            LearningSupportGrant.holder_user_id == user.id,
            LearningSupportGrant.revoked_at.is_(None),
            User.school_id == user.school_id,
            User.status == UserStatus.ACTIVE,
            User.role.in_([UserRole.TEACHER, UserRole.OTHER_ADMIN, UserRole.SENCO_ADMIN]),
        )
    )
    return grant is not None


def name(user: User) -> str:
    return " ".join(part for part in (user.first_name, user.last_name) if part) or (
        user.email or "School team member"
    )


async def view(session: AsyncSession, grants: list[LearningSupportGrant]) -> list[dict[str, Any]]:
    rows = []
    for grant in grants:
        person = await session.get(User, grant.holder_user_id)
        granter = await session.get(User, grant.granted_by_user_id)
        if person is None or granter is None:
            continue
        rows.append(
            {
                "user_id": grant.holder_user_id,
                "name": " ".join(part for part in (person.first_name, person.last_name) if part),
                "role": person.role.value,
                "granted_at": grant.granted_at,
                "granted_by": grant.granted_by_user_id,
                "granted_by_name": name(granter),
            }
        )
    return rows


async def history(session: AsyncSession, school_id: UUID | None) -> list[LearningSupportGrant]:
    return list(
        await session.scalars(
            select(LearningSupportGrant)
            .where(LearningSupportGrant.school_id == school_id)
            .order_by(LearningSupportGrant.granted_at.desc())
        )
    )


async def _admin_holder_ids(session: AsyncSession, grants: list[LearningSupportGrant]) -> set[UUID]:
    if not grants:
        return set()
    rows = await session.scalars(
        select(User.id).where(
            User.id.in_([grant.holder_user_id for grant in grants]),
            User.role.in_([UserRole.OTHER_ADMIN, UserRole.SENCO_ADMIN]),
        )
    )
    return set(rows)


async def refuse_losing_the_last_admin_holder(
    session: AsyncSession,
    grants: list[LearningSupportGrant],
    *,
    removing: set[UUID],
    adding: User | None = None,
    operation: str,
) -> None:
    """L86: once an administrator holds the role, one always does.

    Enforced here rather than only in the app. A change that would take the
    school from one or more administrator holders to none is refused.
    """

    before = await _admin_holder_ids(session, grants)
    if not before:
        return
    after = before - removing
    if adding is not None and adding.role.value in ADMIN_ROLES:
        after.add(adding.id)
    if not after:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={**LAST_ADMIN_HOLDER, "operation": operation},
        )


async def _admin(session: AsyncSession, user_id: UUID) -> Admin | None:
    return await session.scalar(select(Admin).where(Admin.user_id == user_id))


async def _add_scope(session: AsyncSession, user_id: UUID, *, granted_by: UUID) -> None:
    """Keep the permission snapshot in step with the grant.

    The surface's own endpoints ask the grant directly, but everything that
    reads scopes - navigation, the permissions snapshot - should agree with
    it rather than tell a holder they have no such role.
    """

    admin = await _admin(session, user_id)
    if admin is None:
        return
    held = await session.scalar(
        select(AdminScopeAssignment.id).where(
            AdminScopeAssignment.admin_id == admin.id,
            AdminScopeAssignment.scope == PermissionScope.SENCO,
        )
    )
    if held is None:
        session.add(
            AdminScopeAssignment(
                admin_id=admin.id,
                scope=PermissionScope.SENCO,
                granted_by_user_id=granted_by,
            )
        )


async def _drop_scope(session: AsyncSession, user_id: UUID) -> None:
    admin = await _admin(session, user_id)
    if admin is None:
        return
    assignment = await session.scalar(
        select(AdminScopeAssignment).where(
            AdminScopeAssignment.admin_id == admin.id,
            AdminScopeAssignment.scope == PermissionScope.SENCO,
        )
    )
    if assignment is not None:
        await session.delete(assignment)


async def grant_learning_support(
    session: AsyncSession,
    actor: User,
    *,
    user_id: UUID,
    replace_existing: bool,
    replace_user_id: UUID | None,
) -> tuple[list[LearningSupportGrant], bool]:
    """Give another staff member the role, deliberately and on the record."""

    await session.scalar(select(School.id).where(School.id == actor.school_id).with_for_update())
    if user_id == actor.id:
        raise SelfGrantForbidden()
    holder = await session.get(User, user_id)
    if (
        holder is None
        or holder.school_id != actor.school_id
        or holder.role.value not in {"teacher", *ADMIN_ROLES}
        or holder.status.value != "active"
    ):
        raise HolderNotInSchool()
    now = datetime.now(UTC)
    existing = await holders(session, actor.school_id)
    if replace_user_id is not None:
        if replace_existing or replace_user_id == user_id:
            raise InvalidHandover()
        outgoing = next(
            (grant for grant in existing if grant.holder_user_id == replace_user_id),
            None,
        )
        if outgoing is None:
            raise NotAHolder()
        await refuse_losing_the_last_admin_holder(
            session,
            existing,
            removing={replace_user_id},
            adding=holder,
            operation="hand_over",
        )
        # One named holder out, the new one in, in this one transaction. A
        # teacher who also holds it is untouched. S41.
        outgoing.revoked_at = now
        outgoing.revoked_by_user_id = actor.id
        outgoing.handed_over = True
        outgoing.handed_over_to_user_id = user_id
        session.add(
            AuthAuditEvent(
                event_type="learning_support_handed_over",
                user_id=outgoing.holder_user_id,
                details={
                    "actorId": str(actor.id),
                    "schoolId": str(actor.school_id),
                    "toUserId": str(user_id),
                },
            )
        )
        await _drop_scope(session, outgoing.holder_user_id)
    if replace_existing:
        await refuse_losing_the_last_admin_holder(
            session,
            existing,
            removing={grant.holder_user_id for grant in existing},
            adding=holder,
            operation="replace_all",
        )
        for grant in existing:
            if grant.holder_user_id == user_id:
                continue
            grant.revoked_at = now
            grant.revoked_by_user_id = actor.id
            # Handed over, not taken away. Different facts, and a school
            # reading its own history should be able to tell them apart.
            grant.handed_over = True
            grant.handed_over_to_user_id = user_id
            session.add(
                AuthAuditEvent(
                    event_type="learning_support_handed_over",
                    user_id=grant.holder_user_id,
                    details={
                        "actorId": str(actor.id),
                        "schoolId": str(actor.school_id),
                        "toUserId": str(user_id),
                    },
                )
            )
            await _drop_scope(session, grant.holder_user_id)
    if not any(grant.holder_user_id == user_id for grant in existing):
        session.add(
            LearningSupportGrant(
                school_id=actor.school_id,
                holder_user_id=user_id,
                granted_by_user_id=actor.id,
                granted_at=now,
            )
        )
        await _add_scope(session, user_id, granted_by=actor.id)
        session.add(
            AuthAuditEvent(
                event_type="learning_support_granted",
                user_id=user_id,
                details={"actorId": str(actor.id), "schoolId": str(actor.school_id)},
            )
        )
    await session.flush()
    grants = await holders(session, actor.school_id)
    viewer_holds_it = any(grant.holder_user_id == actor.id for grant in grants)
    await session.commit()
    return grants, viewer_holds_it


async def revoke_learning_support(
    session: AsyncSession, actor: User, user_id: UUID
) -> tuple[list[LearningSupportGrant], bool]:
    """Take the role away, recorded the same way it was given."""

    await session.scalar(select(School.id).where(School.id == actor.school_id).with_for_update())
    now = datetime.now(UTC)
    existing = await holders(session, actor.school_id)
    target = next((grant for grant in existing if grant.holder_user_id == user_id), None)
    if target is not None and len(existing) == 1:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "last_learning_support_holder",
                "message": (
                    "Grant Learning Support to another person before removing the final holder."
                ),
                "operation": "remove_role",
            },
        )
    if target is not None:
        await refuse_losing_the_last_admin_holder(
            session, existing, removing={user_id}, operation="remove_role"
        )
    for grant in existing:
        if grant.holder_user_id != user_id:
            continue
        grant.revoked_at = now
        grant.revoked_by_user_id = actor.id
        session.add(
            AuthAuditEvent(
                event_type="learning_support_revoked",
                user_id=user_id,
                details={"actorId": str(actor.id), "schoolId": str(actor.school_id)},
            )
        )
        await _drop_scope(session, user_id)
    await session.flush()
    grants = await holders(session, actor.school_id)
    viewer_holds_it = any(grant.holder_user_id == actor.id for grant in grants)
    await session.commit()
    return grants, viewer_holds_it


async def refuse_last_holder_change(
    session: AsyncSession,
    *,
    school_id: UUID | None,
    user_id: UUID,
    operation: str,
) -> None:
    """Refuse an operation that would leave an active school with no holder."""
    await session.scalar(select(School.id).where(School.id == school_id).with_for_update())
    grants = await holders(session, school_id)
    await refuse_losing_the_last_admin_holder(
        session, grants, removing={user_id}, operation=operation
    )
    if len(grants) == 1 and grants[0].holder_user_id == user_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "last_learning_support_holder",
                "message": (
                    "Grant Learning Support to another person before changing the final holder."
                ),
                "operation": operation,
            },
        )
