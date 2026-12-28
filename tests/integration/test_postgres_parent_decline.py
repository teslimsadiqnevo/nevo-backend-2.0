"""A parent who says no, or not now, has not used up their link (S62).

Completing a request with grantedTypes [] used to set the invitation's
accepted_at, so the link was spent, create the parent's account, and the GET
then turned "accepted and still pending" into CONFIRMED. A parent who had
just declined was shown a consent they had not given, and could not come
back to give it.
"""

import os
import uuid
from datetime import UTC, datetime, timedelta

import asyncpg
import pytest
from sqlalchemy import select

from nevo.consent.errors import PermissionIsWholeError
from nevo.consent.permission import permission_held, permission_status_of
from nevo.consent.repositories import SqlAlchemyConsentRepository
from nevo.consent.service import ConsentService
from nevo.db.models.account import ConsentRecord, User
from nevo.db.session import create_engine, create_session_factory
from nevo.domain.accounts.vocabulary import ConsentMethod, ConsentStatus, ConsentType
from nevo.domain.consent.entities import ConsentActor
from nevo.domain.consent.vocabulary import (
    LEARNING_PERMISSION,
    ConsentConfirmationSource,
    ParentContactMethod,
)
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


async def _school_with_child() -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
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
    return school_id, admin_id, child


async def _parent_users(contact: str) -> int:
    connection = await asyncpg.connect(asyncpg_url())
    try:
        return int(
            await connection.fetchval("SELECT count(*) FROM users WHERE lower(email) = $1", contact)
        )
    finally:
        await connection.close()


def _service(engine, tokens, at: datetime) -> ConsentService:  # type: ignore[no-untyped-def]
    return ConsentService(
        repository=SqlAlchemyConsentRepository(create_session_factory(engine)),
        token_service=tokens,
        public_base_url="https://app.nevo.test",
        now=lambda: at,
    )


async def test_a_decline_keeps_the_link_and_does_not_read_as_confirmed() -> None:
    assert TEST_DATABASE_URL is not None
    school_id, admin_id, child = await _school_with_child()
    engine = create_engine(TEST_DATABASE_URL)
    tokens = FixedConsentTokenService()
    tokens.digest_value = f"decline-{uuid.uuid4().hex}"
    contact = f"decline-{uuid.uuid4().hex[:12]}@example.com"
    asked = datetime(2026, 7, 4, 12, 0, tzinfo=UTC)
    declined_at = datetime(2026, 7, 5, 9, 0, tzinfo=UTC)
    token = FixedConsentTokenService.token
    try:
        await _service(engine, tokens, asked).request_parent_consent(
            ConsentActor(user_id=admin_id, school_id=school_id),
            student_id=child,
            parent_name="Ada Parent",
            parent_contact=contact,
            contact_method=ParentContactMethod.EMAIL,
            consent_types=LEARNING_PERMISSION,
        )

        service = _service(engine, tokens, declined_at)
        declined = await service.complete_parent_consent(token=token, granted_types=frozenset())
        assert declined is not None
        assert declined.confirmed_types == frozenset()
        assert declined.declined_types == LEARNING_PERMISSION
        # Nobody to sign in: a parent who said no has no account made for them.
        assert declined.parent_id is None
        assert declined.parent_account_created is False
        assert await _parent_users(contact) == 0

        view = await service.parent_invitation(token=token)
        assert view is not None
        assert view.status is ConsentStatus.PENDING
        assert view.decided_at is None
        assert view.declined_at == declined_at

        # The link still works: the parent can come back and agree.
        later = datetime(2026, 7, 6, 9, 0, tzinfo=UTC)
        agreed = await _service(engine, tokens, later).complete_parent_consent(
            token=token,
            granted_types=LEARNING_PERMISSION,
        )
        assert agreed is not None
        assert agreed.confirmed_types == LEARNING_PERMISSION
        assert agreed.parent_id is not None
        confirmed = await _service(engine, tokens, later).parent_invitation(token=token)
        assert confirmed is not None
        assert confirmed.status is ConsentStatus.CONFIRMED
        assert confirmed.decided_at == later
        assert confirmed.declined_at is None

        # And now it is used up.
        again = await _service(engine, tokens, later).complete_parent_consent(
            token=token, granted_types=frozenset()
        )
        assert again is None
    finally:
        await engine.dispose()


async def test_a_parent_who_agreed_to_half_is_asked_for_the_whole_permission() -> None:
    """L241: agreeing before it covered handling outside Nigeria holds the child."""

    assert TEST_DATABASE_URL is not None
    school_id, admin_id, child = await _school_with_child()
    engine = create_engine(TEST_DATABASE_URL)
    sessions = create_session_factory(engine)
    tokens = FixedConsentTokenService()
    tokens.digest_value = f"half-{uuid.uuid4().hex}"
    at = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
    token = FixedConsentTokenService.token
    service = _service(engine, tokens, at)
    try:
        async with sessions.begin() as session:
            session.add(
                ConsentRecord(
                    subject_user_id=child,
                    consent_type=ConsentType.DATA_PROCESSING,
                    status=ConsentStatus.CONFIRMED,
                    confirmation_source=ConsentConfirmationSource.SCHOOL,
                    confirmed_by_admin_id=admin_id,
                    confirmed_via=ConsentMethod.VERBAL,
                    confirmed_at=at,
                )
            )
        async with sessions() as session:
            assert await permission_status_of(session, child) is ConsentStatus.PENDING

        await service.request_parent_consent(
            ConsentActor(user_id=admin_id, school_id=school_id),
            student_id=child,
            parent_name="Ada Parent",
            parent_contact=f"half-{uuid.uuid4().hex[:12]}@example.com",
            contact_method=ParentContactMethod.EMAIL,
            consent_types=frozenset({ConsentType.CROSS_BORDER_TRANSFER}),
        )
        view = await service.parent_invitation(token=token)
        assert view is not None
        assert view.consent_types == LEARNING_PERMISSION
        assert view.status is ConsentStatus.PENDING

        # Half an answer is neither a yes nor a no, and does not use the link.
        with pytest.raises(PermissionIsWholeError):
            await service.complete_parent_consent(
                token=token, granted_types=frozenset({ConsentType.CROSS_BORDER_TRANSFER})
            )
        async with sessions() as session:
            assert await permission_status_of(session, child) is ConsentStatus.PENDING

        agreed = await service.complete_parent_consent(
            token=token, granted_types=LEARNING_PERMISSION
        )
        assert agreed is not None
        async with sessions() as session:
            assert await permission_status_of(session, child) is ConsentStatus.CONFIRMED
            held = await session.scalar(select(permission_held(User.id)).where(User.id == child))
            assert held is True
    finally:
        await engine.dispose()


async def test_a_dead_link_says_so_when_the_parent_already_consented() -> None:
    """S5 R9: a replaced or expired link, for a child whose parent already agreed."""

    assert TEST_DATABASE_URL is not None
    school_id, admin_id, child = await _school_with_child()
    engine = create_engine(TEST_DATABASE_URL)
    tokens = FixedConsentTokenService()
    contact = f"dead-{uuid.uuid4().hex[:12]}@example.com"
    asked = datetime(2026, 7, 4, 12, 0, tzinfo=UTC)
    agreed_at = datetime(2026, 7, 5, 9, 0, tzinfo=UTC)
    token = FixedConsentTokenService.token
    actor = ConsentActor(user_id=admin_id, school_id=school_id)
    first, second = f"first-{uuid.uuid4().hex}", f"second-{uuid.uuid4().hex}"
    try:
        service = _service(engine, tokens, asked)
        for digest in (first, second):
            # The school sends twice; the second send replaces the first link.
            tokens.digest_value = digest
            await service.request_parent_consent(
                actor,
                student_id=child,
                parent_name="Ada Parent",
                parent_contact=contact,
                contact_method=ParentContactMethod.EMAIL,
                consent_types=LEARNING_PERMISSION,
            )
        tokens.digest_value = first
        assert await service.parent_invitation(token=token) is None
        # Not answered yet: a dead link is only dead.
        assert await service.consent_already_given(token=token) is None

        tokens.digest_value = second
        later = _service(engine, tokens, agreed_at)
        await later.complete_parent_consent(token=token, granted_types=LEARNING_PERMISSION)

        tokens.digest_value = first
        given = await later.consent_already_given(token=token)
        assert given is not None
        assert given.confirmed_at == agreed_at
        assert given.consent_types == LEARNING_PERMISSION
        assert given.parent_account_ready is False

        # Expired as well as replaced: the second link, a year on.
        tokens.digest_value = second
        year_on = _service(engine, tokens, datetime(2027, 7, 5, tzinfo=UTC))
        assert await year_on.parent_invitation(token=token) is None
        expired = await year_on.consent_already_given(token=token)
        assert expired is not None
        assert expired.confirmed_at == agreed_at
        # S125: the date the link stood at after consent, 30 days on from it.
        assert expired.link_expires_at is not None
        assert expired.link_expires_at - agreed_at >= timedelta(days=30)

        # An unknown token says nothing about anybody.
        tokens.digest_value = f"unknown-{uuid.uuid4().hex}"
        assert await year_on.consent_already_given(token=token) is None
    finally:
        await engine.dispose()


async def test_a_resend_reuses_the_guardian_and_replaces_the_old_link() -> None:
    """S61: the same guardian, a new link, and the old one stops working."""

    assert TEST_DATABASE_URL is not None
    school_id, admin_id, child = await _school_with_child()
    engine = create_engine(TEST_DATABASE_URL)
    tokens = FixedConsentTokenService()
    token = FixedConsentTokenService.token
    actor = ConsentActor(user_id=admin_id, school_id=school_id)
    first, second = f"r1-{uuid.uuid4().hex}", f"r2-{uuid.uuid4().hex}"
    try:
        service = _service(engine, tokens, datetime(2026, 7, 4, 12, 0, tzinfo=UTC))
        tokens.digest_value = first
        sent = await service.request_parent_consent(
            actor,
            student_id=child,
            parent_name="Ada Parent",
            parent_contact=f"resend-{uuid.uuid4().hex[:12]}@example.com",
            contact_method=ParentContactMethod.EMAIL,
            consent_types=LEARNING_PERMISSION,
        )
        tokens.digest_value = second
        again = await service.resend_parent_consent(
            actor, student_id=child, parent_link_id=sent.parent_link_id
        )
        assert again.parent_link_id == sent.parent_link_id
        assert again.invitation_id != sent.invitation_id
        assert await service.parent_invitation(token=token) is not None
        tokens.digest_value = first
        assert await service.parent_invitation(token=token) is None
    finally:
        await engine.dispose()


async def test_an_expired_link_cannot_get_a_sign_in_code() -> None:
    """S36 (2): request-code honours the link's expiry, as the GET does."""

    assert TEST_DATABASE_URL is not None
    school_id, admin_id, child = await _school_with_child()
    engine = create_engine(TEST_DATABASE_URL)
    tokens = FixedConsentTokenService()
    tokens.digest_value = f"code-{uuid.uuid4().hex}"
    token = FixedConsentTokenService.token
    contact = f"code-{uuid.uuid4().hex[:12]}@example.com"
    try:
        asked = _service(engine, tokens, datetime(2026, 7, 4, 12, 0, tzinfo=UTC))
        await asked.request_parent_consent(
            ConsentActor(user_id=admin_id, school_id=school_id),
            student_id=child,
            parent_name="Ada Parent",
            parent_contact=contact,
            contact_method=ParentContactMethod.EMAIL,
            consent_types=LEARNING_PERMISSION,
        )
        late = _service(engine, tokens, datetime(2026, 9, 1, tzinfo=UTC))
        assert await late.parent_invitation(token=token) is None
        assert await late.parent_for_login(contact=contact, token=token) is None
        # Nothing was made or switched on for the expired link.
        assert await _parent_users(contact) == 0

        # Inside the thirty days the same request works.
        assert await asked.parent_for_login(contact=contact, token=token) is not None
        assert await _parent_users(contact) == 1
    finally:
        await engine.dispose()
