"""L40 / T20 / S19 item 8: the parent withdraw link.

Seven days, single use, recorded against its consent.
"""

import os
import uuid
from datetime import UTC, datetime, timedelta

import asyncpg
import pytest
from fastapi import HTTPException
from sqlalchemy import select

from nevo.api.consent import inspect_withdraw_link, use_parent_withdraw_link
from nevo.consent.repositories import SqlAlchemyConsentRepository
from nevo.consent.service import ConsentService
from nevo.consent.withdraw_links import issue_withdraw_link
from nevo.db.models.account import ConsentRecord, User
from nevo.db.models.consent import ConsentWithdrawLink
from nevo.db.models.product import ParentDataRequest
from nevo.db.session import create_engine, create_session_factory
from nevo.domain.accounts.vocabulary import ConsentStatus, ConsentType, UserStatus
from nevo.domain.consent.entities import ConsentActor
from nevo.domain.consent.vocabulary import LEARNING_PERMISSION, ParentContactMethod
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

ISSUED = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


class _Clock:
    def __init__(self) -> None:
        self.now = ISSUED


async def test_a_withdraw_link_withdraws_its_one_consent_once_within_seven_days() -> None:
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
    clock = _Clock()
    service = ConsentService(
        repository=SqlAlchemyConsentRepository(sessions),
        token_service=tokens,
        public_base_url="https://app.nevo.test",
        now=lambda: clock.now,
    )
    try:
        tokens.digest_value = f"consent-{uuid.uuid4().hex}"
        queued = await service.request_parent_consent(
            ConsentActor(user_id=admin_id, school_id=school_id),
            student_id=child,
            parent_name="Ada Parent",
            parent_contact=f"withdraw-{uuid.uuid4().hex[:10]}@example.com",
            contact_method=ParentContactMethod.EMAIL,
            consent_types=LEARNING_PERMISSION,
        )
        completion = await service.complete_parent_consent(
            token=FixedConsentTokenService.token,
            granted_types=LEARNING_PERMISSION,
        )
        assert completion is not None

        withdraw_token = f"withdraw-token-{uuid.uuid4().hex}"
        async with sessions.begin() as session:
            record_id = await session.scalar(
                select(ConsentRecord.id).where(
                    ConsentRecord.subject_user_id == child,
                    ConsentRecord.consent_type == ConsentType.DATA_PROCESSING,
                )
            )
            assert record_id is not None
            await issue_withdraw_link(
                session,
                consent_record_id=record_id,
                parent_link_id=queued.parent_link_id,
                token_digest=service.token_digest(withdraw_token),
                now=ISSUED,
            )

        async with sessions() as session:
            read = await inspect_withdraw_link(withdraw_token, service, session)
        assert read.state == "usable"
        assert read.consent_type is ConsentType.DATA_PROCESSING
        assert read.stops_access is True
        assert read.expires_at == ISSUED + timedelta(days=30)
        # S77: the school is named for the page's dead ends and footer, and
        # whether this parent has an account says which restore line is true.
        assert read.school_name
        assert isinstance(read.parent_account_ready, bool)

        # Seven days to the second is too late; just before is not.
        clock.now = ISSUED + timedelta(days=30)
        async with sessions() as session:
            assert (await inspect_withdraw_link(withdraw_token, service, session)).state == (
                "expired"
            )
            with pytest.raises(HTTPException) as expired:
                await use_parent_withdraw_link(withdraw_token, service, session)
        assert expired.value.status_code == 410

        clock.now = ISSUED + timedelta(days=6, hours=23)
        async with sessions() as session:
            used = await use_parent_withdraw_link(withdraw_token, service, session)
        assert used.state == "used"
        assert used.used_at == clock.now
        assert used.request_id is not None

        async with sessions() as session:
            record = await session.get(ConsentRecord, record_id)
            assert record is not None and record.status is ConsentStatus.WITHDRAWN
            # The whole permission, not the half the link is tied to (L241).
            statuses = await session.scalars(
                select(ConsentRecord.status).where(ConsentRecord.subject_user_id == child)
            )
            assert list(statuses) == [ConsentStatus.WITHDRAWN] * 2
            student = await session.get(User, child)
            assert student is not None and student.status is UserStatus.DEACTIVATED
            row = await session.scalar(
                # By this link's own token: with the withdraw path set,
                # consenting has already issued the receipt's link as well.
                select(ConsentWithdrawLink).where(
                    ConsentWithdrawLink.token_digest == service.token_digest(withdraw_token)
                )
            )
            assert row is not None and row.parent_data_request_id == used.request_id
            logged = await session.get(ParentDataRequest, used.request_id)
            assert logged is not None and logged.request_type == "withdraw_consent"

        # Single use.
        async with sessions() as session:
            with pytest.raises(HTTPException) as again:
                await use_parent_withdraw_link(withdraw_token, service, session)
        assert again.value.status_code == 409
        assert again.value.detail["code"] == "withdraw_link_used"

        async with sessions() as session:
            with pytest.raises(HTTPException) as unknown:
                await inspect_withdraw_link("not-a-link", service, session)
        assert unknown.value.status_code == 404
    finally:
        await engine.dispose()
