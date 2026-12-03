"""S55: the profile read says whether the viewer teaches the child, and names the classes."""

import asyncio
import uuid
from datetime import UTC, datetime

import httpx
import pytest
from fastapi import FastAPI

from tests.integration.test_me_identity import URL

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]


def _school(sessions):
    from nevo.db.models.account import Class, School, StudentClassEnrollment, User
    from nevo.db.models.permission import LearningSupportGrant
    from nevo.db.models.teacher_assignment import TeacherClassAssignment
    from nevo.domain.teacher_assignments.vocabulary import (
        TeacherAssignmentRole,
        TeacherAssignmentSource,
    )

    async def run():
        async with sessions.begin() as session:
            school = School(
                name="S55",
                school_code=uuid.uuid4().hex[:10].upper(),
                school_url_slug=f"s55-{uuid.uuid4().hex[:8]}",
            )
            session.add(school)
            await session.flush()

            def staff(key, role="teacher"):
                return User(
                    school_id=school.id,
                    role=role,
                    status="active",
                    auth_method="email_password",
                    first_name=key,
                    email=f"{key}-{uuid.uuid4().hex[:6]}@nevolearning-tests.com",
                )

            teaches, holder, boss = staff("teaches"), staff("holder"), staff("boss", "other_admin")
            child = User(
                school_id=school.id,
                role="student",
                status="active",
                auth_method="pin",
                first_name="Kid",
                login_identifier=f"NV-{uuid.uuid4().hex[:6]}",
            )
            jss, extra = (
                Class(school_id=school.id, name="JSS 1A"),
                Class(school_id=school.id, name="Chess Club"),
            )
            session.add_all([teaches, holder, boss, child, jss, extra])
            await session.flush()
            session.add_all(
                [
                    StudentClassEnrollment(student_id=child.id, class_id=jss.id),
                    StudentClassEnrollment(student_id=child.id, class_id=extra.id),
                    TeacherClassAssignment(
                        school_id=school.id,
                        teacher_id=teaches.id,
                        class_id=jss.id,
                        role=TeacherAssignmentRole.PRIMARY,
                        source=TeacherAssignmentSource.MANUAL,
                        assigned_at=datetime.now(UTC),
                    ),
                    LearningSupportGrant(
                        school_id=school.id, holder_user_id=holder.id, granted_by_user_id=boss.id
                    ),
                ]
            )
            return teaches.id, holder.id, child.id

    return asyncio.run(run())


def _profile(sessions, user_id, child_id):
    from nevo.api.auth import authenticated_principal
    from nevo.api.dependencies import database_session
    from nevo.api.product_learning import router
    from nevo.domain.auth.entities import AuthPrincipal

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
            return await client.get(f"/api/v1/students/{child_id}/profile")

    return asyncio.run(run())


def test_the_profile_says_who_teaches_the_child_and_names_the_classes(me):
    _, _, sessions = me
    teaches, holder, child = _school(sessions)

    mine = _profile(sessions, teaches, child)
    assert mine.status_code == 200, mine.text
    assert mine.json()["viewerTeaches"] is True
    assert mine.json()["classNames"] == ["Chess Club", "JSS 1A"]
    assert {item["name"] for item in mine.json()["classes"]} == {"Chess Club", "JSS 1A"}

    theirs = _profile(sessions, holder, child)
    assert theirs.status_code == 200, theirs.text
    assert theirs.json()["viewerTeaches"] is False
    assert theirs.json()["classNames"] == ["Chess Club", "JSS 1A"]
