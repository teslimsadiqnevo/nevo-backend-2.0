"""S31: each parent link carries relationship, primaryContact and lastActiveAt."""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI

from tests.integration.test_me_identity import URL

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]

SEEN = datetime(2026, 12, 14, 9, 30, tzinfo=UTC)


def _seed(sessions):
    from nevo.db.models.account import ConsentRecord, School, User
    from nevo.db.models.auth import AuthSession
    from nevo.db.models.consent import ParentLink

    async def run():
        async with sessions.begin() as session:
            school = School(
                name="S31 Academy",
                school_code=uuid.uuid4().hex[:10].upper(),
                school_url_slug=f"s31-{uuid.uuid4().hex[:8]}",
            )
            session.add(school)
            await session.flush()
            admin = User(
                school_id=school.id,
                role="other_admin",
                status="active",
                auth_method="email_password",
                first_name="Ada",
                email=f"a-{uuid.uuid4().hex[:6]}@nevolearning-tests.com",
            )
            child = User(
                school_id=school.id,
                role="student",
                status="active",
                auth_method="pin",
                first_name="Tobi",
                login_identifier=f"NV-{uuid.uuid4().hex[:6]}",
            )
            mother = User(
                school_id=school.id,
                role="parent_guardian",
                status="active",
                auth_method="email_password",
                first_name="Funmi",
                email=f"m-{uuid.uuid4().hex[:6]}@nevolearning-tests.com",
            )
            session.add_all([admin, child, mother])
            await session.flush()
            first = ParentLink(
                school_id=school.id,
                student_id=child.id,
                parent_id=mother.id,
                parent_name="Funmi",
                parent_contact=mother.email,
                contact_method="email",
                account_created=True,
                created_at=datetime(2026, 12, 1, tzinfo=UTC),
            )
            second = ParentLink(
                school_id=school.id,
                student_id=child.id,
                parent_name="Kunle",
                parent_contact=f"k-{uuid.uuid4().hex[:6]}@nevolearning-tests.com",
                contact_method="email",
                account_created=False,
                created_at=datetime(2026, 12, 2, tzinfo=UTC),
            )
            session.add_all([first, second])
            await session.flush()
            session.add(
                ConsentRecord(
                    subject_user_id=child.id,
                    consent_type="data_processing",
                    status="pending",
                    consent_holder_parent_link_id=first.id,
                    parent_relationship="mother",
                )
            )
            session.add(
                AuthSession(
                    user_id=mother.id,
                    role="parent_guardian",
                    token_digest=uuid.uuid4().hex + uuid.uuid4().hex[:32],
                    last_seen_at=SEEN,
                    expires_at=datetime.now(UTC) + timedelta(days=1),
                )
            )
            return school.id, admin.id, child.id, first.id, second.id

    return asyncio.run(run())


def test_parent_links_say_relationship_primary_contact_and_last_active(me):
    from nevo.api.consent import ConsentRequesterDependency, router
    from nevo.api.dependencies import database_session
    from nevo.consent.wiring import build_consent_service
    from nevo.domain.permissions.entities import PermissionSnapshot
    from nevo.domain.permissions.vocabulary import PermissionScope

    _, _, sessions = me
    school_id, admin_id, child_id, first_id, second_id = _seed(sessions)
    app = FastAPI()
    app.include_router(router)
    app.state.consent_service = build_consent_service(
        sessions, token_pepper="t" * 40, public_base_url="https://app.nevolearning-tests.com"
    )

    async def db():
        async with sessions() as session:
            yield session

    requester = ConsentRequesterDependency.__metadata__[0].dependency
    app.dependency_overrides[database_session] = db
    app.dependency_overrides[requester] = lambda: PermissionSnapshot(
        user_id=admin_id,
        school_id=school_id,
        role="other_admin",
        status="active",
        school_auth_method="email_password",
        assigned_scopes=frozenset({PermissionScope.ROSTER}),
    )

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://t"
        ) as client:
            return await client.get(f"/api/v1/students/{child_id}/parent-links")

    response = asyncio.run(run())
    assert response.status_code == 200, response.text
    links = {item["id"]: item for item in response.json()}
    mother, other = links[str(first_id)], links[str(second_id)]
    assert mother["relationship"] == "mother"
    assert mother["primaryContact"] is True
    assert mother["lastActiveAt"].startswith("2026-12-14T09:30")
    assert other["relationship"] is None
    assert other["primaryContact"] is False
    assert other["lastActiveAt"] is None
