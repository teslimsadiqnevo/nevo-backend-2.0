"""S41: hand Learning Support to one named holder; L86 enforced on the server."""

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


def _school(sessions, holders):
    """People by name; those in `holders` hold the role."""
    from nevo.db.models.account import School, User
    from nevo.db.models.permission import LearningSupportGrant

    async def run():
        async with sessions.begin() as session:
            school = School(
                name="S41",
                school_code=uuid.uuid4().hex[:10].upper(),
                school_url_slug=f"s41-{uuid.uuid4().hex[:8]}",
            )
            session.add(school)
            await session.flush()
            roles = {
                "boss": "other_admin",
                "admin_a": "other_admin",
                "admin_b": "senco_admin",
                "teacher": "teacher",
            }
            people = {
                key: User(
                    school_id=school.id,
                    role=role,
                    status="active",
                    auth_method="email_password",
                    first_name=key,
                    email=f"{key}-{uuid.uuid4().hex[:6]}@nevolearning-tests.com",
                )
                for key, role in roles.items()
            }
            session.add_all(people.values())
            await session.flush()
            for key in holders:
                session.add(
                    LearningSupportGrant(
                        school_id=school.id,
                        holder_user_id=people[key].id,
                        granted_by_user_id=people["boss"].id,
                    )
                )
            return {key: person.id for key, person in people.items()}

    return asyncio.run(run())


def _as(sessions, user_id, role="other_admin"):
    from nevo.api.auth import authenticated_principal
    from nevo.api.dependencies import database_session
    from nevo.api.learning_support import router
    from nevo.domain.auth.entities import AuthPrincipal

    app = FastAPI()
    app.include_router(router)

    async def db():
        async with sessions() as session:
            yield session

    app.dependency_overrides[database_session] = db
    app.dependency_overrides[authenticated_principal] = lambda: AuthPrincipal(
        user_id=user_id, role=role, session_id=uuid.uuid4()
    )
    return app


def _req(app, method, path, body=None):
    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://t"
        ) as client:
            return await client.request(method, path, json=body)

    return asyncio.run(run())


def _holder_ids(response):
    return {item["userId"] for item in response.json()["holders"]}


def test_a_handover_replaces_one_named_holder_and_leaves_teachers(me):
    _, _, sessions = me
    people = _school(sessions, ["admin_a", "teacher"])
    app = _as(sessions, people["boss"])

    handed = _req(
        app,
        "POST",
        "/api/v1/learning-support/holders",
        {"userId": str(people["admin_b"]), "replaceUserId": str(people["admin_a"])},
    )
    assert handed.status_code == 201, handed.text
    assert _holder_ids(handed) == {str(people["admin_b"]), str(people["teacher"])}

    history = _req(app, "GET", "/api/v1/learning-support/history").json()
    (ended,) = [item for item in history if item["revokedAt"]]
    assert ended["holderUserId"] == str(people["admin_a"])
    assert ended["handedOver"] is True
    assert ended["handedOverToUserId"] == str(people["admin_b"])
    assert ended["handedOverToName"] == "admin_b"


def test_handing_over_from_someone_who_does_not_hold_it_is_404(me):
    _, _, sessions = me
    people = _school(sessions, ["admin_a"])
    app = _as(sessions, people["boss"])
    response = _req(
        app,
        "POST",
        "/api/v1/learning-support/holders",
        {"userId": str(people["admin_b"]), "replaceUserId": str(people["teacher"])},
    )
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "not_a_holder"


def test_l86_handing_the_only_admin_holding_to_a_teacher_is_refused(me):
    _, _, sessions = me
    people = _school(sessions, ["admin_a", "teacher"])
    app = _as(sessions, people["boss"])
    response = _req(
        app,
        "POST",
        "/api/v1/learning-support/holders",
        {"userId": str(people["teacher"]), "replaceUserId": str(people["admin_a"])},
    )
    # The teacher already holds it, so the result would be teacher only.
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "last_admin_learning_support_holder"


def test_l86_removing_the_only_admin_holder_is_refused_even_with_teachers(me):
    _, _, sessions = me
    people = _school(sessions, ["admin_a", "teacher"])
    app = _as(sessions, people["boss"])
    response = _req(app, "DELETE", f"/api/v1/learning-support/holders/{people['admin_a']}")
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "last_admin_learning_support_holder"

    # With a second administrator holding it, the first can go.
    _req(app, "POST", "/api/v1/learning-support/holders", {"userId": str(people["admin_b"])})
    removed = _req(app, "DELETE", f"/api/v1/learning-support/holders/{people['admin_a']}")
    assert removed.status_code == 200, removed.text


def test_l86_replace_existing_to_a_teacher_is_refused(me):
    _, _, sessions = me
    people = _school(sessions, ["admin_a"])
    app = _as(sessions, people["boss"])
    response = _req(
        app,
        "POST",
        "/api/v1/learning-support/holders",
        {"userId": str(people["teacher"]), "replaceExisting": True},
    )
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "last_admin_learning_support_holder"


def test_l86_deactivating_the_only_admin_holder_is_refused(me):
    _, _, sessions = me
    from datetime import UTC, datetime

    from nevo.db.models.account import User
    from nevo.db.models.permission import Admin
    from nevo.permissions.errors import LastAdminLearningSupportHolderError
    from nevo.permissions.repositories import SqlAlchemyPermissionRepository

    people = _school(sessions, ["admin_a", "teacher"])

    async def run():
        async with sessions.begin() as session:
            user = await session.get(User, people["admin_a"])
            session.add(Admin(user_id=user.id, school_id=user.school_id))
        repository = SqlAlchemyPermissionRepository(sessions)
        with pytest.raises(LastAdminLearningSupportHolderError):
            await repository.set_team_member_active(
                school_id=user.school_id,
                target_user_id=user.id,
                active=False,
                changed_at=datetime.now(UTC),
            )

    asyncio.run(run())
