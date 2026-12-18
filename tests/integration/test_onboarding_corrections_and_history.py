"""S98: fix a staged row, take back a merge, and read a teacher's history."""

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

FILE = (
    b"first_name,last_name,class,date_of_birth,admission_number,guardian_email\n"
    b"Amara,Okafor,JSS 2A,2015-04-23,ADM001,ngozi@example.com\n"
    b"Tunde,Bello,JSS2A,2015-06-02,ADM001,bisi@example.com\n"
    b"Chidi,,JSS 3B,2014-11-30,ADM003,uche@example.com\n"
)


def _school(sessions):
    from nevo.db.models.account import School, User

    async def run():
        async with sessions.begin() as session:
            school = School(
                name="Corrections",
                school_code=uuid.uuid4().hex[:10].upper(),
                school_url_slug=f"cor-{uuid.uuid4().hex[:8]}",
            )
            session.add(school)
            await session.flush()
            admin = User(
                school_id=school.id,
                role="senco_admin",
                status="active",
                auth_method="email_password",
                first_name="Ada",
                email=f"a-{uuid.uuid4().hex[:6]}@nevolearning-tests.com",
            )
            session.add(admin)
            await session.flush()
            return admin.id

    return asyncio.run(run())


def _app(sessions, user_id, role="senco_admin"):
    from nevo.api.auth import authenticated_principal
    from nevo.api.dependencies import database_session
    from nevo.api.onboarding import router as onboarding
    from nevo.api.product_admin import router as admin
    from nevo.domain.auth.entities import AuthPrincipal

    app = FastAPI()
    app.include_router(onboarding)
    app.include_router(admin)

    async def db():
        async with sessions() as session:
            yield session

    app.dependency_overrides[database_session] = db
    app.dependency_overrides[authenticated_principal] = lambda: AuthPrincipal(
        user_id=user_id, role=role, session_id=uuid.uuid4()
    )
    return app


def _call(app, method, url, **kwargs):
    async def go():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://t"
        ) as client:
            return await client.request(method, url, **kwargs)

    return asyncio.run(go())


def test_a_fixed_row_stops_being_refused_and_a_merge_can_be_taken_back(me):
    _, _, sessions = me
    app = _app(sessions, _school(sessions))

    staged = _call(
        app,
        "POST",
        "/api/v1/onboarding/imports",
        data={"kind": "student"},
        files={"file": ("pupils.csv", FILE, "text/csv")},
    )
    assert staged.status_code == 200, staged.text
    refused = {row["rowNumber"] for row in staged.json()["rejected"]}
    assert refused == {3, 4}

    fixed = _call(
        app,
        "PATCH",
        "/api/v1/onboarding/rows/student/4",
        json={"values": {"last_name": "Eze"}},
    )
    assert fixed.status_code == 200, fixed.text
    fixed = _call(
        app,
        "PATCH",
        "/api/v1/onboarding/rows/student/3",
        json={"values": {"admission_number": "ADM002"}},
    )
    assert fixed.json()["rejected"] == []

    proposals = fixed.json()["classMerges"]
    assert [item["key"] for item in proposals] == ["jss2a"]
    merged = _call(
        app,
        "POST",
        "/api/v1/onboarding/classes/merges",
        json={"decisions": [{"key": "jss2a", "merge": True}]},
    )
    assert merged.status_code == 200, merged.text
    assert merged.json()["classMerges"] == []

    reopened = _call(app, "DELETE", "/api/v1/onboarding/classes/merges/jss2a")
    assert reopened.status_code == 200, reopened.text
    assert [item["key"] for item in reopened.json()["classMerges"]] == ["jss2a"]
    assert _call(app, "DELETE", "/api/v1/onboarding/classes/merges/jss2a").status_code == 404


def test_a_teachers_history_keeps_the_classes_they_left(me):
    from datetime import UTC, datetime

    from nevo.db.models.account import Class, User
    from nevo.db.models.teacher_assignment import TeacherClassAssignment

    _, _, sessions = me
    admin_id = _school(sessions)

    async def seed():
        async with sessions.begin() as session:
            admin = await session.get(User, admin_id)
            teacher = User(
                school_id=admin.school_id,
                role="teacher",
                status="active",
                auth_method="email_password",
                first_name="Tolu",
                email=f"t-{uuid.uuid4().hex[:6]}@nevolearning-tests.com",
            )
            session.add(teacher)
            classes = [
                Class(school_id=admin.school_id, name=name, academic_session="2026/2027")
                for name in ("JSS 1A", "JSS 2A")
            ]
            session.add_all(classes)
            await session.flush()
            session.add_all(
                [
                    TeacherClassAssignment(
                        school_id=admin.school_id,
                        teacher_id=teacher.id,
                        class_id=classes[0].id,
                        role="primary",
                        removed_at=datetime.now(UTC),
                    ),
                    TeacherClassAssignment(
                        school_id=admin.school_id,
                        teacher_id=teacher.id,
                        class_id=classes[1].id,
                        role="primary",
                    ),
                ]
            )
            return teacher.id

    teacher_id = asyncio.run(seed())
    history = _call(
        _app(sessions, admin_id), "GET", f"/api/v1/teachers/{teacher_id}/teaching-history"
    )
    assert history.status_code == 200, history.text
    assert {(item["className"], item["current"]) for item in history.json()} == {
        ("JSS 1A", False),
        ("JSS 2A", True),
    }
    other = _call(
        _app(sessions, uuid.uuid4(), role="teacher"),
        "GET",
        f"/api/v1/teachers/{teacher_id}/teaching-history",
    )
    assert other.status_code in {401, 403, 404}
