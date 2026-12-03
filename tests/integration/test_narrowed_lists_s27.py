"""S27: the flags and concerns lists say when they were narrowed for the viewer."""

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


def _people(sessions):
    from nevo.db.models.account import School, User
    from nevo.db.models.permission import LearningSupportGrant

    async def run():
        async with sessions.begin() as session:
            school = School(
                name="S27 Academy",
                school_code=uuid.uuid4().hex[:10].upper(),
                school_url_slug=f"s27-{uuid.uuid4().hex[:8]}",
            )
            session.add(school)
            await session.flush()

            def staff(role, first):
                return User(
                    school_id=school.id,
                    role=role,
                    status="active",
                    auth_method="email_password",
                    first_name=first,
                    last_name="Staff",
                    email=f"{first}-{uuid.uuid4().hex[:6]}@nevolearning-tests.com",
                )

            teacher, holder = staff("teacher", "tolu"), staff("senco_admin", "sena")
            session.add_all([teacher, holder])
            await session.flush()
            session.add(
                LearningSupportGrant(
                    school_id=school.id, holder_user_id=holder.id, granted_by_user_id=holder.id
                )
            )
            return teacher, holder

    return asyncio.run(run())


def _headers(sessions, user, path):
    from nevo.api.auth import authenticated_principal
    from nevo.api.dependencies import database_session
    from nevo.api.frontend_unblockers import router
    from nevo.domain.auth.entities import AuthPrincipal

    app = FastAPI()
    app.include_router(router)

    async def db():
        async with sessions() as session:
            yield session

    app.dependency_overrides[database_session] = db
    app.dependency_overrides[authenticated_principal] = lambda: AuthPrincipal(
        user_id=user.id, role=str(getattr(user.role, "value", user.role)), session_id=uuid.uuid4()
    )

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://t"
        ) as client:
            return await client.get(path)

    response = asyncio.run(run())
    assert response.status_code == 200, response.text
    return response.headers


@pytest.mark.parametrize("path", ["/api/intelligence/flags", "/api/v1/escalations"])
def test_a_teacher_is_told_the_list_is_their_classes_only(me, path):
    _, _, sessions = me
    teacher, holder = _people(sessions)
    assert _headers(sessions, teacher, path)["X-Narrowed"] == "true"
    assert _headers(sessions, holder, path)["X-Narrowed"] == "false"


def test_a_browser_on_another_origin_may_read_the_list_headers():
    from nevo.main import app

    cors = next(m for m in app.user_middleware if m.cls.__name__ == "CORSMiddleware")
    assert {"X-Total-Count", "X-Has-More", "X-Narrowed"} <= set(cors.kwargs["expose_headers"])
