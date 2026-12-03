"""S32: the signed-in user has a role title and a last-saved time."""

import asyncio
import uuid

import httpx
import pytest
from fastapi import FastAPI

from tests.integration.test_me_identity import URL

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]


def test_role_title_and_profile_saved_at(me):
    _, _, sessions = me
    from nevo.api.auth import authenticated_principal
    from nevo.api.dependencies import database_session
    from nevo.api.frontend_unblockers import router
    from nevo.domain.auth.entities import AuthPrincipal
    from nevo.db.models.account import User

    async def seed():
        async with sessions.begin() as session:
            user = User(
                role="teacher",
                status="active",
                auth_method="email_password",
                first_name="Ada",
                email=f"t-{uuid.uuid4().hex[:8]}@nevolearning-tests.com",
            )
            session.add(user)
            await session.flush()
            return user.id

    user_id = asyncio.run(seed())
    app = FastAPI()
    app.include_router(router)

    async def db():
        async with sessions() as session:
            yield session

    app.dependency_overrides[database_session] = db
    app.dependency_overrides[authenticated_principal] = lambda: AuthPrincipal(
        user_id=user_id, role="teacher", session_id=uuid.uuid4()
    )

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://t"
        ) as client:
            before = (await client.get("/api/v1/users/me")).json()
            saved = await client.patch("/api/v1/users/me", json={"roleTitle": " Head  of Maths "})
            after = (await client.get("/api/v1/users/me")).json()
            cleared = (await client.patch("/api/v1/users/me", json={"roleTitle": ""})).json()
            return before, saved, after, cleared

    before, saved, after, cleared = asyncio.run(run())
    assert before["roleTitle"] is None
    assert before["profileSavedAt"] is None
    assert saved.status_code == 200, saved.text
    assert after["roleTitle"] == "Head of Maths"
    assert after["profileSavedAt"] is not None
    assert cleared["roleTitle"] is None
    assert cleared["profileSavedAt"] >= after["profileSavedAt"]
