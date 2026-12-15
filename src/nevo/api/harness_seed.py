"""Re-seed a named /me scenario from CI (ME-K14).

The only way to re-seed was scripts/seed_me_scenario.py, run by hand
through heroku run. CI can now ask for one scenario at a time:

    POST /api/v1/harness/scenarios/{name}/seed
    X-Harness-Token: <HARNESS_SEED_TOKEN>

It is off, and answers 404 like any unknown path, unless HARNESS_SEED_TOKEN
is set on the server. It writes only what the script writes: synthetic
accounts on @seed.nevo.example addresses, which cannot receive mail, are
kept out of reporting, and are refused live payments and real guardians.
The seeder refuses any account that is not synthetic. Re-seeding a name
replaces what it seeded before, with a fresh password, which is returned
so CI can sign in.
"""

from __future__ import annotations

import hmac
import os
import secrets
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.api.dependencies import get_session_factory
from nevo.api.response_models import CamelResponse

router = APIRouter(prefix="/api/v1/harness", tags=["harness"], include_in_schema=False)

TOKEN_ENV = "HARNESS_SEED_TOKEN"


class SeededScenarioResponse(CamelResponse):
    name: str
    claim: str
    email: str
    password: str
    #: For a scenario with a guardian: open <frontend>/guardian/<token>.
    guardian_token: str | None = None


def _allowed(token: str | None) -> bool:
    expected = os.environ.get(TOKEN_ENV, "")
    # A short secret is no secret: under 32 characters the route stays off.
    return len(expected) >= 32 and token is not None and hmac.compare_digest(token, expected)


@router.post("/scenarios/{name}/seed", response_model=SeededScenarioResponse)
async def seed_scenario(
    name: str,
    sessions: Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)],
    token: Annotated[str | None, Header(alias="X-Harness-Token")] = None,
) -> SeededScenarioResponse:
    from nevo.auth.config import AuthSettings
    from nevo.auth.security import HmacTokenService
    from nevo.harness.seed import seed
    from nevo.harness.states import SCENARIOS

    if not _allowed(token):
        raise HTTPException(status_code=404, detail="Not Found")
    scenario = SCENARIOS.get(name)
    if scenario is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "unknown_scenario", "scenarios": sorted(SCENARIOS)},
        )
    settings = AuthSettings()  # type: ignore[call-arg]
    from nevo.api.product_auth import credential_hasher

    hasher = credential_hasher()
    password = secrets.token_urlsafe(12)
    seeded = await seed(
        sessions,
        scenario.state,
        hash_password=hasher.hash_password,
        protect_identifier=HmacTokenService(
            settings.auth_session_pepper.get_secret_value()
        ).protect_identifier,
        now=scenario.clock(datetime.now(UTC)),
        password=password,
    )
    return SeededScenarioResponse(
        name=name,
        claim=scenario.claim,
        email=seeded.email,
        password=password,
        guardian_token=seeded.guardian_token,
    )
