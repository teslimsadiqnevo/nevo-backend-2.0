"""parentAccountReady says whether the parent can sign in, not whether a row exists (S36).

Completing consent links an invited parent stub to the child. The flag used
to read that link, so a parent who had only ticked the consent boxes was sent
to sign in with an account that had no password and no verified code, and
was refused. The flag now applies the sign-in rule itself: the account is
active and not deactivated.
"""

import os
import uuid
from datetime import UTC, datetime, timedelta

import asyncpg
import pytest

from nevo.consent.repositories import SqlAlchemyConsentRepository
from nevo.consent.service import ConsentService
from nevo.db.session import create_engine, create_session_factory
from nevo.domain.accounts.vocabulary import ConsentType
from nevo.domain.consent.entities import ConsentActor
from nevo.domain.consent.vocabulary import ParentContactMethod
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


async def _school_with_two_children() -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, uuid.UUID]:
    connection = await asyncpg.connect(asyncpg_url())
    try:
        school_id = await create_school(connection)
        admin_id = await create_user(
            connection, school_id=school_id, role="senco_admin", auth_method="email_password"
        )
        first_child = await create_user(
            connection, school_id=school_id, role="student", auth_method="pin"
        )
        second_child = await create_user(
            connection, school_id=school_id, role="student", auth_method="pin"
        )
    finally:
        await connection.close()
    return school_id, admin_id, first_child, second_child


async def _set_parent(parent_id: uuid.UUID, *, status: str, deactivated: bool) -> None:
    connection = await asyncpg.connect(asyncpg_url())
    try:
        await connection.execute(
            """
            UPDATE users
            SET status = $2, deactivated_at = CASE WHEN $3 THEN now() ELSE NULL END
            WHERE id = $1
            """,
            parent_id,
            status,
            deactivated,
        )
    finally:
        await connection.close()


async def test_ready_follows_the_sign_in_rule_through_every_state() -> None:
    assert TEST_DATABASE_URL is not None
    school_id, admin_id, first_child, second_child = await _school_with_two_children()

    engine = create_engine(TEST_DATABASE_URL)
    tokens = FixedConsentTokenService()
    parent_email = f"ready-{uuid.uuid4().hex[:12]}@example.com"
    service = ConsentService(
        repository=SqlAlchemyConsentRepository(create_session_factory(engine)),
        token_service=tokens,
        public_base_url="https://app.nevo.test",
        now=lambda: datetime(2026, 7, 4, 12, 0, tzinfo=UTC),
    )
    actor = ConsentActor(user_id=admin_id, school_id=school_id)
    token = FixedConsentTokenService.token
    try:
        tokens.digest_value = f"ready-first-{uuid.uuid4().hex}"
        await service.request_parent_consent(
            actor,
            student_id=first_child,
            parent_name="Ada Parent",
            parent_contact=parent_email,
            contact_method=ParentContactMethod.EMAIL,
            consent_types=frozenset({ConsentType.DATA_PROCESSING}),
        )

        # Invited, nothing done yet: no account at all.
        invited = await service.parent_invitation(token=token)
        assert invited is not None
        assert invited.parent_account_ready is False

        # Consent given. This links an invited stub, which is the state the
        # old flag got wrong: a parent row exists, but sign-in refuses it.
        completion = await service.complete_parent_consent(
            token=token,
            granted_types=frozenset({ConsentType.DATA_PROCESSING}),
        )
        assert completion is not None
        assert completion.parent_account_ready is False
        # S125: the link's date as it stands after consent.
        assert completion.link_expires_at is not None
        assert completion.link_expires_at - completion.completed_at >= timedelta(days=30)
        consented = await service.parent_invitation(token=token)
        assert consented is not None
        assert consented.parent_account_ready is False

        # Password set: the account is active and sign-in accepts it.
        account = await service.activate_parent_account(token=token, password_hash="argon2-hash")
        assert account is not None
        accepted = await service.parent_invitation(token=token)
        assert accepted is not None
        assert accepted.parent_account_ready is True

        # A second child at the same school reuses that active account, so
        # completing this consent says ready straight away.
        tokens.digest_value = f"ready-second-{uuid.uuid4().hex}"
        await service.request_parent_consent(
            actor,
            student_id=second_child,
            parent_name="Ada Parent",
            parent_contact=parent_email,
            contact_method=ParentContactMethod.EMAIL,
            consent_types=frozenset({ConsentType.DATA_PROCESSING}),
        )
        sibling = await service.complete_parent_consent(
            token=token,
            granted_types=frozenset({ConsentType.DATA_PROCESSING}),
        )
        assert sibling is not None
        assert sibling.parent_id == completion.parent_id
        assert sibling.parent_account_ready is True

        # Disabled: sign-in refuses a deactivated account, so not ready.
        # (ck_users_deactivated_at_matches_status keeps the status and the
        # timestamp together, so this is the one disabled shape there is.)
        await _set_parent(completion.parent_id, status="deactivated", deactivated=True)
        disabled = await service.parent_invitation(token=token)
        assert disabled is not None
        assert disabled.parent_account_ready is False
    finally:
        await engine.dispose()


async def test_a_parent_who_consented_can_sign_in_by_code_after_the_link_dies() -> None:
    """S71: the expired link fell back to the contact lookup and left them invited."""

    from sqlalchemy import select

    from nevo.db.models.account import User

    assert TEST_DATABASE_URL is not None
    school_id, admin_id, child, _ = await _school_with_two_children()
    engine = create_engine(TEST_DATABASE_URL)
    sessions = create_session_factory(engine)
    tokens = FixedConsentTokenService()
    agreed_email = f"agreed-{uuid.uuid4().hex[:12]}@example.com"
    service = ConsentService(
        repository=SqlAlchemyConsentRepository(sessions),
        token_service=tokens,
        public_base_url="https://app.nevo.test",
        now=lambda: datetime(2026, 7, 4, 12, 0, tzinfo=UTC),
    )
    actor = ConsentActor(user_id=admin_id, school_id=school_id)
    token = FixedConsentTokenService.token

    async def ask(student, email):
        tokens.digest_value = f"s71-{uuid.uuid4().hex}"
        await service.request_parent_consent(
            actor,
            student_id=student,
            parent_name="Ada Parent",
            parent_contact=email,
            contact_method=ParentContactMethod.EMAIL,
            consent_types=frozenset({ConsentType.DATA_PROCESSING}),
        )

    try:
        await ask(child, agreed_email)
        completion = await service.complete_parent_consent(
            token=token, granted_types=frozenset({ConsentType.DATA_PROCESSING})
        )
        assert completion is not None and completion.parent_account_ready is False

        # The link is dead (expired or replaced): no token reaches the lookup.
        found = await service.parent_for_login(contact=agreed_email, token=None)

        assert found is not None
        async with sessions() as session:
            parent = await session.scalar(select(User).where(User.id == completion.parent_id))
        assert parent is not None and parent.status.value == "active"
    finally:
        await engine.dispose()
