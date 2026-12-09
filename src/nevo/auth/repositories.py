import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.sql.base import Executable

from nevo.auth.errors import RateLimitExceededError
from nevo.db.models.account import School, User
from nevo.db.models.auth import AuthAuditEvent, AuthLoginAttempt, AuthSession
from nevo.db.models.frontend_support import PasswordResetToken
from nevo.domain.accounts.vocabulary import AuthMethod, UserRole, UserStatus
from nevo.domain.auth.entities import AuthUser, SessionDraft, SessionRecord


class SqlAlchemyUserRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def find_by_email(self, email: str) -> AuthUser | None:
        statement = (
            select(User, School.auth_method)
            .outerjoin(School, School.id == User.school_id)
            .where(func.lower(User.email) == email)
            .limit(1)
        )
        return await self._find(statement)

    async def find_pin_user(
        self,
        school_code: str,
        login_identifier: str,
    ) -> AuthUser | None:
        statement = (
            select(User, School.auth_method)
            .join(School, School.id == User.school_id)
            .where(
                func.lower(School.school_code) == school_code,
                # The admission number is the identity a child is given and
                # types; login_identifier is the internal handle and is still
                # accepted so nothing signed in today stops working. SCRUM-202.
                or_(
                    func.lower(User.admission_number) == login_identifier,
                    func.lower(User.login_identifier) == login_identifier,
                ),
            )
            # Ordered so an admission number wins a collision with somebody
            # else's internal handle, which is the identity a school owns.
            # Descending: Postgres sorts false before true, so the plain
            # ascending form handed the win to the internal handle - the exact
            # opposite of this comment.
            .order_by((func.lower(User.admission_number) == login_identifier).desc())
            .limit(1)
        )
        return await self._find(statement)

    async def find_parents_by_contact(
        self,
        contact: str,
        *,
        school_code: str | None = None,
    ) -> list[AuthUser]:
        """Parents matching an email address or a phone number.

        A school reaches a parent however it has them - email for some, SMS
        for others - and the parent does not know which. One lookup covers
        both so the sign-in screen can ask for "email or phone" rather than
        making the parent guess which account they were given.

        Returns every match rather than the first: the same phone can belong
        to a parent at two schools, and picking one arbitrarily would sign
        somebody into the wrong child's records.
        """
        statement = (
            select(User, School.auth_method)
            .join(School, School.id == User.school_id)
            .where(
                User.role == UserRole.PARENT_GUARDIAN,
                or_(
                    func.lower(User.email) == contact,
                    func.lower(User.login_identifier) == contact,
                ),
            )
        )
        if school_code is not None:
            statement = statement.where(func.lower(School.school_code) == school_code)
        async with self._sessions() as session:
            rows = (await session.execute(statement)).all()
        return [self._to_auth_user(user, auth_method) for user, auth_method in rows]

    async def find_by_id(self, user_id: UUID) -> AuthUser | None:
        statement = (
            select(User, School.auth_method)
            .outerjoin(School, School.id == User.school_id)
            .where(User.id == user_id)
            .limit(1)
        )
        return await self._find(statement)

    async def update_password_hash(self, user_id: UUID, password_hash: str) -> None:
        async with self._sessions.begin() as session:
            await session.execute(
                update(User).where(User.id == user_id).values(password_hash=password_hash)
            )

    async def create_password_reset_token(self, email: str) -> str | None:
        async with self._sessions.begin() as session:
            user = await session.scalar(select(User).where(func.lower(User.email) == email))
            if user is None:
                return None
            token = secrets.token_urlsafe(32)
            session.add(
                PasswordResetToken(
                    user_id=user.id,
                    token_digest=hashlib.sha256(token.encode()).hexdigest(),
                    expires_at=datetime.now(UTC) + RESET_LINK_LIFETIME,
                )
            )
            return token

    async def complete_password_reset(
        self,
        *,
        token_digest: str,
        password_hash: str,
        now: datetime,
    ) -> str | None:
        async with self._sessions.begin() as session:
            record = await session.scalar(
                select(PasswordResetToken).where(
                    PasswordResetToken.token_digest == token_digest,
                    PasswordResetToken.used_at.is_(None),
                    PasswordResetToken.expires_at > now,
                )
            )
            if record is None:
                return None
            user = await session.get(User, record.user_id)
            if user is None:
                return None
            user.password_hash = password_hash
            user.auth_method = AuthMethod.EMAIL_PASSWORD
            record.used_at = now
            await session.execute(
                update(AuthSession)
                .where(AuthSession.user_id == user.id, AuthSession.revoked_at.is_(None))
                .values(revoked_at=now, revocation_reason="password_reset")
            )
            return user.account_type or "school"

    async def _find(self, statement: Executable) -> AuthUser | None:
        async with self._sessions() as session:
            result = await session.execute(statement)
            row = result.one_or_none()
            held = False
            if row is not None and row[0].role is UserRole.STUDENT:
                from nevo.consent.age_assurance import age_check_blocks

                held = await age_check_blocks(session, row[0].id)
        if row is None:
            return None
        user, school_auth_method = row
        account = self._to_auth_user(user, school_auth_method)
        if held:
            from dataclasses import replace

            account = replace(account, status="pending")
        return account

    @staticmethod
    def _to_auth_user(user: User, school_auth_method: AuthMethod | None) -> AuthUser:
        return AuthUser(
            id=user.id,
            school_id=user.school_id,
            role=user.role.value,
            auth_method=user.auth_method.value,
            status=user.status.value,
            email=user.email,
            password_hash=user.password_hash,
            pin_hash=user.pin_hash,
            login_identifier=user.login_identifier,
            school_auth_method=school_auth_method.value if school_auth_method is not None else None,
            deactivated_at=user.deactivated_at,
            preferences=dict(user.preferences or {}),
            account_type=user.account_type or "school",
            email_confirmed_at=user.email_confirmed_at,
            closed=_closed(user),
        )


def _closed(user: User) -> bool:
    """Whether this account was removed rather than paused. S54.

    A child is paused by the school's deactivate route or a parent's
    withdrawal, and either can be undone. Ending the purpose (leaving the
    school), erasure and the retention purge are removal. Staff have no
    pause: a deactivated teacher or administrator has been removed.
    """

    if user.role is UserRole.STUDENT:
        return any(
            getattr(user, name, None) is not None
            for name in ("purpose_ended_at", "anonymised_at", "retention_purged_at")
        )
    return user.status is UserStatus.DEACTIVATED


class SqlAlchemySessionRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def create(
        self,
        draft: SessionDraft,
        *,
        replace_active: bool,
    ) -> SessionRecord | None:
        replaced: SessionRecord | None = None
        active_ids: list[UUID] = []
        async with self._sessions.begin() as session:
            if replace_active:
                await session.execute(
                    text("SELECT id FROM users WHERE id = :user_id FOR UPDATE"),
                    {"user_id": draft.user_id},
                )
                active = await session.scalars(
                    select(AuthSession)
                    .where(
                        AuthSession.user_id == draft.user_id,
                        AuthSession.revoked_at.is_(None),
                    )
                    .order_by(AuthSession.created_at.desc())
                    .with_for_update()
                )
                active_sessions = list(active)
                if active_sessions:
                    replaced = to_session_record(active_sessions[0])
                    active_ids = [old_session.id for old_session in active_sessions]
                    await session.execute(
                        update(AuthSession)
                        .where(AuthSession.id.in_(active_ids))
                        .values(
                            revoked_at=draft.created_at,
                            revocation_reason="concurrent_login",
                        )
                    )

            device, browser = _signing_in_from()
            session.add(
                AuthSession(
                    device=device,
                    browser=browser,
                    id=draft.id,
                    user_id=draft.user_id,
                    role=UserRole(draft.role),
                    token_digest=draft.token_digest,
                    created_at=draft.created_at,
                    last_seen_at=draft.last_seen_at,
                    expires_at=draft.expires_at,
                )
            )
            await session.flush()
            if replace_active and replaced is not None:
                await session.execute(
                    update(AuthSession)
                    .where(
                        AuthSession.id.in_(active_ids),
                    )
                    .values(replaced_by_session_id=draft.id)
                )
        return replaced

    async def find_by_digest(self, token_digest: str) -> SessionRecord | None:
        async with self._sessions() as session:
            result = await session.scalar(
                select(AuthSession).where(AuthSession.token_digest == token_digest)
            )
        return to_session_record(result) if result else None

    async def touch(
        self,
        session_id: UUID,
        *,
        last_seen_at: datetime,
        expires_at: datetime,
    ) -> None:
        async with self._sessions.begin() as session:
            await session.execute(
                update(AuthSession)
                .where(
                    AuthSession.id == session_id,
                    AuthSession.revoked_at.is_(None),
                )
                .values(last_seen_at=last_seen_at, expires_at=expires_at)
            )

    async def revoke(
        self,
        session_id: UUID,
        *,
        reason: str,
        revoked_at: datetime,
    ) -> None:
        async with self._sessions.begin() as session:
            await session.execute(
                update(AuthSession)
                .where(
                    AuthSession.id == session_id,
                    AuthSession.revoked_at.is_(None),
                )
                .values(revoked_at=revoked_at, revocation_reason=reason)
            )

    async def list_for_user(self, user_id: UUID) -> list[SessionRecord]:
        async with self._sessions() as session:
            rows = await session.scalars(
                select(AuthSession)
                .where(AuthSession.user_id == user_id)
                .order_by(AuthSession.created_at.desc())
            )
            return [to_session_record(row) for row in rows]

    async def find_owned(self, session_id: UUID, user_id: UUID) -> SessionRecord | None:
        async with self._sessions() as session:
            result = await session.scalar(
                select(AuthSession).where(
                    AuthSession.id == session_id,
                    AuthSession.user_id == user_id,
                )
            )
        return to_session_record(result) if result else None

    async def revoke_all_for_user_except(
        self,
        user_id: UUID,
        *,
        except_session_id: UUID,
        reason: str,
        revoked_at: datetime,
    ) -> None:
        async with self._sessions.begin() as session:
            await session.execute(
                update(AuthSession)
                .where(
                    AuthSession.user_id == user_id,
                    AuthSession.id != except_session_id,
                    AuthSession.revoked_at.is_(None),
                )
                .values(revoked_at=revoked_at, revocation_reason=reason)
            )


#: Teslim, 7 Dec: three wrong attempts on one account, then three minutes,
#: then three fresh attempts. It was five in fifteen minutes, timed from the
#: first failure, which read as a twelve-minute wait.
#: How long a password reset link works. ResetReceipt.expires_in_minutes in
#: nevo.api.frontend_unblockers prints it; a test keeps the two equal (ME-K19).
RESET_LINK_LIFETIME = timedelta(hours=1)

ACCOUNT_ATTEMPTS = 3
ACCOUNT_PAUSE = timedelta(minutes=3)
#: The network limit only stops someone guessing across many accounts. It has
#: to sit well above the account limit, because a whole school signs in from
#: one address: at three, one child's typos would lock out the class.
NETWORK_FAILURES = 30
NETWORK_WINDOW = timedelta(minutes=15)


def account_paused_until(
    attempts: list[tuple[datetime, bool]],
    *,
    limit: int = ACCOUNT_ATTEMPTS,
    pause: timedelta = ACCOUNT_PAUSE,
) -> datetime | None:
    """When one account's pause ends, from its attempts oldest first.

    Every ``limit`` failures in a row start a pause of ``pause`` from the last
    of them. A success clears the run, and so does a pause ending: after one,
    the account has ``limit`` fresh attempts. None when not paused now or ever.
    """

    run = 0
    paused_until: datetime | None = None
    for occurred_at, succeeded in attempts:
        if paused_until is not None and occurred_at < paused_until:
            continue
        if succeeded:
            run = 0
            continue
        run += 1
        if run >= limit:
            paused_until = occurred_at + pause
            run = 0
    return paused_until


class SqlAlchemyLoginRateLimiter:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def check(self, identity_digest: str, ip_digest: str) -> None:
        now = datetime.now(UTC)
        async with self._sessions() as session:
            attempts = (
                await session.execute(
                    select(AuthLoginAttempt.occurred_at, AuthLoginAttempt.succeeded)
                    .where(
                        AuthLoginAttempt.identity_digest == identity_digest,
                        AuthLoginAttempt.occurred_at >= now - NETWORK_WINDOW,
                    )
                    .order_by(AuthLoginAttempt.occurred_at)
                )
            ).all()
            network, oldest = (
                await session.execute(
                    select(func.count(), func.min(AuthLoginAttempt.occurred_at)).where(
                        AuthLoginAttempt.ip_digest == ip_digest,
                        AuthLoginAttempt.succeeded.is_(False),
                        AuthLoginAttempt.occurred_at >= now - NETWORK_WINDOW,
                    )
                )
            ).one()
        paused_until = account_paused_until([(at, ok) for at, ok in attempts])
        if paused_until is not None and paused_until > now:
            raise RateLimitExceededError(paused_until)
        if network >= NETWORK_FAILURES and oldest is not None:
            raise RateLimitExceededError(oldest + NETWORK_WINDOW)

    async def record(
        self,
        identity_digest: str,
        ip_digest: str,
        *,
        succeeded: bool,
        occurred_at: datetime,
    ) -> None:
        async with self._sessions.begin() as session:
            session.add(
                AuthLoginAttempt(
                    identity_digest=identity_digest,
                    ip_digest=ip_digest,
                    succeeded=succeeded,
                    occurred_at=occurred_at,
                )
            )


class SqlAlchemyAuthAuditLog:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def record(
        self,
        event_type: str,
        *,
        occurred_at: datetime,
        user_id: UUID | None,
        session_id: UUID | None,
        identity_digest: str | None,
        ip_digest: str | None,
        details: dict[str, str] | None = None,
    ) -> None:
        async with self._sessions.begin() as session:
            session.add(
                AuthAuditEvent(
                    event_type=event_type,
                    occurred_at=occurred_at,
                    user_id=user_id,
                    session_id=session_id,
                    identity_digest=identity_digest,
                    ip_digest=ip_digest,
                    details=details,
                )
            )


def to_session_record(session: AuthSession) -> SessionRecord:
    return SessionRecord(
        id=session.id,
        user_id=session.user_id,
        role=session.role.value,
        token_digest=session.token_digest,
        created_at=session.created_at,
        last_seen_at=session.last_seen_at,
        expires_at=session.expires_at,
        revoked_at=session.revoked_at,
        revocation_reason=session.revocation_reason,
        replaced_by_session_id=session.replaced_by_session_id,
        device=session.device,
        browser=session.browser,
    )


def _signing_in_from() -> tuple[str | None, str | None]:
    """T18: the device and browser of the request creating a session.

    Read from the request context because every way of signing in (password,
    PIN, parent code, SSO, refresh) ends here and none of them is handed the
    request. Off the request path, a worker or a test, it is unknown.
    """

    from nevo.api.request_context import current_request
    from nevo.auth.devices import describe_client

    request = current_request()
    return describe_client(request.user_agent if request else None)
