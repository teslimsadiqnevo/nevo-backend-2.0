"""S59: the teacher reads carry firstName and lastName as their own fields."""

import asyncio
import uuid

import httpx
import pytest
from fastapi import FastAPI

from tests.integration.admin_services import wire_admin_services
from tests.integration.test_me_identity import URL

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]


def _school(sessions):
    from nevo.db.models.account import School, User

    async def run():
        async with sessions.begin() as session:
            school = School(
                name="S59 Academy",
                school_code=uuid.uuid4().hex[:10].upper(),
                school_url_slug=f"s59-{uuid.uuid4().hex[:8]}",
            )
            session.add(school)
            await session.flush()
            people = [
                User(
                    school_id=school.id,
                    role=role,
                    status="active",
                    auth_method="email_password",
                    first_name=first,
                    last_name=last,
                    email=f"{uuid.uuid4().hex[:8]}@nevolearning-tests.com",
                )
                for role, first, last in (
                    ("other_admin", "Ada", "Admin"),
                    ("teacher", "Mary Ann", "Okafor"),
                )
            ]
            session.add_all(people)
            await session.flush()
            return people[0].id, people[1].id

    return asyncio.run(run())


def test_a_teacher_read_names_the_first_name(me):
    from nevo.api.auth import authenticated_principal
    from nevo.api.dependencies import database_session
    from nevo.api.product_admin import router
    from nevo.domain.auth.entities import AuthPrincipal

    _, _, sessions = me
    admin_id, teacher_id = _school(sessions)
    app = FastAPI()
    app.include_router(router)
    wire_admin_services(app, sessions)

    async def db():
        async with sessions() as session:
            yield session

    app.dependency_overrides[database_session] = db
    app.dependency_overrides[authenticated_principal] = lambda: AuthPrincipal(
        user_id=admin_id, role="other_admin", session_id=uuid.uuid4()
    )

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://t"
        ) as client:
            listed = await client.get("/api/v1/teachers")
            one = await client.get(f"/api/v1/teachers/{teacher_id}")
            return listed, one

    listed, one = asyncio.run(run())
    assert listed.status_code == 200, listed.text
    assert one.status_code == 200, one.text
    row = next(item for item in listed.json() if item["id"] == str(teacher_id))
    for body in (row, one.json()):
        assert body["firstName"] == "Mary Ann"
        assert body["lastName"] == "Okafor"
        assert body["name"] == "Mary Ann Okafor"
