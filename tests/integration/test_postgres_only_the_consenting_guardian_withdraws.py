"""S89 (SCRUM-306): only the guardian who gave consent can withdraw it, by link too.

The emailed link used to switch a child's learning off for anyone holding a
valid one: a second guardian's own link, or a forwarded email. The signed-in
route already refused that case; the link now refuses it the same way, and
its read says whether to offer Withdraw at all.
"""

import os
import uuid
from datetime import UTC, datetime

import asyncpg
import pytest
from fastapi import HTTPException
from sqlalchemy import update

from nevo.api.parent_rights import (
    RestoreRequest,
    WithdrawalRequest,
    my_consents,
    restore_consent,
    withdraw_consent,
)
from nevo.consent.errors import ConsentBelongsToAnotherGuardianError
from nevo.consent.permission import permission_status_of
from nevo.consent.repositories import SqlAlchemyConsentRepository
from nevo.consent.service import ConsentService
from nevo.db.models.account import ConsentRecord, User
from nevo.db.models.consent import ParentLink
from nevo.db.session import create_engine, create_session_factory
from nevo.domain.accounts.vocabulary import ConsentMethod, ConsentStatus, ConsentType, UserStatus
from nevo.domain.consent.entities import ConsentActor
from nevo.domain.consent.vocabulary import (
    LEARNING_PERMISSION,
    ConsentConfirmationSource,
    ParentContactMethod,
    ParentRightType,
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
            consent_types=LEARNING_PERMISSION,
        )

    try:
        await ask(first, "Ada Parent")
        await ask(second, "Bola Parent")

        # The first guardian agrees.
        tokens.digest_value = first
        completion = await service.complete_parent_consent(
            token=TOKEN, granted_types=LEARNING_PERMISSION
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
            consent_types=LEARNING_PERMISSION,
        )
        await service.confirm_by_school(
            ConsentActor(user_id=admin_id, school_id=school_id),
            student_id=child,
            consent_types=LEARNING_PERMISSION,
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


async def _child_of_two_guardians(sessions) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    """One guardian agreed before the permission was whole, the other to the rest."""

    connection = await asyncpg.connect(asyncpg_url())
    try:
        school_id = await create_school(connection)
        child = await create_user(
            connection, school_id=school_id, role="student", auth_method="pin"
        )
        guardians = [
            await create_user(
                connection,
                school_id=school_id,
                role="parent_guardian",
                auth_method="email_password",
            )
            for _ in range(2)
        ]
    finally:
        await connection.close()
    at = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
    async with sessions.begin() as session:
        for guardian, kind in zip(
            guardians,
            (ConsentType.DATA_PROCESSING, ConsentType.CROSS_BORDER_TRANSFER),
            strict=True,
        ):
            session.add(
                ParentLink(
                    school_id=school_id,
                    student_id=child,
                    parent_id=guardian,
                    parent_name="A Parent",
                    parent_contact=f"{uuid.uuid4().hex}@example.com",
                    contact_method=ParentContactMethod.EMAIL,
                    account_created=True,
                )
            )
            session.add(
                ConsentRecord(
                    subject_user_id=child,
                    consent_type=kind,
                    status=ConsentStatus.CONFIRMED,
                    confirmation_source=ConsentConfirmationSource.PARENT,
                    confirmed_by_parent_id=guardian,
                    confirmed_via=ConsentMethod.DIGITAL,
                    confirmed_at=at,
                )
            )
    return child, guardians[0], guardians[1]


async def _with_no_deletion_scheduled(sessions, child: uuid.UUID) -> None:
    """The one state the restore route accepts (S44). Withdrawing leaves it."""

    async with sessions.begin() as session:
        await session.execute(
            update(User)
            .where(User.id == child)
            .values(status=UserStatus.ACTIVE, deactivated_at=None, purpose_ended_at=None)
        )


@pytest.mark.parametrize("who", [0, 1])
async def test_either_guardian_who_gave_part_of_the_permission_can_withdraw_it(who) -> None:
    """L241: asking for both would leave nobody able to take it back."""

    assert TEST_DATABASE_URL is not None
    engine = create_engine(TEST_DATABASE_URL)
    sessions = create_session_factory(engine)
    try:
        child, *guardians = await _child_of_two_guardians(sessions)
        parent = guardians[who]
        async with sessions() as session:
            (held,) = await my_consents(parent, session)
            assert [item.can_withdraw for item in held.consents] == [True, True]
            outcome = await withdraw_consent(WithdrawalRequest(student_id=child), parent, session)
            assert set(outcome.withdrawn_types) == LEARNING_PERMISSION
        async with sessions() as session:
            student = await session.get(User, child)
            assert student is not None and student.status is UserStatus.DEACTIVATED

        await _with_no_deletion_scheduled(sessions, child)
        # The one who took it back may give it again, and the other may not.
        async with sessions() as session:
            with pytest.raises(HTTPException) as refused:
                await restore_consent(RestoreRequest(student_id=child), guardians[1 - who], session)
            assert refused.value.status_code == 403
        async with sessions() as session:
            restored = await restore_consent(RestoreRequest(student_id=child), parent, session)
            assert restored.effect.startswith("Your child can use Nevo again.")
            assert await permission_status_of(session, child) is ConsentStatus.CONFIRMED
    finally:
        await engine.dispose()


async def test_giving_consent_back_does_not_agree_to_a_half_never_answered() -> None:
    assert TEST_DATABASE_URL is not None
    engine = create_engine(TEST_DATABASE_URL)
    sessions = create_session_factory(engine)
    try:
        child, parent, _ = await _child_of_two_guardians(sessions)
        async with sessions.begin() as session:
            await session.execute(
                update(ConsentRecord)
                .where(
                    ConsentRecord.subject_user_id == child,
                    ConsentRecord.consent_type == ConsentType.CROSS_BORDER_TRANSFER,
                )
                .values(
                    status=ConsentStatus.PENDING,
                    confirmation_source=None,
                    confirmed_by_parent_id=None,
                    confirmed_via=None,
                    confirmed_at=None,
                )
            )
        async with sessions() as session:
            await withdraw_consent(WithdrawalRequest(student_id=child), parent, session)
        await _with_no_deletion_scheduled(sessions, child)
        async with sessions() as session:
            assert await permission_status_of(session, child) is ConsentStatus.WITHDRAWN
            restored = await restore_consent(RestoreRequest(student_id=child), parent, session)
            assert "agreed to all of the permission" in restored.effect
            assert await permission_status_of(session, child) is ConsentStatus.PENDING
    finally:
        await engine.dispose()
