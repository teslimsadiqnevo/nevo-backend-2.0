"""Learning Support access, provenance, and the one-holder invariant."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.api.auth import PrincipalDependency
from nevo.api.casing import CAMEL_CONFIG
from nevo.api.dependencies import DatabaseSession
from nevo.api.product_common import require_school_actor
from nevo.api.response_models import CamelResponse
from nevo.db.models.account import User
from nevo.db.models.permission import LearningSupportGrant
from nevo.learning_support import grants as grants_service
from nevo.learning_support.grants import (
    ADMIN_ROLES,
    fallback_school_admin,  # noqa: F401 - re-exported for callers
    holders as _holders,  # noqa: F401 - re-exported for callers (frontend_unblockers)
    holds_learning_support,  # noqa: F401 - re-exported for callers
    refuse_last_holder_change,  # noqa: F401 - re-exported for callers
    refuse_losing_the_last_admin_holder,  # noqa: F401 - re-exported for callers
)

router = APIRouter(prefix="/api/v1/learning-support", tags=["permissions"])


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


def _holder_view(rows: list[dict]) -> list[LearningSupportHolder]:
    return [LearningSupportHolder(**row) for row in rows]


@router.get("/holders", response_model=LearningSupportHolders)
async def list_holders(
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> LearningSupportHolders:
    """Who holds the role, for the compliance screen and for the grant screen."""

    actor = await require_school_actor(session, principal)
    grants = await grants_service.holders(session, actor.school_id)
    return LearningSupportHolders(
        holders=_holder_view(await grants_service.view(session, grants)),
        viewer_holds_it=any(grant.holder_user_id == actor.id for grant in grants),
        fallback_recipient=(
            FallbackRecipient(user_id=admin.id, name=grants_service.name(admin))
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
    grants = await grants_service.history(session, actor.school_id)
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
    from sqlalchemy import select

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
    try:
        grants, viewer_holds_it = await grants_service.grant_learning_support(
            session,
            actor,
            user_id=payload.user_id,
            replace_existing=payload.replace_existing,
            replace_user_id=payload.replace_user_id,
        )
    except grants_service.SelfGrantForbidden as error:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "learning_support_self_grant_forbidden",
                "message": "Learning Support must be granted by another administrator.",
            },
        ) from error
    except grants_service.HolderNotInSchool as error:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="That person is not in this school",
        ) from error
    except grants_service.InvalidHandover as error:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "code": "invalid_handover",
                "message": "Name one other holder to hand over from, without replaceExisting.",
            },
        ) from error
    except grants_service.NotAHolder as error:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "not_a_holder",
                "message": "That person does not hold Learning Support.",
            },
        ) from error
    return LearningSupportHolders(
        holders=_holder_view(await grants_service.view(session, grants)),
        viewer_holds_it=viewer_holds_it,
    )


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
    grants, viewer_holds_it = await grants_service.revoke_learning_support(
        session, actor, user_id
    )
    return LearningSupportHolders(
        holders=_holder_view(await grants_service.view(session, grants)),
        viewer_holds_it=viewer_holds_it,
    )
