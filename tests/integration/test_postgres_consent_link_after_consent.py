"""S36: a consented link stays open 30 days from the day the parent consents."""

import uuid
from datetime import UTC, datetime, timedelta

import asyncpg

from nevo.consent.repositories import SqlAlchemyConsentRepository
from nevo.consent.service import ConsentService
from nevo.db.session import create_engine, create_session_factory
from nevo.domain.accounts.vocabulary import ConsentType
from nevo.domain.consent.entities import ConsentActor
from nevo.domain.consent.vocabulary import ParentContactMethod
from tests.consent.fakes import FixedConsentTokenService
from tests.integration.test_postgres_parent_consent import (
    TEST_DATABASE_URL,
    asyncpg_url,
    create_school,
    create_user,
    pytestmark,  # noqa: F401 - the same integration marks and skip
)

SENT = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


async def test_consenting_on_day_29_leaves_thirty_days_to_set_up() -> None:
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
    finally:
        await connection.close()

    clock = [SENT]
    tokens = FixedConsentTokenService()
    tokens.digest_value = f"digest-{uuid.uuid4().hex}"
    engine = create_engine(TEST_DATABASE_URL)
    service = ConsentService(
        repository=SqlAlchemyConsentRepository(create_session_factory(engine)),
        token_service=tokens,
        public_base_url="https://app.nevo.test",
        now=lambda: clock[0],
    )
    try:
        queued = await service.request_parent_consent(
            ConsentActor(user_id=admin_id, school_id=school_id),
            student_id=student_id,
            parent_name="Ngozi Okafor",
            parent_contact=f"ngozi-{uuid.uuid4().hex[:8]}@example.com",
            contact_method=ParentContactMethod.EMAIL,
            consent_types=frozenset({ConsentType.DATA_PROCESSING}),
        )
        assert queued.expires_at == SENT + timedelta(days=30)

        clock[0] = SENT + timedelta(days=29)
        completion = await service.complete_parent_consent(
            token=tokens.token,
            granted_types=frozenset({ConsentType.DATA_PROCESSING}),
        )
        assert completion is not None
    finally:
        await engine.dispose()

    connection = await asyncpg.connect(asyncpg_url())
    try:
        expires_at = await connection.fetchval(
            "SELECT expires_at FROM consent_invitations WHERE id = $1", queued.invitation_id
        )
    finally:
        await connection.close()
    assert expires_at == SENT + timedelta(days=29) + timedelta(days=30)
