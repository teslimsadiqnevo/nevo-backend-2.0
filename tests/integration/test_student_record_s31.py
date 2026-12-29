"""S31: the student record's enrolment, removal, who added them, and guardians."""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI

from tests.integration.admin_services import wire_admin_services
from tests.integration.test_me_identity import URL

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]


def test_the_student_record_carries_enrolment_removal_and_guardians(me):
    _, _, sessions = me
    from nevo.api.auth import authenticated_principal
    from nevo.api.dependencies import database_session
    from nevo.api.product_admin import router
    from nevo.db.models.account import ConsentRecord, School, User
    from nevo.db.models.auth import AuthSession
    from nevo.db.models.consent import ParentLink
    from nevo.domain.auth.entities import AuthPrincipal

    seen = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)
    ended = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)

    async def seed():
        async with sessions.begin() as session:
            school = School(
                name="S31",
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
                first_name="Grace",
                last_name="Admin",
                email=f"a-{uuid.uuid4().hex[:6]}@nevolearning-tests.com",
            )
            session.add(admin)
            await session.flush()
            child = User(
                school_id=school.id,
                role="student",
                status="deactivated",
                deactivated_at=ended,
                purpose_ended_at=ended,
                auth_method="pin",
                first_name="Kid",
                login_identifier=f"NV-{uuid.uuid4().hex[:6]}",
                added_by_user_id=admin.id,
            )
            parent = User(
                school_id=school.id,
                role="parent_guardian",
                status="active",
                auth_method="email_password",
                first_name="Ngozi",
                last_name="Eze",
                email=f"p-{uuid.uuid4().hex[:6]}@nevolearning-tests.com",
            )
            session.add_all([child, parent])
            await session.flush()
            first = ParentLink(
                school_id=school.id,
                student_id=child.id,
                parent_id=parent.id,
                account_created=True,
                parent_name="Mrs Eze",
                parent_contact=parent.email,
                contact_method="email",
                created_at=seen - timedelta(days=30),
            )
            second = ParentLink(
                school_id=school.id,
                student_id=child.id,
                parent_name="Obi Eze",
                parent_contact="obi@nevolearning-tests.com",
                contact_method="email",
                created_at=seen - timedelta(days=1),
            )
            session.add_all([first, second])
            await session.flush()
            session.add_all(
                [
                    ConsentRecord(
                        subject_user_id=child.id,
                        consent_holder_parent_link_id=first.id,
                        consent_type="data_processing",
                        parent_relationship="Mother",
                    ),
                    ConsentRecord(
                        subject_user_id=child.id,
                        consent_holder_parent_link_id=first.id,
                        consent_type="cross_border_transfer",
                    ),
                    AuthSession(
                        user_id=parent.id,
                        role="parent_guardian",
                        token_digest=uuid.uuid4().hex,
                        created_at=seen - timedelta(hours=1),
                        last_seen_at=seen,
                        expires_at=seen + timedelta(hours=1),
                    ),
                ]
            )
            return admin.id, child.id

    admin_id, child_id = asyncio.run(seed())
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

    async def read():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://t"
        ) as client:
            return await client.get(f"/api/v1/students/{child_id}")

    response = asyncio.run(read())
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["enrolledAt"] is not None
    assert body["addedByUserId"] == str(admin_id)
    assert body["addedByName"] == "Grace Admin"
    assert body["removedAt"].startswith("2026-11-29T12:00")
    first, second = body["guardians"]
    assert first["name"] == "Ngozi Eze"
    assert first["relationship"] == "Mother"
    assert first["primaryContact"] is True
    assert first["accountCreated"] is True
    assert first["lastActiveAt"].startswith("2026-11-30T09:00")
    assert second["name"] == "Obi Eze"
    assert second["relationship"] is None
    assert second["primaryContact"] is False
    assert second["lastActiveAt"] is None
    # S155: only a guardian sign-in would let in today reads as active.
    assert first["accountActive"] is True
    assert second["accountActive"] is False
    # S102: deactivatedAt is its own field; a removed child has no "if removed
    # today" date; the school's period is sent for every child.
    assert body["deactivatedAt"].startswith("2026-11-29T12:00")
    assert body["deletionDueIfRemovedToday"] is None
    assert body["retentionDays"] == 180
    assert body["classes"] == []
    # S154: a removed child's lessons are not open.
    assert body["lessonsOpen"] is False

    async def reopen():
        from sqlalchemy import update

        from nevo.db.models.account import ConsentRecord, User

        async with sessions.begin() as session:
            child = await session.get(User, child_id)
            child.status = "active"
            child.deactivated_at = child.purpose_ended_at = None
            await session.execute(
                update(ConsentRecord)
                .where(ConsentRecord.subject_user_id == child_id)
                .values(
                    status="confirmed",
                    confirmation_source="school",
                    confirmed_by_admin_id=admin_id,
                    confirmed_via="verbal",
                    confirmed_at=seen,
                )
            )

    asyncio.run(reopen())
    assert asyncio.run(read()).json()["lessonsOpen"] is True


def test_a_parent_reads_the_final_reports_shared_with_them(me):
    """S155: finalised and shared only; a draft or a revoked share never shows."""

    _, _, sessions = me
    from datetime import date

    from nevo.api.parents import parent_iep_reports
    from nevo.db.models.account import School, User
    from nevo.db.models.export import IepExport, IepExportShare

    async def run():
        async with sessions.begin() as session:
            school = School(
                name="S155",
                school_code=uuid.uuid4().hex[:10].upper(),
                school_url_slug=f"s155-{uuid.uuid4().hex[:8]}",
            )
            session.add(school)
            await session.flush()

            def person(role, first, **extra):
                return User(
                    school_id=school.id,
                    role=role,
                    status="active",
                    auth_method="email_password",
                    first_name=first,
                    email=f"{first.lower()}-{uuid.uuid4().hex[:6]}@nevolearning-tests.com",
                    **extra,
                )

            senco = person("senco_admin", "Ada", last_name="Obi")
            parent = person("parent_guardian", "Ngozi")
            child = User(
                school_id=school.id,
                role="student",
                status="active",
                auth_method="pin",
                first_name="Kid",
                login_identifier=f"NV-{uuid.uuid4().hex[:6]}",
            )
            session.add_all([senco, parent, child])
            await session.flush()
            exports = []
            for state, share in (("final", "shared"), ("draft", "shared"), ("final", "revoked")):
                export = IepExport(
                    student_id=child.id,
                    requested_by_user_id=senco.id,
                    period_start=date(2026, 9, 1),
                    period_end=date(2026, 12, 1),
                    status=state,
                    export_content=f"{state}-{share}",
                    source_summary={},
                    annotations=[],
                    reviewed_by_user_id=senco.id if state == "final" else None,
                    reviewed_at=datetime.now(UTC) if state == "final" else None,
                )
                session.add(export)
                await session.flush()
                session.add(
                    IepExportShare(
                        export_id=export.id,
                        student_id=child.id,
                        parent_id=parent.id,
                        shared_by_user_id=senco.id,
                        status=share,
                    )
                )
                exports.append(export.id)
            parent_id, child_id = parent.id, child.id

        class Linked:
            async def require_linked_child(self, **_):
                return None

        async with sessions() as session:
            return exports, await parent_iep_reports(child_id, parent_id, session, Linked())

    exports, reports = asyncio.run(run())
    assert [item.export_id for item in reports] == [exports[0]]
    assert reports[0].export_content == "final-shared"
    assert reports[0].reviewed_by_name == "Ada Obi"
