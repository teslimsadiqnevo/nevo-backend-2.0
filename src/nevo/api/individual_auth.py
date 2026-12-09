"""Identity for an individual (/me) account: register, verify, who am I.

/me, Phase 1. A school identity is a school code, a Student ID and a PIN. An
individual identity is an email address, unique on its own, a password and
an ordinary emailed code. No school code is involved at any point.

Sign-in is the existing email-and-password route (POST /api/v1/auth/login or
/login/password); it returns the session shape the PIN route returns, so the
session layer is untouched. Password reset is the existing
/auth/password-reset/request and /complete pair, which already resolves an
account by address alone.

Registration, verification and resend are closed while
ME_REGISTRATION_ENABLED is off (the default): they answer 404 as if absent.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response, status
from pydantic import BaseModel, EmailStr, Field, field_validator
from pydantic_core import PydanticCustomError

from nevo.api import me_responses
from nevo.api.account_scope import AccountType
from nevo.api.auth import (
    AuthServiceDependency,
    PrincipalDependency,
    SessionResponse,
    client_ip,
    public_auth_error,
)
from nevo.api.casing import CAMEL_CONFIG
from nevo.api.dependencies import DatabaseSession
from nevo.api.product_auth import credential_hasher
from nevo.api.response_models import CamelResponse
from nevo.auth import individual
from nevo.auth.errors import AuthError
from nevo.db.models.account import User
from nevo.domain.accounts.age_bands import age_on

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])

CODE_DIGITS = individual.CODE_DIGITS


# --------------------------------------------------------------------------
# Wire shapes


class RegisterRequest(BaseModel):
    model_config = CAMEL_CONFIG

    first_name: Annotated[str, Field(min_length=1, max_length=100)]
    last_name: Annotated[str, Field(min_length=1, max_length=100)] | None = None
    email: EmailStr
    password: Annotated[str, Field(min_length=8, max_length=1024)]
    date_of_birth: date
    #: Must be true. Lydia's ruling D: an adult's acceptance of the terms at
    #: sign-up is their own agreement to how Nevo prepares their lessons,
    #: material leaving Nigeria included, so it is recorded, not assumed.
    accept_terms: Literal[True]

    @field_validator("first_name", "last_name")
    @classmethod
    def _strip(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            raise ValueError("must not be blank")
        return stripped

    @field_validator("date_of_birth")
    @classmethod
    def _plausible(cls, value: date) -> date:
        # Each refusal has its own type in the 422, so the sign-up screen
        # tells them apart by code, not by the message's words (ME-K23).
        today = datetime.now(UTC).date()
        if value >= today:
            raise PydanticCustomError("date_of_birth_in_future", "must be in the past")
        if (age_on(value, today) or 0) > 120:
            raise PydanticCustomError("date_of_birth_implausible", "is not plausible")
        return value


class VerifyRequest(BaseModel):
    model_config = CAMEL_CONFIG

    email: EmailStr
    code: Annotated[str, Field(min_length=CODE_DIGITS, max_length=CODE_DIGITS, pattern=r"^\d+$")]


class VerificationResendRequest(BaseModel):
    model_config = CAMEL_CONFIG

    email: EmailStr


class CodeSent(CamelResponse):
    status: Literal["accepted"] = "accepted"
    #: How long the code screen counts down before Resend is offered again
    #: (ME-K9). The same number for every address, known or not, held or
    #: not, so it says nothing about which addresses are registered; a press
    #: during a hold is answered with the same countdown and sends nothing.
    resend_after_seconds: int = int(individual.RESEND_INTERVAL.total_seconds())


class ConsentState(CamelResponse):
    """Whether this account needs a guardian's consent, and where it stands.

    ``required`` is false for an adult. For an under-18 it is outstanding,
    dormant after fourteen days unanswered, or granted once a guardian has
    consented (nevo.consent.guardian). GET /me/consent carries the detail.
    """

    required: bool
    state: Literal["not_required", "outstanding", "granted", "dormant"]


class WhoAmI(CamelResponse):
    """GET /auth/me. Absent rather than empty: school fields are omitted for
    an individual account, and ``consent`` is omitted for a school account,
    whose consent is held through the school."""

    user_id: UUID
    account_type: Literal["school", "individual"]
    role: str
    email: str | None = None
    email_verified: bool
    first_name: str | None = None
    last_name: str | None = None
    school_id: UUID | None = None
    consent: ConsentState | None = None


# --------------------------------------------------------------------------
# Helpers


def _closed_unless_enabled() -> None:
    from nevo.core.config import get_settings

    if not get_settings().me_registration_enabled:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")


def _too_many(retry_at: datetime) -> HTTPException:
    seconds = max(1, int((retry_at - datetime.now(UTC)).total_seconds()) + 1)
    return HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail={
            "code": "too_many_attempts",
            "message": "Too many attempts. Please wait before trying again.",
            "retryAt": retry_at.isoformat(),
        },
        headers={"Retry-After": str(seconds)},
    )


# --------------------------------------------------------------------------
# Routes


@router.post(
    "/register",
    response_model=CodeSent,
    status_code=status.HTTP_202_ACCEPTED,
    responses=me_responses.REGISTER,
)
async def register(
    payload: RegisterRequest,
    request: Request,
    session: DatabaseSession,
) -> CodeSent:
    """Create an unverified individual account and email it a code."""

    _closed_unless_enabled()
    password_hash = await credential_hasher().hash_password_async(payload.password)
    await individual.register(
        session,
        request,
        first_name=payload.first_name,
        last_name=payload.last_name,
        email=str(payload.email),
        password_hash=password_hash,
        date_of_birth=payload.date_of_birth,
    )
    return CodeSent()


@router.post("/verify-email", response_model=SessionResponse, responses=me_responses.VERIFY_EMAIL)
async def verify_individual_email(
    payload: VerifyRequest,
    request: Request,
    response: Response,
    session: DatabaseSession,
    auth_service: AuthServiceDependency,
) -> SessionResponse:
    """Exchange the emailed code for a verified account and a session."""

    _closed_unless_enabled()
    try:
        user = await individual.verify_email(
            session, email=str(payload.email), code=payload.code, ip=client_ip(request)
        )
    except individual.TooManyAttempts as error:
        raise _too_many(error.retry_at) from error
    except individual.VerificationCodeInvalid as error:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "verification_code_invalid",
                "message": "That code is not right or has run out. Ask for a new one.",
            },
        ) from error

    try:
        issued = await auth_service.issue_for_provisioned_user(user.id)
    except AuthError as error:
        raise public_auth_error(error) from error
    response.headers["Cache-Control"] = "no-store"
    return SessionResponse.from_issued(issued)


@router.post(
    "/verify-email/resend",
    response_model=CodeSent,
    status_code=status.HTTP_202_ACCEPTED,
    responses=me_responses.NOT_FOUND,
)
async def resend_verification(
    payload: VerificationResendRequest,
    request: Request,
    session: DatabaseSession,
) -> CodeSent:
    """Send a fresh code.

    Always 202: for an unknown address, an already-verified one, and one the
    mail limiter is holding. A 429 only for known addresses would say which
    addresses are registered; the app counts down resendAfterSeconds instead.
    """

    _closed_unless_enabled()
    await individual.resend_verification(session, request, email=str(payload.email))
    return CodeSent()


@router.get("/me", response_model=WhoAmI, response_model_exclude_none=True)
async def who_am_i(principal: PrincipalDependency, session: DatabaseSession) -> WhoAmI:
    """Who am I, which kind of account, and whether the address is proven."""

    user = await session.get(User, principal.user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")
    is_individual = user.account_type == AccountType.INDIVIDUAL.value
    consent = None
    if is_individual:
        state = await individual.consent_state(session, user)
        consent = ConsentState(required=state.required, state=state.state)
    return WhoAmI(
        user_id=user.id,
        account_type="individual" if is_individual else "school",
        role=user.role.value,
        email=user.email,
        email_verified=user.email_confirmed_at is not None,
        first_name=user.first_name,
        last_name=user.last_name,
        school_id=None if is_individual else user.school_id,
        consent=consent,
    )
