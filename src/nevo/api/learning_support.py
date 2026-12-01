"""Learning Support access, provenance, and the one-holder invariant."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.api.auth import PrincipalDependency
from nevo.api.casing import CAMEL_CONFIG
from nevo.api.dependencies import DatabaseSession
from nevo.api.product_common import require_school_actor
from nevo.api.response_models import CamelResponse
from nevo.db.models.account import School, User
from nevo.db.models.auth import AuthAuditEvent
from nevo.db.models.permission import Admin, AdminScopeAssignment, LearningSupportGrant
from nevo.domain.accounts.vocabulary import UserRole, UserStatus
from nevo.domain.permissions.vocabulary import AdminAccessLevel, PermissionScope

router = APIRouter(prefix="/api/v1/learning-support", tags=["permissions"])

ADMIN_ROLES = {"senco_admin", "other_admin"}


class LearningSupportHolder(CamelResponse):
    """One person who can open the learning support surface."""

    user_id: UUID
    name: str
    role: str
    granted_at: datetime
    granted_by: UUID
    granted_by_name: str


class FallbackRecipient(CamelResponse):
    user_id: UUID
    name: str


class LearningSupportHolders(CamelResponse):
    """What the compliance screen shows, and what a grant screen asks about.

    Empty is a real answer and the surface says so plainly: at setup nobody
    holds this, and a school has to choose somebody.
    """

    holders: list[LearningSupportHolder]
    #: True when the person asking holds it themselves.
    viewer_holds_it: bool
    fallback_recipient: FallbackRecipient | None = None


class LearningSupportHistoryItem(CamelResponse):
    holder_user_id: UUID
    holder_name: str
    granted_at: datetime
    granted_by_user_id: UUID
    granted_by_name: str
    revoked_at: datetime | None
    revoked_by_user_id: UUID | None
    revoked_by_name: str | None
    handed_over: bool
    #: Set when this holder handed the role to one named person (S41).
    handed_over_to_user_id: UUID | None = None
    handed_over_to_name: str | None = None


class GrantRequest(BaseModel):
    model_config = CAMEL_CONFIG

    user_id: UUID
    #: True when the school is handing the role over rather than adding a
    #: second holder. Nevo does not decide this silently in either direction,
    #: so the console asks and sends the answer.
    replace_existing: bool = False
    #: Hand the role over from this one holder to user_id, in one step: their
    #: grant ends as a hand-over and nobody else's changes. S41. Not with
    #: replaceExisting.
    replace_user_id: UUID | None = None


async def _holders(session: AsyncSession, school_id: UUID | None) -> list[LearningSupportGrant]:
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


async def require_learning_support(session: AsyncSession, user: User) -> None:
    if await holds_learning_support(session, user):
        return
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail={
            "code": "learning_support_role_required",
            "message": (
                "This is the learning support view of a named child. An "
                "administrator can grant that role from the person's record "
                "in Admin Team, "
                "and the grant is recorded."
            ),
        },
    )


async def require_learning_support_if_admin(session: AsyncSession, user: User) -> None:
    """Class access is checked separately; administrators still need the grant."""
    if user.role.value in ADMIN_ROLES:
        await require_learning_support(session, user)


async def _view(
    session: AsyncSession, grants: list[LearningSupportGrant]
) -> list[LearningSupportHolder]:
    holders = []
    for grant in grants:
        person = await session.get(User, grant.holder_user_id)
        granter = await session.get(User, grant.granted_by_user_id)
        if person is None or granter is None:
            continue
        holders.append(
            LearningSupportHolder(
                user_id=grant.holder_user_id,
                name=" ".join(part for part in (person.first_name, person.last_name) if part),
                role=person.role.value,
                granted_at=grant.granted_at,
                granted_by=grant.granted_by_user_id,
                granted_by_name=_name(granter),
            )
        )
    return holders


@router.get("/holders", response_model=LearningSupportHolders)
async def list_holders(
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> LearningSupportHolders:
    """Who holds the role, for the compliance screen and for the grant screen."""

    actor = await require_school_actor(session, principal)
    grants = await _holders(session, actor.school_id)
    return LearningSupportHolders(
        holders=await _view(session, grants),
        viewer_holds_it=any(grant.holder_user_id == actor.id for grant in grants),
        fallback_recipient=(
            FallbackRecipient(user_id=admin.id, name=_name(admin))
            if not grants and (admin := await fallback_school_admin(session, actor.school_id))
            else None
        ),
    )


@router.get("/history", response_model=list[LearningSupportHistoryItem])
async def learning_support_history(
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> list[LearningSupportHistoryItem]:
    actor = await require_school_actor(session, principal, roles=ADMIN_ROLES)
    grants = list(
        await session.scalars(
            select(LearningSupportGrant)
            .where(LearningSupportGrant.school_id == actor.school_id)
            .order_by(LearningSupportGrant.granted_at.desc())
        )
    )
    user_ids = {
        user_id
        for grant in grants
        for user_id in (
            grant.holder_user_id,
            grant.granted_by_user_id,
            grant.revoked_by_user_id,
            grant.handed_over_to_user_id,
        )
        if user_id is not None
    }
    users = {
        user.id: user for user in await session.scalars(select(User).where(User.id.in_(user_ids)))
    }

    def name(user_id: UUID | None) -> str:
        user = users.get(user_id)
        return (
            " ".join(filter(None, (user.first_name, user.last_name)))
            if user
            else "Account unavailable"
        )

    return [
        LearningSupportHistoryItem(
            holder_user_id=grant.holder_user_id,
            holder_name=name(grant.holder_user_id),
            granted_at=grant.granted_at,
            granted_by_user_id=grant.granted_by_user_id,
            granted_by_name=name(grant.granted_by_user_id),
            revoked_at=grant.revoked_at,
            revoked_by_user_id=grant.revoked_by_user_id,
            revoked_by_name=name(grant.revoked_by_user_id) if grant.revoked_by_user_id else None,
            handed_over=grant.handed_over,
            handed_over_to_user_id=grant.handed_over_to_user_id,
            handed_over_to_name=(
                name(grant.handed_over_to_user_id) if grant.handed_over_to_user_id else None
            ),
        )
        for grant in grants
    ]


@router.post(
    "/holders",
    response_model=LearningSupportHolders,
    status_code=status.HTTP_201_CREATED,
    responses={
        403: {"description": "A person cannot grant the role to themselves"},
        404: {"description": "not_a_holder: replaceUserId does not hold the role"},
        409: {
            "description": (
                "last_admin_learning_support_holder: the change would leave no "
                "administrator holding the role (L86)"
            )
        },
        422: {"description": "replaceUserId with replaceExisting, or naming user_id itself"},
    },
)
async def grant_learning_support(
    payload: GrantRequest,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> LearningSupportHolders:
    """Give another staff member the role, deliberately and on the record."""

    actor = await require_school_actor(session, principal, roles=ADMIN_ROLES)
    await session.scalar(select(School.id).where(School.id == actor.school_id).with_for_update())
    if payload.user_id == actor.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "learning_support_self_grant_forbidden",
                "message": "Learning Support must be granted by another administrator.",
            },
        )
    holder = await session.get(User, payload.user_id)
    if (
        holder is None
        or holder.school_id != actor.school_id
        or holder.role.value not in {"teacher", *ADMIN_ROLES}
        or holder.status.value != "active"
    ):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="That person is not in this school",
        )
    now = datetime.now(UTC)
    existing = await _holders(session, actor.school_id)
    if payload.replace_user_id is not None:
        if payload.replace_existing or payload.replace_user_id == payload.user_id:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={
                    "code": "invalid_handover",
                    "message": (
                        "Name one other holder to hand over from, without replaceExisting."
                    ),
                },
            )
        outgoing = next(
            (grant for grant in existing if grant.holder_user_id == payload.replace_user_id),
            None,
        )
        if outgoing is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={
                    "code": "not_a_holder",
                    "message": "That person does not hold Learning Support.",
                },
            )
        await refuse_losing_the_last_admin_holder(
            session,
            existing,
            removing={payload.replace_user_id},
            adding=holder,
            operation="hand_over",
        )
        # One named holder out, the new one in, in this one transaction. A
        # teacher who also holds it is untouched. S41.
        outgoing.revoked_at = now
        outgoing.revoked_by_user_id = actor.id
        outgoing.handed_over = True
        outgoing.handed_over_to_user_id = payload.user_id
        session.add(
            AuthAuditEvent(
                event_type="learning_support_handed_over",
                user_id=outgoing.holder_user_id,
                details={
                    "actorId": str(actor.id),
                    "schoolId": str(actor.school_id),
                    "toUserId": str(payload.user_id),
                },
            )
        )
        await _drop_scope(session, outgoing.holder_user_id)
    if payload.replace_existing:
        await refuse_losing_the_last_admin_holder(
            session,
            existing,
            removing={grant.holder_user_id for grant in existing},
            adding=holder,
            operation="replace_all",
        )
        for grant in existing:
            if grant.holder_user_id == payload.user_id:
                continue
            grant.revoked_at = now
            grant.revoked_by_user_id = actor.id
            # Handed over, not taken away. Different facts, and a school
            # reading its own history should be able to tell them apart.
            grant.handed_over = True
            grant.handed_over_to_user_id = payload.user_id
            session.add(
                AuthAuditEvent(
                    event_type="learning_support_handed_over",
                    user_id=grant.holder_user_id,
                    details={
                        "actorId": str(actor.id),
                        "schoolId": str(actor.school_id),
                        "toUserId": str(payload.user_id),
                    },
                )
            )
            await _drop_scope(session, grant.holder_user_id)
    if not any(grant.holder_user_id == payload.user_id for grant in existing):
        session.add(
            LearningSupportGrant(
                school_id=actor.school_id,
                holder_user_id=payload.user_id,
                granted_by_user_id=actor.id,
                granted_at=now,
            )
        )
        await _add_scope(session, payload.user_id, granted_by=actor.id)
        session.add(
            AuthAuditEvent(
                event_type="learning_support_granted",
                user_id=payload.user_id,
                details={"actorId": str(actor.id), "schoolId": str(actor.school_id)},
            )
        )
    await session.flush()
    grants = await _holders(session, actor.school_id)
    holders = LearningSupportHolders(
        holders=await _view(session, grants),
        viewer_holds_it=any(grant.holder_user_id == actor.id for grant in grants),
    )
    await session.commit()
    return holders


@router.delete(
    "/holders/{user_id}",
    response_model=LearningSupportHolders,
    responses={
        409: {
            "description": (
                "last_learning_support_holder: the final holder cannot be removed. "
                "last_admin_learning_support_holder: nor the final administrator "
                "holder (L86)"
            )
        }
    },
)
async def revoke_learning_support(
    user_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> LearningSupportHolders:
    """Take the role away, recorded the same way it was given."""

    actor = await require_school_actor(session, principal, roles=ADMIN_ROLES)
    await session.scalar(select(School.id).where(School.id == actor.school_id).with_for_update())
    now = datetime.now(UTC)
    existing = await _holders(session, actor.school_id)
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
    grants = await _holders(session, actor.school_id)
    holders = LearningSupportHolders(
        holders=await _view(session, grants),
        viewer_holds_it=any(grant.holder_user_id == actor.id for grant in grants),
    )
    await session.commit()
    return holders


async def refuse_last_holder_change(
    session: AsyncSession,
    *,
    school_id: UUID | None,
    user_id: UUID,
    operation: str,
) -> None:
    """Refuse an operation that would leave an active school with no holder."""
    await session.scalar(select(School.id).where(School.id == school_id).with_for_update())
    grants = await _holders(session, school_id)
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


LAST_ADMIN_HOLDER = {
    "code": "last_admin_learning_support_holder",
    "message": (
        "At least one administrator must hold Learning Support. Grant it to "
        "another administrator first."
    ),
}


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


def _name(user: User) -> str:
    return " ".join(part for part in (user.first_name, user.last_name) if part) or (
        user.email or "School team member"
    )


async def _admin(session: AsyncSession, user_id: UUID) -> Admin | None:
    admin: Admin | None = await session.scalar(select(Admin).where(Admin.user_id == user_id))
    return admin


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
