"""S89 (SCRUM-306): only the guardian who gave consent can withdraw it, by link too.

The emailed link used to switch a child's learning off for anyone holding a
valid one: a second guardian's own link, or a forwarded email. The signed-in
route already refused that case; the link now refuses it the same way, and
its read says whether to offer Withdraw at all.
"""

import os
import uuid

import asyncpg
import pytest

from nevo.consent.errors import ConsentBelongsToAnotherGuardianError
from nevo.consent.repositories import SqlAlchemyConsentRepository
from nevo.consent.service import ConsentService
from nevo.db.models.account import ConsentRecord, User
from nevo.db.session import create_engine, create_session_factory
from nevo.domain.accounts.vocabulary import ConsentMethod, ConsentType, UserStatus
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


async def test_a_second_guardians_link_cannot_withdraw_the_first_guardians_consent() -> None:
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
    service = ConsentService(
        repository=SqlAlchemyConsentRepository(sessions),
        token_service=tokens,
        public_base_url="https://app.nevo.test",
    )
    actor = ConsentActor(user_id=admin_id, school_id=school_id)
    first, second = (f"guardian-{uuid.uuid4().hex}" for _ in range(2))

    async def ask(digest: str, name: str) -> None:
        tokens.digest_value = digest
        await service.request_parent_consent(
            actor,
            student_id=child,
            parent_name=name,
            parent_contact=f"{digest[:20]}@example.com",
            contact_method=ParentContactMethod.EMAIL,
            consent_types=frozenset({ConsentType.DATA_PROCESSING}),
        )

    try:
        await ask(first, "Ada Parent")
        await ask(second, "Bola Parent")

        # The first guardian agrees.
        tokens.digest_value = first
        completion = await service.complete_parent_consent(
            token=TOKEN, granted_types=frozenset({ConsentType.DATA_PROCESSING})
        )
        assert completion is not None

        # The second guardian's own link: Withdraw is not offered, and is refused.
        tokens.digest_value = second
        read = await service.parent_invitation(token=TOKEN)
        assert read is not None and read.can_withdraw is False
        with pytest.raises(ConsentBelongsToAnotherGuardianError):
            await service.exercise_parent_right(
                token=TOKEN, request_type=ParentRightType.WITHDRAW_CONSENT, reason=None
            )
        async with sessions() as session:
            student = await session.get(User, child)
            assert student is not None and student.status is not UserStatus.DEACTIVATED

        # The guardian who gave it still can.
        tokens.digest_value = first
        read = await service.parent_invitation(token=TOKEN)
        assert read is not None and read.can_withdraw is True
        outcome = await service.exercise_parent_right(
            token=TOKEN, request_type=ParentRightType.WITHDRAW_CONSENT, reason=None
        )
        assert outcome is not None
        async with sessions() as session:
            record = await session.scalar(
                ConsentRecord.__table__.select().where(
                    ConsentRecord.subject_user_id == child,
                    ConsentRecord.consent_type == ConsentType.DATA_PROCESSING,
                )
            )
            student = await session.get(User, child)
        assert student is not None and student.status is UserStatus.DEACTIVATED
        assert record is not None
    finally:
        await engine.dispose()


async def test_a_consent_no_parent_gave_can_be_withdrawn_by_any_linked_guardian() -> None:
    """The school recorded it: refusing everyone would leave it unwithdrawable."""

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
    service = ConsentService(
        repository=SqlAlchemyConsentRepository(sessions),
        token_service=tokens,
        public_base_url="https://app.nevo.test",
    )
    try:
        tokens.digest_value = f"guardian-{uuid.uuid4().hex}"
        await service.request_parent_consent(
            ConsentActor(user_id=admin_id, school_id=school_id),
            student_id=child,
            parent_name="Ada Parent",
            parent_contact=f"{tokens.digest_value[:20]}@example.com",
            contact_method=ParentContactMethod.EMAIL,
            consent_types=frozenset({ConsentType.DATA_PROCESSING}),
        )
        await service.confirm_by_school(
            ConsentActor(user_id=admin_id, school_id=school_id),
            student_id=child,
            consent_types=frozenset({ConsentType.DATA_PROCESSING}),
            confirmed_via=ConsentMethod.VERBAL,
        )

        read = await service.parent_invitation(token=TOKEN)
        assert read is not None and read.can_withdraw is True
        assert (
            await service.exercise_parent_right(
                token=TOKEN, request_type=ParentRightType.WITHDRAW_CONSENT, reason=None
            )
            is not None
        )
    finally:
        await engine.dispose()
