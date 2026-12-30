"""GET /me/usage: lessons used this month, the allowance, and when it resets.

A first-class answer, not something the app derives (/me Phase 3).
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, HTTPException, status

from nevo.api import me_responses
from nevo.api.auth import PrincipalDependency
from nevo.api.dependencies import DatabaseSession
from nevo.api.response_models import CamelResponse
from nevo.me.learners import load_learner
from nevo.me.usage import usage_for

router = APIRouter(prefix="/api/v1", tags=["me"])


class UsageResponse(CamelResponse):
    tier: str
    used: int
    allowance: int
    remaining: int
    #: When the paid month ends, or the first moment of next month on the free
    #: plan. Nothing rolls over. Null while a refused renewal is being tried.
    resets_at: datetime | None


@router.get("/me/usage", response_model=UsageResponse, responses=me_responses.NOT_FOUND)
async def my_usage(principal: PrincipalDependency, session: DatabaseSession) -> UsageResponse:
    user = await load_learner(session, principal.user_id)
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Not Found")
    usage = await usage_for(session, user)
    return UsageResponse(
        tier=usage.tier.key,
        used=usage.used,
        allowance=usage.allowance,
        remaining=usage.remaining,
        resets_at=usage.resets_at,
    )
