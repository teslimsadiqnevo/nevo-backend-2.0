"""L40: the email confirming consent carries a one-time withdraw link."""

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
from nevo.notifications import links
from tests.consent.fakes import FixedConsentTokenService
from tests.integration.test_postgres_parent_consent import (
    TEST_DATABASE_URL,
    asyncpg_url,
    create_school,
    create_user,
    pytestmark,  # noqa: F401 - the same integration marks and skip
)

NOW = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)


async def _consent(*, path: str | None, monkeypatch: pytest.MonkeyPatch) -> uuid.UUID:
    monkeypatch.setattr(links, "PARENT_WITHDRAW_PATH", path)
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
    tokens = FixedConsentTokenService()
    tokens.digest_value = f"digest-{uuid.uuid4().hex}"
    engine = create_engine(TEST_DATABASE_URL)
    service = ConsentService(
        repository=SqlAlchemyConsentRepository(create_session_factory(engine)),
        token_service=tokens,
        public_base_url="https://app.nevo.test",
        now=lambda: NOW,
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
        await service.complete_parent_consent(
            token=tokens.token, granted_types=frozenset({ConsentType.DATA_PROCESSING})
        )
    finally:
        await engine.dispose()
    return queued.invitation_id


async def test_the_receipt_carries_a_thirty_day_link(monkeypatch: pytest.MonkeyPatch) -> None:
    invitation_id = await _consent(path="/parent/withdraw", monkeypatch=monkeypatch)
    connection = await asyncpg.connect(asyncpg_url())
    try:
        receipt_url = await connection.fetchval(
            "SELECT consent_url FROM consent_notification_outbox"
            " WHERE invitation_id = $1 AND kind = 'receipt'",
            invitation_id,
        )
        expires_at = await connection.fetchval(
            "SELECT w.expires_at FROM consent_withdraw_links w"
            " JOIN consent_invitations i ON i.parent_link_id = w.parent_link_id"
            " WHERE i.id = $1",
            invitation_id,
        )
    finally:
        await connection.close()
    assert receipt_url.startswith("https://app.nevo.test/parent/withdraw/")
    assert expires_at == NOW + timedelta(days=30)


async def test_no_link_is_sent_while_the_page_is_unconfirmed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    invitation_id = await _consent(path=None, monkeypatch=monkeypatch)
    connection = await asyncpg.connect(asyncpg_url())
    try:
        receipt_url = await connection.fetchval(
            "SELECT consent_url FROM consent_notification_outbox"
            " WHERE invitation_id = $1 AND kind = 'receipt'",
            invitation_id,
        )
    finally:
        await connection.close()
    assert receipt_url == ""
