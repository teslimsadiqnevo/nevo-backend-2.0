"""Identity for an individual (/me) account: register, verify, who am I.

Moved out of `nevo.api.individual_auth` verbatim (logic unchanged). See that
module's docstring for the shape of the flow.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Literal
from uuid import UUID, uuid4

from fastapi import Request
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.api.account_scope import AccountType
from nevo.auth.wiring import protect_identifier
from nevo.compliance.documents import LEARNER_TERMS
from nevo.consent import guardian
from nevo.db.models.account import User
from nevo.db.models.auth import AuthLoginAttempt, EmailConfirmation
from nevo.domain.accounts.vocabulary import AuthMethod, UserRole, UserStatus
from nevo.notifications import me_copy
from nevo.notifications.branding import render_email
from nevo.notifications.email import EmailDeliveryUnavailableError, ResendEmailDelivery
from nevo.notifications.links import (
    ADMIN_SIGN_IN_PATH,
    CHILD_SIGN_IN_PATH,
    ME_SIGN_IN_PATH,
    PARENT_SIGN_IN_PATH,
    TEACHER_SIGN_IN_PATH,
    sign_in_url,
)
from nevo.ops.support_alerts import Throttle

CODE_DIGITS = 6
CODE_LIFETIME = timedelta(minutes=30)

#: Wrong codes allowed per address in a window before verification pauses.
#: Five in fifteen minutes puts a million-code space years out of reach.
VERIFY_MAX_FAILURES = 5
VERIFY_WINDOW = timedelta(minutes=15)

#: The mail limiter: one code per interval, and a ceiling per day, per address.
#: Registration and resend share it, so neither can post to somebody else's
#: inbox faster than this.
RESEND_INTERVAL = timedelta(minutes=2)
RESENDS_PER_DAY = 5


class IndividualAuthError(Exception):
    pass


class TooManyAttempts(IndividualAuthError):
    def __init__(self, retry_at: datetime) -> None:
        self.retry_at = retry_at
        super().__init__(retry_at.isoformat())


class VerificationCodeInvalid(IndividualAuthError):
    pass


@dataclass
class ConsentStateResult:
    required: bool
    state: str


def _normal(email: str) -> str:
    return email.strip().casefold()


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _code_digest(confirmation_id: UUID, code: str) -> str:
    # Salted with the confirmation's own id: a six-digit code alone would
    # collide across accounts on the unique token_digest column.
    return _digest(f"me-verify:{confirmation_id}:{code}")


def verify_identity(email: str) -> str:
    return protect_identifier(f"me-verify-email:{email}")


def ip_identity(ip: str) -> str:
    return protect_identifier(f"me-verify-ip:{ip}")


async def consent_state(session: AsyncSession, user: User) -> ConsentStateResult:
    view = await guardian.consent_view(session, user)
    return ConsentStateResult(required=view.required, state=view.state)


async def _mail_pause(session: AsyncSession, user_id: UUID, now: datetime) -> datetime | None:
    """When the next code may be sent to this account, or None if now."""

    row = (
        await session.execute(
            select(func.count(), func.max(EmailConfirmation.created_at)).where(
                EmailConfirmation.user_id == user_id,
                EmailConfirmation.created_at >= now - timedelta(days=1),
            )
        )
    ).one()
    count, latest = int(row[0] or 0), row[1]
    if latest is not None and latest + RESEND_INTERVAL > now:
        return latest + RESEND_INTERVAL
    if count >= RESENDS_PER_DAY:
        oldest = await session.scalar(
            select(func.min(EmailConfirmation.created_at)).where(
                EmailConfirmation.user_id == user_id,
                EmailConfirmation.created_at >= now - timedelta(days=1),
            )
        )
        return (oldest or now) + timedelta(days=1)
    return None


async def _issue_code(session: AsyncSession, user: User, now: datetime) -> str:
    await session.execute(
        update(EmailConfirmation)
        .where(
            EmailConfirmation.user_id == user.id,
            EmailConfirmation.confirmed_at.is_(None),
            EmailConfirmation.superseded_at.is_(None),
        )
        .values(superseded_at=now)
    )
    code = f"{secrets.randbelow(10**CODE_DIGITS):0{CODE_DIGITS}d}"
    confirmation_id = uuid4()
    session.add(
        EmailConfirmation(
            id=confirmation_id,
            user_id=user.id,
            email=str(user.email),
            token_digest=_code_digest(confirmation_id, code),
            expires_at=now + CODE_LIFETIME,
            created_at=now,
        )
    )
    return code


async def send_code(request: Request, user: User, code: str) -> None:
    mailer = getattr(request.app.state, "email_delivery", None)
    if not isinstance(mailer, ResendEmailDelivery):
        return
    minutes = int(CODE_LIFETIME.total_seconds() // 60)
    try:
        await mailer.send(
            to=str(user.email),
            subject=me_copy.VERIFY_SUBJECT,
            text=me_copy.verify_text(first_name=user.first_name, code=code, minutes=minutes),
            html=render_email(
                heading=me_copy.VERIFY_SUBJECT,
                paragraphs=me_copy.verify_paragraphs(
                    first_name=user.first_name, code=code, minutes=minutes
                ),
                code=code,
                code_label="Verification code",
                preheader=f"Your code is {code}. It works for {minutes} minutes.",
            ),
        )
    except EmailDeliveryUnavailableError:
        # The account exists and a resend is one button away; registration
        # is not failed over the email provider being down.
        return


async def individual_by_email(session: AsyncSession, email: str) -> User | None:
    return await session.scalar(
        select(User).where(
            func.lower(User.email) == email,
            User.account_type == AccountType.INDIVIDUAL.value,
        )
    )


#: One "you already have an account" email per address per hour, so a script
#: hammering register cannot flood someone's inbox.
_ALREADY_REGISTERED = Throttle(timedelta(hours=1))


def already_registered_kind(
    user: User,
) -> tuple[me_copy.AlreadyRegisteredKind, str | None]:
    """Which email answers a sign-up with this account's address, and its sign-in page.

    Every kind of account an address can belong to, so nobody is sent to a
    door that will not open for them:
    - closed (deactivated), any kind: no sign-in page, support instead;
    - a /me learner: /me sign-in (an unverified one never gets here; it is
      sent a fresh code instead);
    - a parent: the parent sign-in, by emailed code, which also opens an
      account consent created and nobody has signed in to yet;
    - school staff not yet activated: their school's invitation, no page;
    - school staff: the admin or the teacher sign-in;
    - a school child: the child sign-in, with school code and PIN.
    """

    if user.status is UserStatus.DEACTIVATED or user.deactivated_at is not None:
        return "closed", None
    if user.account_type == AccountType.INDIVIDUAL.value:
        return "me", ME_SIGN_IN_PATH
    role = UserRole(user.role)
    if role is UserRole.PARENT_GUARDIAN:
        return "parent", PARENT_SIGN_IN_PATH
    if role is UserRole.STUDENT:
        return "school_child", CHILD_SIGN_IN_PATH
    if user.status is UserStatus.INVITED:
        return "staff_invited", None
    if role is UserRole.TEACHER:
        return "school_staff", TEACHER_SIGN_IN_PATH
    return "school_staff", ADMIN_SIGN_IN_PATH


#: S132: which sign-in a reset link ends on, by the sign-in page above.
SignInFor = Literal["me", "teacher", "admin", "parent", "child"]
_SIGN_IN_FOR: dict[str, SignInFor] = {
    ME_SIGN_IN_PATH: "me",
    TEACHER_SIGN_IN_PATH: "teacher",
    ADMIN_SIGN_IN_PATH: "admin",
    PARENT_SIGN_IN_PATH: "parent",
    CHILD_SIGN_IN_PATH: "child",
}


def sign_in_for(user: User) -> SignInFor | None:
    """S132: whose sign-in this account uses; None when it has none to use."""

    _, path = already_registered_kind(user)
    return _SIGN_IN_FOR.get(path) if path else None


async def _tell_the_address_in_use(session: AsyncSession, request: Request, user: User) -> None:
    """Signing up with an address in use used to leave them waiting for a code (ME-K21).

    The 202 stays the same, so the screen still says nothing about whether
    the address is registered; the inbox is where the answer goes, which only
    its owner reads. A /me account that was never verified gets a fresh code,
    as a resend would. Any other account gets the "you already have an
    account" email that fits it (already_registered_kind), with a button to
    the sign-in page that will let it in.
    """

    closed = user.status is UserStatus.DEACTIVATED or user.deactivated_at is not None
    if (
        user.account_type == AccountType.INDIVIDUAL.value
        and user.email_confirmed_at is None
        and not closed
    ):
        await resend_verification(session, request, email=str(user.email))
        return
    if not me_copy.ALREADY_REGISTERED_APPROVED or not _ALREADY_REGISTERED.allow(str(user.id)):
        return
    mailer = getattr(request.app.state, "email_delivery", None)
    if not isinstance(mailer, ResendEmailDelivery):
        return
    kind, path = already_registered_kind(user)
    email = me_copy.already_registered_email(kind, first_name=user.first_name)
    sign_in = sign_in_url(mailer.frontend_base_url, path) if path else None
    try:
        await mailer.send(
            to=str(user.email),
            subject=email.subject,
            text=email.text(sign_in),
            html=render_email(
                heading=email.subject,
                paragraphs=email.paragraphs,
                cta=(email.cta, sign_in) if email.cta and sign_in else None,
                footnote=email.footnote,
                preheader=email.preheader,
            ),
        )
    except EmailDeliveryUnavailableError:
        return


async def register(
    session: AsyncSession,
    request: Request,
    *,
    first_name: str,
    last_name: str | None,
    email: str,
    password_hash: str,
    date_of_birth: date,
) -> None:
    """Create an unverified individual account and email it a code.

    The answer is the same 202 whether or not the address is already in use,
    and the password is hashed either way so the timing does not say either.
    An under-18 is registered, not refused (ruling A); their consent state is
    outstanding until a guardian consents (Phase 1b).
    """

    normalized = _normal(email)
    taken = await session.scalar(select(User).where(func.lower(User.email) == normalized))
    if taken is not None:
        await _tell_the_address_in_use(session, request, taken)
        return

    now = datetime.now(UTC)
    user = User(
        school_id=None,
        account_type=AccountType.INDIVIDUAL.value,
        role=UserRole.STUDENT,
        auth_method=AuthMethod.EMAIL_PASSWORD,
        status=UserStatus.ACTIVE,
        first_name=first_name,
        last_name=last_name,
        email=normalized,
        password_hash=password_hash,
        date_of_birth=date_of_birth,
        terms_accepted_at=now,
        terms_version=LEARNER_TERMS.version(),
    )
    session.add(user)
    try:
        await session.flush()
    except IntegrityError:
        # Lost a race to the same address. Same answer as any address in use.
        await session.rollback()
        return
    code = await _issue_code(session, user, now)
    await session.commit()
    await send_code(request, user, code)


async def verify_email(
    session: AsyncSession,
    *,
    email: str,
    code: str,
    ip: str,
) -> User:
    """Exchange the emailed code for a verified account."""

    normalized = _normal(email)
    identity = verify_identity(normalized)
    ip_digest = ip_identity(ip)
    now = datetime.now(UTC)

    failures_row = (
        await session.execute(
            select(func.count(), func.min(AuthLoginAttempt.occurred_at)).where(
                AuthLoginAttempt.identity_digest == identity,
                AuthLoginAttempt.succeeded.is_(False),
                AuthLoginAttempt.occurred_at >= now - VERIFY_WINDOW,
            )
        )
    ).one()
    if int(failures_row[0] or 0) >= VERIFY_MAX_FAILURES and failures_row[1] is not None:
        raise TooManyAttempts(failures_row[1] + VERIFY_WINDOW)

    user = await individual_by_email(session, normalized)
    confirmation = None
    if user is not None and user.email_confirmed_at is None:
        confirmation = await session.scalar(
            select(EmailConfirmation)
            .where(
                EmailConfirmation.user_id == user.id,
                EmailConfirmation.confirmed_at.is_(None),
                EmailConfirmation.superseded_at.is_(None),
                EmailConfirmation.expires_at > now,
            )
            .order_by(EmailConfirmation.created_at.desc())
            .limit(1)
        )
    matched = (
        confirmation is not None
        and user is not None
        and secrets.compare_digest(
            confirmation.token_digest,
            _code_digest(confirmation.id, code),
        )
    )
    if not matched:
        session.add(
            AuthLoginAttempt(
                identity_digest=identity,
                ip_digest=ip_digest,
                succeeded=False,
                occurred_at=now,
            )
        )
        await session.commit()
        raise VerificationCodeInvalid()

    assert user is not None and confirmation is not None
    confirmation.confirmed_at = now
    user.email_confirmed_at = now
    await session.commit()
    return user


async def resend_verification(session: AsyncSession, request: Request, *, email: str) -> None:
    """Send a fresh code.

    Always succeeds silently: for an unknown address, an already-verified
    one, and one the mail limiter is holding. A visible failure only for
    known addresses would say which addresses are registered; the app keeps
    its own countdown instead.
    """

    normalized = _normal(email)
    user = await individual_by_email(session, normalized)
    if user is None or user.email_confirmed_at is not None:
        return
    now = datetime.now(UTC)
    if await _mail_pause(session, user.id, now) is not None:
        return
    code = await _issue_code(session, user, now)
    await session.commit()
    await send_code(request, user, code)
