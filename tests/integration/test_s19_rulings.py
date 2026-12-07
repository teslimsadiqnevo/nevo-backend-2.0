"""S19: the server parts of Lydia's 25 November rulings that were not yet built."""

import asyncio
import uuid
from datetime import date

import httpx
import pytest
from pydantic import ValidationError

from tests.integration.admin_services import wire_admin_services
from tests.integration.test_me_identity import URL
from tests.integration.test_onboarding_activation_s53 import _client

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]


def _school_admin(sessions, *, academic_config=None):
    from nevo.db.models.account import School, User

    tag = uuid.uuid4().hex[:6]

    async def run():
        async with sessions.begin() as session:
            school = School(
                name="S19",
                school_code=uuid.uuid4().hex[:10].upper(),
                school_url_slug=f"s19-{tag}",
                academic_config=academic_config or {},
            )
            session.add(school)
            await session.flush()
            admin = User(
                school_id=school.id,
                role="other_admin",
                status="active",
                auth_method="email_password",
                email=f"admin-{tag}@nevolearning-tests.com",
            )
            session.add(admin)
            await session.flush()
            return admin.id

    return asyncio.run(run())


# -- (4) L23 -----------------------------------------------------------------


def test_the_staff_import_keeps_its_file_name_and_row_count(me):
    _, _, sessions = me
    app = _client(sessions, _school_admin(sessions))
    csv = (
        "first_name,last_name,email,subject,class\n"
        "Ada,Obi,ada@nevolearning-tests.com,Maths,JSS 1A\n"
        "Ada,Obi,ada@nevolearning-tests.com,Maths,JSS 1B\n"
        "Bola,,bola@nevolearning-tests.com,English,\n"
    )

    async def upload():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://t"
        ) as client:
            return await client.post(
                "/api/v1/onboarding/imports",
                data={"kind": "teacher"},
                files={"file": ("Staff list Nov.csv", csv.encode(), "text/csv")},
            )

    response = asyncio.run(upload())
    assert response.status_code == 200, response.text
    (record,) = response.json()["imports"]
    assert record["kind"] == "teacher"
    assert record["fileName"] == "Staff list Nov.csv"
    # Every data row, the rejected one included.
    assert record["rowCount"] == 3
    assert record["uploadedAt"]


# -- (5) L75 -----------------------------------------------------------------


def test_a_school_sets_its_academic_year_default():
    from nevo.api.response_models import AcademicConfig
    from nevo.domain.accounts.classes import school_academic_session

    config = AcademicConfig.model_validate({"currentAcademicSession": "2027/2028"})
    stored = config.model_dump(mode="json", by_alias=False)
    assert school_academic_session(stored, date(2026, 12, 1)) == "2027/2028"
    assert school_academic_session({}, date(2026, 12, 1)) == "2026/2027"
    for wrong in ("2027/2029", "2027-2028", "27/28"):
        with pytest.raises(ValidationError):
            AcademicConfig.model_validate({"currentAcademicSession": wrong})


def test_a_new_class_defaults_to_the_school_year_it_set(me):
    _, _, sessions = me
    from nevo.api.auth import authenticated_principal
    from nevo.api.dependencies import database_session
    from nevo.api.product_admin import router
    from nevo.db.models.account import Class
    from nevo.domain.auth.entities import AuthPrincipal

    admin_id = _school_admin(sessions, academic_config={"current_academic_session": "2030/2031"})
    app = __import__("fastapi").FastAPI()
    app.include_router(router)
    wire_admin_services(app, sessions)

    async def db():
        async with sessions() as session:
            yield session

    app.dependency_overrides[database_session] = db
    app.dependency_overrides[authenticated_principal] = lambda: AuthPrincipal(
        user_id=admin_id, role="other_admin", session_id=uuid.uuid4()
    )

    async def create():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://t"
        ) as client:
            response = await client.post("/api/v1/classes", json={"name": "JSS 1A"})
            assert response.status_code == 201, response.text
            async with sessions() as session:
                row = await session.get(Class, uuid.UUID(response.json()["id"]))
                return row.academic_session

    assert asyncio.run(create()) == "2030/2031"


# -- (7) L48 -----------------------------------------------------------------


def test_the_students_list_names_each_guardian(me):
    _, _, sessions = me
    from nevo.api.auth import authenticated_principal
    from nevo.api.dependencies import database_session
    from nevo.api.product_admin import router
    from nevo.db.models.account import User
    from nevo.db.models.consent import ParentLink
    from nevo.domain.auth.entities import AuthPrincipal

    admin_id = _school_admin(sessions)

    async def seed():
        async with sessions.begin() as session:
            admin = await session.get(User, admin_id)
            child = User(
                school_id=admin.school_id,
                role="student",
                status="active",
                auth_method="pin",
                first_name="Kemi",
                login_identifier=f"NV-{uuid.uuid4().hex[:6]}",
            )
            parent = User(
                school_id=admin.school_id,
                role="parent_guardian",
                status="active",
                auth_method="email_password",
                first_name="Tunde",
                last_name="Ade",
                email=f"p-{uuid.uuid4().hex[:6]}@nevolearning-tests.com",
            )
            session.add_all([child, parent])
            await session.flush()
            session.add_all(
                [
                    ParentLink(
                        school_id=admin.school_id,
                        student_id=child.id,
                        parent_id=parent.id,
                        account_created=True,
                        parent_name="Mr Ade",
                        parent_contact=parent.email,
                        contact_method="email",
                    ),
                    ParentLink(
                        school_id=admin.school_id,
                        student_id=child.id,
                        parent_name="Funmi Ade",
                        parent_contact="funmi@nevolearning-tests.com",
                        contact_method="email",
                    ),
                ]
            )
            return child.id

    child_id = asyncio.run(seed())
    app = __import__("fastapi").FastAPI()
    app.include_router(router)
    wire_admin_services(app, sessions)

    async def db():
        async with sessions() as session:
            yield session

    app.dependency_overrides[database_session] = db
    app.dependency_overrides[authenticated_principal] = lambda: AuthPrincipal(
        user_id=admin_id, role="other_admin", session_id=uuid.uuid4()
    )

    async def read():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://t"
        ) as client:
            return await client.get("/api/v1/students")

    response = asyncio.run(read())
    assert response.status_code == 200, response.text
    (row,) = [item for item in response.json() if item["id"] == str(child_id)]
    # The parent's own name once they have an account, the school's otherwise.
    assert sorted(row["guardianNames"]) == ["Funmi Ade", "Tunde Ade"]


# -- S5 R10 -------------------------------------------------------------------


def test_the_class_form_has_option_lists(me):
    _, _, sessions = me
    from nevo.api.auth import authenticated_principal
    from nevo.api.dependencies import database_session
    from nevo.api.product_admin import router
    from nevo.db.models.account import Class, User
    from nevo.domain.auth.entities import AuthPrincipal

    admin_id = _school_admin(sessions, academic_config={"current_academic_session": "2026/2027"})

    async def seed():
        async with sessions.begin() as session:
            admin = await session.get(User, admin_id)
            session.add(
                Class(
                    school_id=admin.school_id,
                    name="JSS 1G",
                    section="G",
                    academic_session="2020/2021",
                )
            )

    asyncio.run(seed())
    app = __import__("fastapi").FastAPI()
    app.include_router(router)
    wire_admin_services(app, sessions)

    async def db():
        async with sessions() as session:
            yield session

    app.dependency_overrides[database_session] = db
    app.dependency_overrides[authenticated_principal] = lambda: AuthPrincipal(
        user_id=admin_id, role="other_admin", session_id=uuid.uuid4()
    )

    async def read():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://t"
        ) as client:
            return await client.get("/api/v1/classes/options")

    body = asyncio.run(read()).json()
    assert body["sections"] == ["A", "B", "C", "D", "E", "F", "G"]
    assert body["academicSessions"] == ["2027/2028", "2026/2027", "2025/2026", "2020/2021"]
    assert body["defaultAcademicSession"] == "2026/2027"
