"""S54: a removed account answers account_closed; a paused one stays paused."""

from dataclasses import replace

import pytest

from nevo.auth.errors import AccountClosedError, AccountPausedError, SessionRevokedError

from .test_service import NOW, auth_user, harness_for, password_login, pin_login


async def test_a_removed_child_is_told_the_account_is_closed() -> None:
    user = auth_user()
    harness = harness_for(user)
    issued = await pin_login(harness)
    harness.users.users[0] = replace(user, status="deactivated", deactivated_at=NOW, closed=True)

    with pytest.raises(AccountClosedError) as raised:
        await harness.service.authenticate(issued.access_token)
    assert raised.value.code == "account_closed"
    # And on every later request with the same token.
    with pytest.raises(AccountClosedError):
        await harness.service.authenticate(issued.access_token)


async def test_a_paused_child_is_still_told_paused() -> None:
    user = auth_user()
    harness = harness_for(user)
    issued = await pin_login(harness)
    harness.users.users[0] = replace(user, status="deactivated", deactivated_at=NOW)

    with pytest.raises(AccountPausedError) as raised:
        await harness.service.authenticate(issued.access_token)
    assert not isinstance(raised.value, AccountClosedError)
    with pytest.raises(AccountPausedError):
        await harness.service.authenticate(issued.access_token)


async def test_a_deleted_account_is_closed() -> None:
    user = auth_user()
    harness = harness_for(user)
    issued = await pin_login(harness)
    harness.users.users.clear()

    with pytest.raises(AccountClosedError):
        await harness.service.authenticate(issued.access_token)


async def test_a_removed_teacher_whose_sessions_were_revoked_is_closed() -> None:
    """Removing a teacher revokes their sessions first, as admin_revoked."""
    teacher = auth_user(
        role="teacher",
        auth_method="email_password",
        email="teacher@example.com",
        password="valid-password",
        pin=None,
        login_identifier=None,
        school_auth_method="email_password",
    )
    harness = harness_for(teacher)
    issued = await password_login(harness)
    session = await harness.sessions.find_by_digest(f"digest:{issued.access_token}")
    await harness.sessions.revoke(session.id, reason="admin_revoked", revoked_at=NOW)
    harness.users.users[0] = replace(teacher, status="deactivated", deactivated_at=NOW, closed=True)

    with pytest.raises(AccountClosedError):
        await harness.service.authenticate(issued.access_token)


async def test_an_ordinary_sign_out_is_still_session_revoked() -> None:
    teacher = auth_user(
        role="teacher",
        auth_method="email_password",
        email="teacher@example.com",
        password="valid-password",
        pin=None,
        login_identifier=None,
        school_auth_method="email_password",
    )
    harness = harness_for(teacher)
    issued = await password_login(harness)
    session = await harness.sessions.find_by_digest(f"digest:{issued.access_token}")
    await harness.sessions.revoke(session.id, reason="admin_revoked", revoked_at=NOW)

    with pytest.raises(SessionRevokedError) as raised:
        await harness.service.authenticate(issued.access_token)
    assert not isinstance(raised.value, AccountClosedError)


def test_the_repository_marks_removal_as_closed() -> None:
    from datetime import UTC, datetime
    from uuid import uuid4

    from nevo.auth.repositories import SqlAlchemyUserRepository
    from nevo.db.models.account import User
    from nevo.domain.accounts.vocabulary import AuthMethod, UserRole, UserStatus

    def user(role, **extra):
        return User(
            id=uuid4(),
            role=role,
            auth_method=AuthMethod.PIN,
            status=UserStatus.DEACTIVATED,
            deactivated_at=datetime.now(UTC),
            **extra,
        )

    closed = SqlAlchemyUserRepository._to_auth_user
    # A child paused by the school or by a parent's withdrawal can come back.
    assert closed(user(UserRole.STUDENT), None).closed is False
    # A child whose school ended the purpose, or who was erased, cannot.
    assert closed(user(UserRole.STUDENT, purpose_ended_at=datetime.now(UTC)), None).closed
    assert closed(user(UserRole.STUDENT, anonymised_at=datetime.now(UTC)), None).closed
    # A member of staff has no pause: deactivating one is removing them.
    assert closed(user(UserRole.TEACHER), None).closed


async def test_signing_in_to_a_removed_account_says_closed() -> None:
    user = auth_user(status="deactivated", deactivated_at=NOW)
    harness = harness_for(replace(user, closed=True))

    with pytest.raises(AccountClosedError):
        await pin_login(harness)


async def test_signing_in_to_a_paused_account_still_says_paused() -> None:
    harness = harness_for(auth_user(status="deactivated", deactivated_at=NOW))

    with pytest.raises(AccountPausedError) as raised:
        await pin_login(harness)
    assert not isinstance(raised.value, AccountClosedError)
