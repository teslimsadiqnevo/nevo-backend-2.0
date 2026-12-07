import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.auth.errors import RateLimitExceededError
from nevo.auth.ports import CredentialHasher
from nevo.db.models.account import StudentClassEnrollment, User
from nevo.db.models.auth import AuthLoginAttempt
from nevo.db.models.product import StudentOnboardingGrant
from nevo.domain.accounts.age_bands import band_for_age
from nevo.domain.accounts.vocabulary import AuthMethod, UserRole, UserStatus
from nevo.domain.pin_change.entities import ProvisionedStudent
from nevo.pin_change.errors import CurrentPinRequiredError, OnboardingTokenInvalidError

PIN_CHANGE_MAX_ATTEMPTS = 5
PIN_CHANGE_WINDOW = timedelta(minutes=15)


def _pin_change_digest(prefix: str, value: object) -> str:
    return hashlib.sha256(f"pin-change:{prefix}:{value}".encode()).hexdigest()


def _onboarding_token_digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class SqlAlchemyPinChangeRepository:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        *,
        hasher: CredentialHasher,
    ) -> None:
        self._sessions = sessions
        self._hasher = hasher

    async def _pause(
        self, session: AsyncSession, identity_digest: str, ip_digest: str
    ) -> tuple[int, datetime | None]:
        cutoff = datetime.now(UTC) - PIN_CHANGE_WINDOW
        row = (
            await session.execute(
                select(func.count(), func.min(AuthLoginAttempt.occurred_at)).where(
                    AuthLoginAttempt.succeeded.is_(False),
                    AuthLoginAttempt.occurred_at >= cutoff,
                    or_(
                        AuthLoginAttempt.identity_digest == identity_digest,
                        AuthLoginAttempt.ip_digest == ip_digest,
                    ),
                )
            )
        ).one()
        return int(row[0] or 0), row[1]

    async def change_pin(
        self,
        *,
        user_id: UUID,
        current_pin: str | None,
        new_pin: str,
        ip_address: str,
    ) -> None:
        async with self._sessions() as session:
            user = await session.get(User, user_id)
            if user is None:
                raise CurrentPinRequiredError

            identity_digest = _pin_change_digest("student", user.id)
            ip_digest = _pin_change_digest("ip", ip_address)
            failures, oldest = await self._pause(session, identity_digest, ip_digest)
            if failures >= PIN_CHANGE_MAX_ATTEMPTS and oldest is not None:
                raise RateLimitExceededError(oldest + PIN_CHANGE_WINDOW)

            if user.pin_hash is not None and not await self._hasher.verify_pin_async(
                user.pin_hash, current_pin or ""
            ):
                now = datetime.now(UTC)
                session.add(
                    AuthLoginAttempt(
                        identity_digest=identity_digest,
                        ip_digest=ip_digest,
                        succeeded=False,
                        occurred_at=now,
                    )
                )
                await session.commit()
                failures, oldest = await self._pause(session, identity_digest, ip_digest)
                if failures >= PIN_CHANGE_MAX_ATTEMPTS and oldest is not None:
                    raise RateLimitExceededError(oldest + PIN_CHANGE_WINDOW)
                raise CurrentPinRequiredError

            user.pin_hash = await self._hasher.hash_pin_async(new_pin)
            user.auth_method = AuthMethod.PIN
            await session.execute(
                delete(AuthLoginAttempt).where(
                    AuthLoginAttempt.identity_digest == identity_digest,
                )
            )
            await session.commit()

    async def provision_student(
        self,
        *,
        onboarding_token: str,
        first_name: str,
        last_name: str | None,
        age: int | None,
        pin: str,
    ) -> ProvisionedStudent:
        from nevo.api.product_common import covered_by_a_current_invoice

        async with self._sessions() as session:
            grant = await session.scalar(
                select(StudentOnboardingGrant).where(
                    StudentOnboardingGrant.token_digest
                    == _onboarding_token_digest(onboarding_token),
                    StudentOnboardingGrant.used_at.is_(None),
                    StudentOnboardingGrant.expires_at > datetime.now(UTC),
                )
            )
            if grant is None:
                raise OnboardingTokenInvalidError

            identifier = f"NV-{secrets.token_hex(3).upper()}"
            user = User(
                school_id=grant.school_id,
                role=UserRole.STUDENT,
                auth_method=AuthMethod.PIN,
                first_name=first_name.strip(),
                last_name=last_name.strip() if last_name else None,
                login_identifier=identifier,
                # The band, not the age. This used to store str(age) - "11" -
                # which no consumer could match, so the mastery engine's
                # reading seed fell through to its default for every child
                # ever created here. SCRUM-175.
                age_band=band_for_age(age),
                pin_hash=await self._hasher.hash_pin_async(pin),
                # Same rule as the other two routes into a roster: active
                # only when the school is covered by an invoice that is not
                # overdue. This one activated unconditionally, so a child
                # joining from an invite link bypassed the check the single
                # add was making.
                status=(
                    UserStatus.ACTIVE
                    if await covered_by_a_current_invoice(session, grant.school_id)
                    else UserStatus.INVITED
                ),
            )
            session.add(user)
            await session.flush()
            session.add(StudentClassEnrollment(student_id=user.id, class_id=grant.class_id))
            grant.used_at = datetime.now(UTC)
            await session.commit()
            return ProvisionedStudent(user_id=user.id, login_identifier=identifier)
