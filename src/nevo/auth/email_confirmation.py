"""An administrator proves they own the address they registered with.

Moved out of `nevo.api.email_confirmation` verbatim (logic unchanged). See
that module's docstring for why this flow exists.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.db.models.account import User
from nevo.db.models.auth import EmailConfirmation
from nevo.notifications.branding import render_email
from nevo.notifications.email import EmailDeliveryUnavailableError, ResendEmailDelivery
from nevo.notifications.links import admin_email_confirmation_url

#: Long enough for a school owner to find the email the next morning, short
#: enough that a link in an old inbox is not a standing key to a tenant. Stated
#: in the email and on the expired screen, so nobody meets it as a surprise.
CONFIRMATION_LIFETIME = timedelta(hours=48)

#: A resend is one email, not a queue. Anything faster is a way to use Nevo to
#: post to somebody else's inbox.
RESEND_INTERVAL = timedelta(minutes=2)


class EmailConfirmationError(Exception):
    pass


class ConfirmationCredentialRequired(EmailConfirmationError):
    pass


class ConfirmationRecentlySent(EmailConfirmationError):
    def __init__(self, wait_seconds: int) -> None:
        self.wait_seconds = wait_seconds
        super().__init__(str(wait_seconds))


class EmailAlreadyConfirmed(EmailConfirmationError):
    pass


class EmailAlreadyInUse(EmailConfirmationError):
    pass


@dataclass
class ConfirmationState:
    status_: str
    email: str | None
    expires_at: datetime | None
    message: str


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def issue_confirmation(
    session: AsyncSession,
    user: User,
    *,
    now: datetime | None = None,
) -> tuple[EmailConfirmation, str]:
    """Start a new confirmation and put every earlier one beyond use.

    Superseding rather than deleting: a link that was emailed and then
    replaced should say it is no longer the current one, which it cannot do
    if the row it refers to is gone.
    """

    issued_at = now or datetime.now(UTC)
    await session.execute(
        update(EmailConfirmation)
        .where(
            EmailConfirmation.user_id == user.id,
            EmailConfirmation.confirmed_at.is_(None),
            EmailConfirmation.superseded_at.is_(None),
        )
        .values(superseded_at=issued_at)
    )
    token = secrets.token_urlsafe(32)
    confirmation = EmailConfirmation(
        user_id=user.id,
        email=str(user.email),
        token_digest=_digest(token),
        expires_at=issued_at + CONFIRMATION_LIFETIME,
    )
    session.add(confirmation)
    return confirmation, token


async def send_confirmation(
    mailer: ResendEmailDelivery,
    *,
    to: str,
    token: str,
    admin_name: str | None,
) -> None:
    link = admin_email_confirmation_url(mailer.frontend_base_url, token=token)
    hours = int(CONFIRMATION_LIFETIME.total_seconds() // 3600)
    greeting = f"Hello {admin_name}," if admin_name else "Hello,"
    try:
        await mailer.send(
            to=to,
            subject="Confirm your email address for Nevo",
            text=(
                f"{greeting}\n\n"
                "Confirm this address so your school's Nevo workspace is yours "
                f"to run:\n{link}\n\n"
                f"The link works for {hours} hours. Until it is confirmed you "
                "can look around the console, but you cannot add classes, "
                "invite teachers or request parental consent.\n"
            ),
            html=render_email(
                heading="Confirm your email address",
                paragraphs=[
                    greeting,
                    "Confirm this address so your school's Nevo workspace is yours to run.",
                    f"The link works for {hours} hours. Until it is confirmed "
                    "you can look around the console, but you cannot add "
                    "classes, invite teachers or request parental consent.",
                ],
                cta=("Confirm my address", link),
            ),
        )
    except EmailDeliveryUnavailableError:
        # Registration is not failed over an email provider being down: the
        # account exists, and a resend is one button away.
        return


def pending_state(confirmation: EmailConfirmation) -> ConfirmationState:
    return ConfirmationState(
        status_="pending",
        email=confirmation.email,
        expires_at=confirmation.expires_at,
        message=(
            "We sent a link to "
            f"{confirmation.email}. Confirm it to start adding classes and "
            "inviting your team."
        ),
    )


async def outstanding(session: AsyncSession, user: User) -> EmailConfirmation | None:
    return await session.scalar(
        select(EmailConfirmation)
        .where(
            EmailConfirmation.user_id == user.id,
            EmailConfirmation.confirmed_at.is_(None),
            EmailConfirmation.superseded_at.is_(None),
            EmailConfirmation.expires_at > datetime.now(UTC),
        )
        .order_by(EmailConfirmation.created_at.desc())
    )


def read_state(user: User, confirmation: EmailConfirmation | None) -> ConfirmationState:
    """What the console shows an administrator about their own address."""

    if user.email_confirmed_at is not None:
        return ConfirmationState(
            status_="confirmed",
            email=str(user.email),
            expires_at=None,
            message="Your email address is confirmed.",
        )
    if confirmation is None:
        return ConfirmationState(
            status_="expired",
            email=str(user.email),
            expires_at=None,
            message="Your confirmation link has run out. Send yourself a new one.",
        )
    return pending_state(confirmation)


async def verify(session: AsyncSession, token: str) -> ConfirmationState:
    """Confirm an address from the link in the email.

    Unauthenticated by design: the person following the link may be reading
    their mail on a phone they have never signed in on, and a confirmation
    that demands a session first is a confirmation nobody completes.

    The three failures are told apart, because "that did not work" leaves a
    school owner with nothing to do next.
    """

    confirmation = await session.scalar(
        select(EmailConfirmation).where(EmailConfirmation.token_digest == _digest(token))
    )
    if confirmation is None:
        return ConfirmationState(
            status_="invalid",
            email=None,
            expires_at=None,
            message=(
                "This link does not belong to a Nevo account. Check you opened "
                "the most recent email we sent you."
            ),
        )
    if confirmation.confirmed_at is not None:
        return ConfirmationState(
            status_="already_confirmed",
            email=confirmation.email,
            expires_at=None,
            message="This address is already confirmed. You can sign in.",
        )
    expired = confirmation.expires_at <= datetime.now(UTC)
    if expired or confirmation.superseded_at is not None:
        return ConfirmationState(
            status_="expired",
            email=confirmation.email,
            expires_at=None,
            message=(
                "This link has run out. Sign in and send yourself a new one "
                "from the banner at the top of the console."
            ),
        )
    now = datetime.now(UTC)
    confirmation.confirmed_at = now
    user = await session.get(User, confirmation.user_id)
    if user is not None:
        user.email_confirmed_at = now
    await session.commit()
    return ConfirmationState(
        status_="confirmed",
        email=confirmation.email,
        expires_at=None,
        message="Your address is confirmed. Your workspace is open.",
    )


async def who_is_asking(
    session: AsyncSession,
    *,
    signed_in_user: User | None,
    token: str | None,
) -> User:
    """The account this resend is for: the session's, or the token's.

    The token is looked up whatever state it is in - expired, superseded,
    already used - because every one of those is a person on the expired-link
    screen with a reason to want another email.
    """

    if signed_in_user is not None:
        return signed_in_user
    confirmation = (
        await session.scalar(
            select(EmailConfirmation).where(EmailConfirmation.token_digest == _digest(token))
        )
        if token
        else None
    )
    user = await session.get(User, confirmation.user_id) if confirmation is not None else None
    if user is None:
        raise ConfirmationCredentialRequired()
    return user


async def resend(
    session: AsyncSession,
    mailer: ResendEmailDelivery,
    *,
    signed_in_user: User | None,
    token: str | None,
) -> ConfirmationState:
    """Send the confirmation again, at most once every couple of minutes.

    Two ways in. Signed in, it is the banner in the console. Signed out, it is
    the expired-link screen, and the expired token is the credential - the
    same argument that makes it one on /verify, and safer here, because the
    only thing this does is post to the address already on the account.
    """

    user = await who_is_asking(session, signed_in_user=signed_in_user, token=token)
    if user.email_confirmed_at is not None:
        return ConfirmationState(
            status_="already_confirmed",
            email=str(user.email),
            expires_at=None,
            message="Your email address is already confirmed.",
        )
    last_sent = await session.scalar(
        select(func.max(EmailConfirmation.created_at)).where(EmailConfirmation.user_id == user.id)
    )
    now = datetime.now(UTC)
    if last_sent is not None and now - last_sent < RESEND_INTERVAL:
        wait = int((RESEND_INTERVAL - (now - last_sent)).total_seconds())
        raise ConfirmationRecentlySent(wait)
    confirmation, token_ = await issue_confirmation(session, user, now=now)
    await session.commit()
    await send_confirmation(
        mailer,
        to=str(user.email),
        token=token_,
        admin_name=user.first_name,
    )
    return pending_state(confirmation)


async def change_email(
    session: AsyncSession,
    mailer: ResendEmailDelivery,
    *,
    user: User,
    new_email: str,
) -> ConfirmationState:
    """Correct a mistyped address, which is why this exists at all.

    Only before confirmation. Changing a confirmed address is changing who
    owns the highest-permission account in a school, and that is not a field
    edit - it is a decision with its own ticket.
    """

    if user.email_confirmed_at is not None:
        raise EmailAlreadyConfirmed()
    wanted = new_email.casefold()
    taken = await session.scalar(
        select(User.id).where(func.lower(User.email) == wanted, User.id != user.id)
    )
    if taken is not None:
        raise EmailAlreadyInUse()
    user.email = wanted
    confirmation, token = await issue_confirmation(session, user)
    await session.commit()
    await send_confirmation(
        mailer,
        to=wanted,
        token=token,
        admin_name=user.first_name,
    )
    return pending_state(confirmation)
