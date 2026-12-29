"""A parent who withdrew can give the consent back, through the real triggers.

From 1 December every restore was refused: withdrawing schedules the child's
deletion, and a scheduled deletion was read as too late.
"""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime, timedelta

import asyncpg
import pytest
from fastapi import HTTPException

from nevo.api.parent_rights import (
    RestoreRequest,
    WithdrawalRequest,
    my_consents,
    restore_consent,
    withdraw_consent,
)
from nevo.db.models.account import ConsentRecord, User
from nevo.db.models.consent import ParentLink
from nevo.db.session import create_engine, create_session_factory
from nevo.domain.accounts.vocabulary import (
    ConsentMethod,
    ConsentStatus,
    UserStatus,
)
from nevo.domain.consent.vocabulary import (
    LEARNING_PERMISSION,
    ConsentConfirmationSource,
    ParentContactMethod,
)
from nevo.retention.queries import end_purpose
from nevo.student_roster.repositories import SqlAlchemyStudentRosterRepository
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


@pytest.fixture
async def family():
    assert TEST_DATABASE_URL is not None
    connection = await asyncpg.connect(asyncpg_url())
    try:
        school = await create_school(connection)
        child = await create_user(connection, school_id=school, role="student", auth_method="pin")
        parent = await create_user(
            connection, school_id=school, role="parent_guardian", auth_method="email_password"
        )
    finally:
        await connection.close()
    engine = create_engine(TEST_DATABASE_URL)
    sessions = create_session_factory(engine)
    async with sessions.begin() as session:
        session.add(
            ParentLink(
                school_id=school,
                student_id=child,
                parent_id=parent,
                parent_name="A Parent",
                parent_contact=f"{uuid.uuid4().hex}@example.com",
                contact_method=ParentContactMethod.EMAIL,
                account_created=True,
            )
        )
        for kind in LEARNING_PERMISSION:
            session.add(
                ConsentRecord(
                    subject_user_id=child,
                    consent_type=kind,
                    status=ConsentStatus.CONFIRMED,
                    confirmation_source=ConsentConfirmationSource.PARENT,
                    confirmed_by_parent_id=parent,
                    confirmed_via=ConsentMethod.DIGITAL,
                    confirmed_at=datetime.now(UTC),
                )
            )
    yield sessions, school, child, parent
    await engine.dispose()


async def _withdraw(sessions, child, parent) -> None:
    async with sessions() as session:
        await withdraw_consent(WithdrawalRequest(student_id=child), parent, session)


async def _refused(sessions, child, parent) -> None:
    async with sessions() as session:
        (held,) = await my_consents(parent, session)
        assert held.consents[0].restorable is False
    async with sessions() as session:
        with pytest.raises(HTTPException) as refused:
            await restore_consent(RestoreRequest(student_id=child), parent, session)
    assert refused.value.detail["code"] == "consent_not_restorable"


async def test_a_parent_gives_back_what_they_withdrew_and_the_deletion_stops(family) -> None:
    sessions, _, child, parent = family
    await _withdraw(sessions, child, parent)
    async with sessions() as session:
        student = await session.get(User, child)
        assert student.status is UserStatus.DEACTIVATED and student.retention_due_at is not None
        (held,) = await my_consents(parent, session)
        assert held.consents[0].restorable is True

    async with sessions() as session:
        outcome = await restore_consent(RestoreRequest(student_id=child), parent, session)
    assert set(outcome.restored_types) == LEARNING_PERMISSION
    async with sessions() as session:
        student = await session.get(User, child)
        assert student.status is UserStatus.ACTIVE
        # Or the child would be back in lessons and deleted 180 days later.
        assert student.purpose_ended_at is None and student.retention_due_at is None

    # And again: the way out and the way back both still work.
    await _withdraw(sessions, child, parent)
    async with sessions() as session:
        await restore_consent(RestoreRequest(student_id=child), parent, session)


async def test_a_child_the_school_removed_first_stays_removed(family) -> None:
    sessions, school, child, parent = family
    await SqlAlchemyStudentRosterRepository(sessions).set_student_status(
        school, child, active=False
    )
    await _withdraw(sessions, child, parent)
    await _refused(sessions, child, parent)


async def test_a_child_the_school_removed_afterwards_stays_removed(family) -> None:
    sessions, school, child, parent = family
    await _withdraw(sessions, child, parent)
    async with sessions() as session:
        due = (await session.get(User, child)).retention_due_at
    async with sessions() as session:
        await end_purpose(session, school, child)
    async with sessions() as session:
        # The school's decision does not push the deletion back.
        assert (await session.get(User, child)).retention_due_at == due
    await _refused(sessions, child, parent)


async def test_a_deletion_that_is_due_is_too_late(family) -> None:
    sessions, _, child, parent = family
    await _withdraw(sessions, child, parent)
    long_ago = datetime.now(UTC) - timedelta(days=200)
    async with sessions.begin() as session:
        student = await session.get(User, child)
        student.purpose_ended_at = student.deactivated_at = long_ago
    await _refused(sessions, child, parent)
