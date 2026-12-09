"""S90: a dead link whose consent was withdrawn answers 410 consent_withdrawn, not a bare 404.

A parent who withdrew used to be told nothing a page could use, and the page
cut "they can send you a fresh one" because the resend refuses them.
"""

import os
import uuid

import asyncpg
import pytest
from sqlalchemy import update

from nevo.api.consent import consent_already_given_error
from nevo.consent.repositories import SqlAlchemyConsentRepository
from nevo.consent.service import ConsentService
from nevo.db.models.consent import ConsentInvitation
from nevo.db.session import create_engine, create_session_factory
from nevo.domain.accounts.vocabulary import ConsentType
from nevo.domain.consent.entities import ConsentActor
from nevo.domain.consent.vocabulary import ParentContactMethod, ParentRightType
from tests.consent.fakes import FixedConsentTokenService
from tests.integration.test_postgres_parent_consent import (
    asyncpg_url,
    create_school,
    create_user,
)

TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not TEST_DATABASE_URL,
        reason="TEST_DATABASE_URL is required for PostgreSQL integration tests",
    ),
]

TOKEN = FixedConsentTokenService.token


async def test_a_dead_link_whose_consent_was_withdrawn_says_so() -> None:
    assert TEST_DATABASE_URL is not None
    connection = await asyncpg.connect(asyncpg_url())
    try:
        school_id = await create_school(connection)
        admin_id = await create_user(
            connection, school_id=school_id, role="senco_admin", auth_method="email_password"
        )
        child = await create_user(
            connection, school_id=school_id, role="student", auth_method="pin"
        )
    finally:
        await connection.close()

    engine = create_engine(TEST_DATABASE_URL)
    sessions = create_session_factory(engine)
    tokens = FixedConsentTokenService()
    tokens.digest_value = f"withdrawn-{uuid.uuid4().hex}"
    service = ConsentService(
        repository=SqlAlchemyConsentRepository(sessions),
        token_service=tokens,
        public_base_url="https://app.nevo.test",
    )
    try:
        await service.request_parent_consent(
            ConsentActor(user_id=admin_id, school_id=school_id),
            student_id=child,
            parent_name="Ada Parent",
            parent_contact=f"{tokens.digest_value[:24]}@example.com",
            contact_method=ParentContactMethod.EMAIL,
            consent_types=frozenset({ConsentType.DATA_PROCESSING}),
        )
        assert await service.complete_parent_consent(
            token=TOKEN, granted_types=frozenset({ConsentType.DATA_PROCESSING})
        )
        assert await service.exercise_parent_right(
            token=TOKEN, request_type=ParentRightType.WITHDRAW_CONSENT, reason=None
        )
        # The link runs out.
        async with sessions.begin() as session:
            await session.execute(
                update(ConsentInvitation)
                .where(ConsentInvitation.token_digest == tokens.digest_value)
                .values(expires_at=ConsentInvitation.accepted_at)
            )

        dead = await service.consent_already_given(token=TOKEN)

        assert dead is not None and dead.decision == "withdrawn"
        error = consent_already_given_error(dead)
        assert error.status_code == 410
        assert error.detail["code"] == "consent_withdrawn"
        assert {"decidedAt", "parentAccountReady", "parentContact"} <= set(error.detail)
    finally:
        await engine.dispose()
