"""The refusals each /me route can answer with, for the OpenAPI (ME-K3, ME-K5).

The app's contract check reads the schema, so a refusal that is only raised
in code is invisible to it. Each route names its refusals here, with the code
in ``detail.code`` and the fields that ride beside it. FastAPI puts the
error body under ``detail``; these models describe that object.

Documentation only: nothing here changes what a route sends.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from nevo.api.response_models import CamelResponse


class Refusal(CamelResponse):
    code: str
    message: str | None = None


class RefusalBody(CamelResponse):
    detail: Refusal


class RetryRefusal(CamelResponse):
    code: Literal["too_many_attempts"]
    retry_at: datetime
    message: str | None = None


class RetryRefusalBody(CamelResponse):
    detail: RetryRefusal


class PaymentPending(CamelResponse):
    code: Literal["payment_pending"]
    #: The checkout still waiting on the bank. Poll GET /me/checkout/{reference}.
    reference: str


class PaymentAbandoned(CamelResponse):
    """Final (ME-K5): a checkout left without paying is offered back first."""

    code: Literal["payment_abandoned"]
    reference: str
    #: Paystack's page for that checkout, to finish it. Send payAgain: true to
    #: start a new one instead.
    payment_url: str


class CheckoutConflictBody(CamelResponse):
    detail: PaymentPending | PaymentAbandoned | Refusal


class UploadTier(CamelResponse):
    tier: str
    lessons_per_month: int
    price_naira: int | None = None


class UploadUsage(CamelResponse):
    used: int
    allowance: int
    #: Null while a refused renewal is still being tried.
    resets_at: datetime | None
    tier: str


class ConfirmingTier(CamelResponse):
    tier: str


class UploadRefusal(CamelResponse):
    """Why a /me upload was refused, and what to offer instead.

    Final (ME-K5). offer says which screen: guardian_consent (with
    guardianContact once a guardian is named), upgrade (with upgradeTo),
    contact (already on the top tier), or payment_confirming (with
    paymentConfirming: a month is paid for and still confirming, so nothing
    is offered to buy).
    """

    code: Literal["upload_consent_required", "upload_allowance_exhausted"]
    offer: Literal["guardian_consent", "upgrade", "contact", "payment_confirming"]
    guardian_contact: str | None = None
    payment_confirming: ConfirmingTier | None = None
    upgrade_to: UploadTier | None = None
    usage: UploadUsage | None = None


class UploadRefusalBody(CamelResponse):
    detail: UploadRefusal


Responses = dict[int | str, dict[str, Any]]


def refusal(description: str, model: type[CamelResponse] = RefusalBody) -> dict[str, Any]:
    return {"description": description, "model": model}


def codes(*names: str) -> str:
    return " or ".join(names)


NOT_FOUND: Responses = {404: {"description": "Not Found: the route is switched off, or not yours."}}
STUDENT_REQUIRED: Responses = {403: refusal(codes("student_required"))}

CHECKOUT: Responses = {
    403: refusal(codes("email_unverified", "synthetic_account_live_payments")),
    409: refusal(
        codes("payment_pending", "payment_abandoned", "upload_consent_required"),
        CheckoutConflictBody,
    ),
    422: refusal(codes("tier_not_for_sale") + ", or a request that does not validate."),
    502: refusal("The payment provider refused the checkout; detail.code is its error code."),
    503: refusal(codes("payment_provider_unavailable")),
    **NOT_FOUND,
}

UPLOAD: Responses = {
    403: refusal(
        "/me only: " + codes("upload_consent_required", "upload_allowance_exhausted"),
        UploadRefusalBody,
    ),
}

GUARDIAN_INVITE: Responses = {
    409: refusal(
        codes(
            "consent_not_required",
            "consent_already_granted",
            "guardian_not_nominated",
            "consent_withdrawn",
        )
    ),
    422: refusal(codes("guardian_contact_is_learner", "synthetic_contact_not_reserved")),
    429: refusal(codes("too_many_attempts") + "; Retry-After is set.", RetryRefusalBody),
    **STUDENT_REQUIRED,
}

GUARDIAN_LINK: Responses = {
    404: refusal(codes("guardian_link_invalid")),
    410: refusal(codes("guardian_link_replaced") + ": a newer link was sent."),
}

VERIFY_EMAIL: Responses = {
    400: refusal(codes("verification_code_invalid")),
    429: refusal(codes("too_many_attempts") + "; Retry-After is set.", RetryRefusalBody),
    **NOT_FOUND,
}

REGISTER: Responses = {
    422: {
        "description": "A field does not validate. A date of birth is refused with type "
        "date_of_birth_in_future or date_of_birth_implausible."
    },
    **NOT_FOUND,
}

OWN_LESSON: Responses = {404: refusal(codes("lesson_not_found"))}
PREDICTION_OUTCOME: Responses = {404: refusal(codes("lesson_not_found", "no_prediction"))}
