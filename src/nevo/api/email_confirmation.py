"""An administrator proves they own the address they registered with.

The first account in a school holds the highest permissions in it - every
child's roster entry, every consent state, the adaptation log, the compliance
screen - and it was the only account that never proved ownership of its
address. A mistyped address at registration also left nobody able to recover
the account and no way to reach whoever does own it.

The ruling on what an unconfirmed administrator may do is deliberate: they can
read the console, and they can write nothing. A school owner who registers at
nine at night and cannot find the email abandons entirely if the door is shut,
so the door stays open and the writes do not.
"""

from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, EmailStr, Field
from sqlalchemy import func, select

from nevo.api.auth import OptionalPrincipalDependency, PrincipalDependency
from nevo.api.casing import CAMEL_CONFIG
from nevo.api.dependencies import DatabaseSession
from nevo.api.product_auth import _mailer as mailer
from nevo.api.product_common import actor_user
from nevo.api.response_models import CamelResponse
from nevo.auth import email_confirmation
from nevo.auth.email_confirmation import (  # noqa: F401 - re-exported for callers/tests
    CONFIRMATION_LIFETIME,
    RESEND_INTERVAL,
    issue_confirmation,
    pending_state,
    send_confirmation,
    who_is_asking,
)
from nevo.db.models.auth import EmailConfirmation

router = APIRouter(prefix="/api/v1", tags=["auth"])


class EmailConfirmationState(CamelResponse):
    """Where an administrator's address stands.

    Three outcomes rather than one error, because the console draws three
    different screens: a link that has run out, a link already used, and a
    link that never existed.
    """

    status: Literal["confirmed", "pending", "expired", "already_confirmed", "invalid"]
    email: str | None = None
    #: When the outstanding link stops working. Null once there is no link.
    expires_at: datetime | None = None
    #: What the screen tells a person to do next, in words they can act on.
    message: str


class ConfirmationToken(BaseModel):
    model_config = CAMEL_CONFIG

    token: Annotated[str, Field(min_length=10, max_length=200)]


class ResendRequest(BaseModel):
    """Who is asking for another link, when there is no session to say.

    The token is the credential. An expired link already identifies the
    account - that is why it works on /verify - and the new link goes to the
    address on the account, never to whoever presented the token. So holding
    an old link buys nothing except sending mail to its rightful owner, which
    is what the button is for.
    """

    model_config = CAMEL_CONFIG

    token: Annotated[str, Field(min_length=10, max_length=200)] | None = None


class EmailChange(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    email: EmailStr


def _state(state: email_confirmation.ConfirmationState) -> EmailConfirmationState:
    return EmailConfirmationState(
        status=state.status_,
        email=state.email,
        expires_at=state.expires_at,
        message=state.message,
    )


@router.get("/admin/email-confirmation", response_model=EmailConfirmationState)
async def read_email_confirmation(
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> EmailConfirmationState:
    """What the console shows an administrator about their own address."""

    user = await actor_user(session, principal)
    confirmation = None
    if user.email_confirmed_at is None:
        confirmation = await email_confirmation.outstanding(session, user)
    return _state(email_confirmation.read_state(user, confirmation))


@router.post(
    "/admin/email-confirmation/verify",
    response_model=EmailConfirmationState,
    # The handler has never taken a principal, but the document inherited the
    # global bearer and said it did, so the one route a signed-out person must
    # be able to call read as closed to them.
    openapi_extra={"security": []},
)
async def verify_email(
    payload: ConfirmationToken,
    session: DatabaseSession,
) -> EmailConfirmationState:
    """Confirm an address from the link in the email."""

    return _state(await email_confirmation.verify(session, payload.token))


@router.post(
    "/admin/email-confirmation/resend",
    response_model=EmailConfirmationState,
    # Optional, not absent: the console calls this signed in, and the expired
    # link screen is reached from an email on a device that has never signed
    # in at all. Requiring a session there meant the one screen that exists to
    # offer a new link could not offer one.
    openapi_extra={"security": [{"HTTPBearer": []}, {}]},
    responses={
        401: {
            "description": (
                "confirmation_credential_required when neither a session nor a "
                "recognised confirmation token was presented"
            )
        },
        429: {
            "description": (
                "confirmation_recently_sent, with retryAfterSeconds. One email "
                "every two minutes per account, however it was asked for."
            )
        },
    },
)
async def resend_confirmation(
    request: Request,
    principal: OptionalPrincipalDependency,
    session: DatabaseSession,
    payload: ResendRequest | None = None,
) -> EmailConfirmationState:
    """Send the confirmation again, at most once every couple of minutes.

    Two ways in. Signed in, it is the banner in the console. Signed out, it is
    the expired-link screen, and the expired token is the credential - the
    same argument that makes it one on /verify, and safer here, because the
    only thing this does is post to the address already on the account.
    """

    signed_in_user = await actor_user(session, principal) if principal is not None else None
    try:
        user = await who_is_asking(
            session,
            signed_in_user=signed_in_user,
            token=(payload.token if payload else None),
        )
    except email_confirmation.ConfirmationCredentialRequired as error:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={
                "code": "confirmation_credential_required",
                "message": (
                    "Sign in, or open this page from the most recent email we "
                    "sent you, and we can send another link."
                ),
            },
        ) from error
    if user.email_confirmed_at is not None:
        return _state(
            email_confirmation.ConfirmationState(
                status_="already_confirmed",
                email=str(user.email),
                expires_at=None,
                message="Your email address is already confirmed.",
            )
        )
    last_sent = await session.scalar(
        select(func.max(EmailConfirmation.created_at)).where(EmailConfirmation.user_id == user.id)
    )
    now = datetime.now(UTC)
    if last_sent is not None and now - last_sent < RESEND_INTERVAL:
        wait = int((RESEND_INTERVAL - (now - last_sent)).total_seconds())
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={
                "code": "confirmation_recently_sent",
                "message": (
                    f"We sent one a moment ago. Try again in {wait} seconds, "
                    "and check your spam folder meanwhile."
                ),
                "retryAfterSeconds": wait,
            },
        )
    confirmation, token_ = await issue_confirmation(session, user, now=now)
    await session.commit()
    from nevo.auth.email_confirmation import school_name_of

    await send_confirmation(
        mailer(request),
        to=str(user.email),
        token=token_,
        admin_name=user.first_name,
        school_name=await school_name_of(session, user.school_id),
    )
    return _state(pending_state(confirmation))


@router.patch("/admin/email", response_model=EmailConfirmationState)
async def change_email_before_confirmation(
    payload: EmailChange,
    request: Request,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> EmailConfirmationState:
    """Correct a mistyped address, which is why this exists at all.

    Only before confirmation. Changing a confirmed address is changing who
    owns the highest-permission account in a school, and that is not a field
    edit - it is a decision with its own ticket.
    """

    user = await actor_user(session, principal)
    try:
        state = await email_confirmation.change_email(
            session, mailer(request), user=user, new_email=str(payload.email)
        )
    except email_confirmation.EmailAlreadyConfirmed as error:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "email_already_confirmed",
                "message": (
                    "This address is confirmed. Contact support to change the "
                    "address on an administrator account."
                ),
            },
        ) from error
    except email_confirmation.EmailAlreadyInUse as error:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "email_already_in_use",
                "message": "That address already belongs to a Nevo account.",
            },
        ) from error
    return _state(state)
