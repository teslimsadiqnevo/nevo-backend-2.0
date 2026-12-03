"""T18 / D07d: an admin adds another guardian, with their own parent account."""

import uuid
from datetime import UTC, datetime

import asyncpg
import pytest

from nevo.domain.consent.entities import ConsentActor
from nevo.consent.errors import GuardianAlreadyLinkedError, ParentAccountConflictError
from nevo.consent.repositories import SqlAlchemyConsentRepository
from nevo.consent.service import ConsentService
from nevo.db.session import create_engine, create_session_factory
from tests.consent.fakes import FixedConsentTokenService
from tests.integration.test_postgres_parent_consent import (
    TEST_DATABASE_URL,
    asyncpg_url,
    create_school,
    create_user,
    pytestmark,  # noqa: F401 - the same integration marks and skip
)


async def test_a_guardian_is_linked_with_an_active_account_and_no_consent() -> None:
    assert TEST_DATABASE_URL is not None
    connection = await asyncpg.connect(asyncpg_url())
    try:
        school_id = await create_school(connection)
        admin_id = await create_user(
            connection, school_id=school_id, role="senco_admin", auth_method="email_password"
        )
        student_id = await create_user(
            connection, school_id=school_id, role="student", auth_method="pin"
        )
        teacher_email = f"teacher-{uuid.uuid4().hex[:10]}@example.com"
        await connection.execute(
            "INSERT INTO users (school_id, role, auth_method, status, email)"
            " VALUES ($1, 'teacher', 'email_password', 'active', $2)",
            school_id,
            teacher_email,
        )
    finally:
        await connection.close()

    engine = create_engine(TEST_DATABASE_URL)
    service = ConsentService(
        repository=SqlAlchemyConsentRepository(create_session_factory(engine)),
        token_service=FixedConsentTokenService(),
        public_base_url="https://app.nevo.test",
        now=lambda: datetime(2026, 12, 1, 12, 0, tzinfo=UTC),
    )
    actor = ConsentActor(user_id=admin_id, school_id=school_id)
    email = f"Ada.Okoro-{uuid.uuid4().hex[:8]}@Example.com"
    try:
        link = await service.add_guardian(
            actor, student_id=student_id, first_name=" Ada ", last_name="Okoro", email=email
        )
        assert link.parent_name == "Ada Okoro"
        assert link.parent_contact == email.casefold()
        assert link.account_created and link.parent_id is not None

        with pytest.raises(GuardianAlreadyLinkedError):
            await service.add_guardian(
                actor, student_id=student_id, first_name="Ada", last_name="Okoro", email=email
            )
        with pytest.raises(ParentAccountConflictError):
            await service.add_guardian(
                actor,
                student_id=student_id,
                first_name="Not",
                last_name="Parent",
                email=teacher_email,
            )
    finally:
        await engine.dispose()

    connection = await asyncpg.connect(asyncpg_url())
    try:
        parent = await connection.fetchrow(
            "SELECT role, status FROM users WHERE id = $1", link.parent_id
        )
        assert (parent["role"], parent["status"]) == ("parent_guardian", "active")
        # Nobody was asked to consent, and nothing was recorded as consent.
        assert (
            await connection.fetchval(
                "SELECT count(*) FROM consent_invitations WHERE student_id = $1", student_id
            )
            == 0
        )
        assert (
            await connection.fetchval(
                "SELECT count(*) FROM consent_records WHERE subject_user_id = $1"
                " AND status = 'confirmed'",
                student_id,
            )
            == 0
        )
    finally:
        await connection.close()
