import secrets
from datetime import UTC, date, datetime
from decimal import Decimal
from functools import lru_cache
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator
from sqlalchemy import func, select

from nevo.api.dependencies import DatabaseSession
from nevo.api.permissions import RequireScope
from nevo.api.response_models import CamelResponse
from nevo.billing.config import BankTransferSettings
from nevo.billing.errors import (
    BillingContactExistsError,
    BillingContactNotFoundError,
    BillingError,
    BillingNotFoundError,
    BillingPaymentMethodError,
    BillingSchoolContextError,
    InvoiceAlreadyPaidError,
    InvoiceNotFoundError,
    SchoolNotFoundError,
)
from nevo.billing.service import (
    ACCESS_WINDOWS,
    PUBLISHED_RATES_NGN,
    BillingService,
    quote_per_student,
)
from nevo.db.models.account import School
from nevo.db.models.billing import BillingContact
from nevo.db.models.permission import Admin
from nevo.domain.billing.entities import (
    BankTransferDetails,
    BillingContactRecord,
    BillingContactUpdate,
    InvoicePdfRecord,
    InvoiceRecord,
    PaymentMethodRecord,
    PaymentMethodUpdate,
    PerStudentQuote,
    SubscriptionRecord,
    TransferReport,
    UpcomingCharge,
)
from nevo.domain.billing.vocabulary import (
    AccessWindow,
    InvoiceStatus,
    PaymentMethodType,
    PaymentTransactionStatus,
    PricingCurrency,
    PricingPlan,
    RateType,
)
from nevo.domain.payments.entities import CheckoutSession, PaymentOutcome
from nevo.domain.permissions.entities import PermissionSnapshot
from nevo.domain.permissions.vocabulary import PermissionScope
from nevo.intelligence.compliance_audit import render_simple_pdf
from nevo.payments.errors import (
    InvalidWebhookSignatureError,
    InvoiceNotPayableError,
    MissingBillingContactError,
    NoReusablePaymentMethodError,
    PaymentError,
    PaymentNotFoundError,
    PaymentProviderRejectedError,
    PaymentProviderUnavailableError,
    PaymentsInTestModeError,
)
from nevo.payments.service import PaymentService

router = APIRouter(prefix="/api/billing", tags=["billing"])


#: every_invoice: invoices, reminders and returned payments. attention_only:
#: overdue reminders and returned payments.
ContactReceives = Literal["every_invoice", "attention_only"]


class BillingContactResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: UUID
    email: EmailStr
    phone: str | None
    address_line1: str = Field(alias="addressLine1")
    address_line2: str | None = Field(alias="addressLine2")
    city: str
    region: str | None
    postal_code: str | None = Field(alias="postalCode")
    country: str
    name: str | None = None
    role: str | None = None
    receives: ContactReceives = "every_invoice"

    @classmethod
    def from_record(cls, record: BillingContactRecord) -> "BillingContactResponse":
        return cls(
            id=record.id,
            email=record.email,
            phone=record.phone,
            address_line1=record.address_line1,
            address_line2=record.address_line2,
            city=record.city,
            region=record.region,
            postal_code=record.postal_code,
            country=record.country,
            name=record.name,
            role=record.role,
            receives=record.receives,  # type: ignore[arg-type]
        )


class PaymentMethodResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: UUID
    method_type: PaymentMethodType = Field(alias="methodType")
    display_name: str = Field(alias="displayName")
    last_four: str = Field(alias="lastFour")
    card_brand: str | None = Field(alias="cardBrand")
    expiry_month: int | None = Field(alias="expiryMonth")
    expiry_year: int | None = Field(alias="expiryYear")
    bank_name: str | None = Field(alias="bankName")
    account_holder_name: str | None = Field(alias="accountHolderName")
    updated_at: datetime = Field(alias="updatedAt")

    @classmethod
    def from_record(cls, record: PaymentMethodRecord) -> "PaymentMethodResponse":
        return cls(
            id=record.id,
            method_type=record.method_type,
            display_name=record.display_name,
            last_four=record.last_four,
            card_brand=record.card_brand,
            expiry_month=record.expiry_month,
            expiry_year=record.expiry_year,
            bank_name=record.bank_name,
            account_holder_name=record.account_holder_name,
            updated_at=record.updated_at,
        )


class PricingResponse(BaseModel):
    """The cost sheet: head count times rate, then VAT."""

    model_config = ConfigDict(populate_by_name=True)

    pricing_model: Literal["per_student"] = Field(alias="pricingModel")
    pricing_plan: PricingPlan = Field(alias="pricingPlan")
    access_window: AccessWindow = Field(alias="accessWindow")
    student_count: int = Field(alias="studentCount")
    per_student_rate: Decimal = Field(alias="perStudentRate")
    rate_type: RateType = Field(alias="rateType")
    rate_locked_until: datetime | None = Field(alias="rateLockedUntil")
    total_before_vat: Decimal = Field(alias="totalBeforeVat")
    vat_rate: Decimal = Field(
        alias="vatRate",
        description=(
            "VAT as a percentage, not a fraction: Nigeria's 7.5% is sent as "
            '"7.50". Render it with a per-cent sign and do not multiply by '
            "100. vatAmount is totalBeforeVat multiplied by this and divided "
            "by 100, already rounded, so a client never has to compute it."
        ),
        examples=[Decimal("7.50")],
    )
    vat_amount: Decimal = Field(alias="vatAmount", examples=[Decimal("112500.00")])
    total_with_vat: Decimal = Field(alias="totalWithVat")
    currency: PricingCurrency

    @classmethod
    def from_quote(cls, quote: PerStudentQuote) -> "PricingResponse":
        return cls(
            pricingModel="per_student",
            pricingPlan=quote.pricing_plan,
            accessWindow=quote.access_window,
            studentCount=quote.student_count,
            perStudentRate=quote.per_student_rate,
            rateType=quote.rate_type,
            rateLockedUntil=quote.rate_locked_until,
            totalBeforeVat=quote.total_before_vat,
            vatRate=quote.vat_rate,
            vatAmount=quote.vat_amount,
            totalWithVat=quote.total_with_vat,
            currency=quote.currency,
        )


class BillingPlanOptionResponse(BaseModel):
    """One published plan and the commercial path for changing to it."""

    model_config = ConfigDict(populate_by_name=True)

    plan: PricingPlan
    name: str
    per_student_rate: Decimal = Field(alias="perStudentRate")
    billing_period: Literal["year", "term"] = Field(alias="billingPeriod")
    access_window: AccessWindow = Field(alias="accessWindow")
    currency: PricingCurrency = PricingCurrency.NGN
    switch_method: Literal["relationship_manager"] = Field(
        default="relationship_manager",
        alias="switchMethod",
    )
    #: The tag the plan picker shows. S33.
    label: Literal["Recommended", "Flexible"] | None = None
    #: When a change to this plan would apply. S33.
    takes_effect: str | None = Field(default=None, alias="takesEffect")
    #: True for the plan the school is on now.
    current: bool = False
    #: What this school would pay on this plan at today's headcount, broken
    #: out like an invoice. The school's own rate on its current plan, the
    #: published rate on the other. S33.
    school_cost: PricingResponse | None = Field(default=None, alias="schoolCost")


class SubscriptionResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    school_id: UUID = Field(alias="schoolId")
    school_name: str = Field(alias="schoolName")
    contract_start: datetime | None = Field(alias="contractStart")
    contract_end: datetime | None = Field(alias="contractEnd")
    renewal_banner_visible: bool = Field(alias="renewalBannerVisible")
    renewal_message: str | None = Field(alias="renewalMessage")
    billing_contact: BillingContactResponse | None = Field(alias="billingContact")
    billing_contacts: list[BillingContactResponse] = Field(alias="billingContacts")
    payment_method: PaymentMethodResponse | None = Field(alias="paymentMethod")
    pricing: PricingResponse

    @classmethod
    def from_record(cls, record: SubscriptionRecord) -> "SubscriptionResponse":
        return cls(
            school_id=record.school_id,
            school_name=record.school_name,
            contract_start=record.contract_start,
            contract_end=record.contract_end,
            renewal_banner_visible=record.renewal_banner_visible,
            renewal_message=record.renewal_message,
            billing_contact=(
                BillingContactResponse.from_record(record.billing_contact)
                if record.billing_contact
                else None
            ),
            billing_contacts=[
                BillingContactResponse.from_record(item) for item in record.billing_contacts
            ],
            payment_method=(
                PaymentMethodResponse.from_record(record.payment_method)
                if record.payment_method
                else None
            ),
            pricing=PricingResponse.from_quote(record.quote),
        )


class BankTransferDetailsResponse(BaseModel):
    """Where to send a bank transfer, so the panel stops hardcoding it."""

    model_config = ConfigDict(populate_by_name=True)

    bank_name: str = Field(alias="bankName")
    account_number: str = Field(alias="accountNumber")
    account_name: str = Field(alias="accountName")
    currency: PricingCurrency

    @classmethod
    def from_record(
        cls,
        record: BankTransferDetails,
    ) -> "BankTransferDetailsResponse":
        return cls(
            bankName=record.bank_name,
            accountNumber=record.account_number,
            accountName=record.account_name,
            currency=record.currency,
        )


class InvoiceBankTransferDetailsResponse(BankTransferDetailsResponse):
    invoice_id: UUID = Field(alias="invoiceId")
    reference: str = Field(description="Write this invoice number as the bank-transfer reference.")
    confirmation_authority: Literal["nevo_finance"] = Field(
        default="nevo_finance", alias="confirmationAuthority"
    )


class InvoiceResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: UUID
    invoice_number: str = Field(alias="invoiceNumber")
    issued_at: date = Field(alias="issuedAt")
    amount: Decimal
    status: InvoiceStatus
    due_at: date = Field(alias="dueAt")
    paid_at: datetime | None = Field(alias="paidAt")
    pdf_url: str = Field(alias="pdfUrl")
    currency: PricingCurrency
    period_label: str | None = Field(alias="periodLabel")
    student_count: int | None = Field(alias="studentCount")
    per_student_rate: Decimal | None = Field(alias="perStudentRate")
    total_before_vat: Decimal | None = Field(alias="totalBeforeVat")
    vat_amount: Decimal | None = Field(alias="vatAmount")
    vat_rate: Decimal | None = Field(
        alias="vatRate",
        default=None,
        description=(
            "The percentage this invoice's VAT was charged at, not a "
            'fraction: 7.5% is "7.50". Null on invoices issued before the '
            "rate was recorded, where the VAT line should show the amount "
            "alone rather than assume a rate."
        ),
        examples=[Decimal("7.50")],
    )
    school_name_at_issue: str | None = Field(
        default=None,
        alias="schoolNameAtIssue",
        description=(
            "S143: the school's name as this invoice was issued, as its PDF "
            "shows it. Null on invoices issued before it was recorded, whose "
            "PDF names the school as it is now."
        ),
    )
    days_overdue: int = Field(default=0, alias="daysOverdue")
    reopened_at: datetime | None = Field(
        default=None,
        alias="reopenedAt",
        description=(
            "S97: when a payment for this invoice was reversed and it reopened as unpaid."
        ),
    )
    access_until: date | None = Field(
        default=None,
        alias="accessUntil",
        description=(
            "S97: after a reversal, the last day the school keeps full access. "
            "daysOverdue counts from the later of this and dueAt."
        ),
    )
    outstanding_count: int = Field(default=0, alias="outstandingCount")
    outstanding_total: Decimal = Field(default=Decimal("0"), alias="outstandingTotal")
    overdue_panel_applies: bool = Field(default=False, alias="overduePanelApplies")

    @classmethod
    def from_record(
        cls,
        record: InvoiceRecord,
        *,
        today: date | None = None,
        outstanding_count: int = 0,
        outstanding_total: Decimal = Decimal("0"),
        overdue_panel_applies: bool = False,
    ) -> "InvoiceResponse":
        today = today or datetime.now(UTC).date()
        return cls(
            id=record.id,
            invoice_number=record.invoice_number,
            issued_at=record.issued_at,
            amount=record.amount,
            status=record.status,
            due_at=record.due_at,
            paid_at=record.paid_at,
            pdf_url=record.pdf_url,
            currency=record.currency,
            period_label=record.period_label,
            student_count=record.student_count,
            per_student_rate=record.per_student_rate,
            total_before_vat=record.total_before_vat,
            vat_amount=record.vat_amount,
            vat_rate=record.vat_rate,
            schoolNameAtIssue=record.school_name_at_issue,
            days_overdue=(
                max(0, (today - record.effective_due).days)
                if record.status != InvoiceStatus.PAID
                else 0
            ),
            reopenedAt=record.reopened_at,
            accessUntil=record.access_until,
            outstanding_count=outstanding_count,
            outstanding_total=outstanding_total,
            overdue_panel_applies=overdue_panel_applies,
        )


class UpcomingChargeResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    invoice_id: UUID | None = Field(alias="invoiceId")
    invoice_number: str | None = Field(alias="invoiceNumber")
    due_at: date | None = Field(alias="dueAt")
    amount: Decimal | None
    status: InvoiceStatus | None
    renewal_banner_visible: bool = Field(alias="renewalBannerVisible")
    renewal_message: str | None = Field(alias="renewalMessage")
    days_overdue: int = Field(alias="daysOverdue", ge=0)
    line_items: list["UpcomingChargeLineItemResponse"] = Field(
        default_factory=list, alias="lineItems"
    )

    @classmethod
    def from_record(cls, record: UpcomingCharge) -> "UpcomingChargeResponse":
        lines = []
        if record.total_before_vat is not None:
            lines.append(
                UpcomingChargeLineItemResponse(
                    description="Student subscriptions",
                    kind="subscription",
                    amount=record.total_before_vat,
                    currency=record.currency,
                    quantity=record.student_count,
                    unitAmount=record.per_student_rate,
                )
            )
        if record.vat_amount is not None:
            lines.append(
                UpcomingChargeLineItemResponse(
                    description="VAT",
                    kind="vat",
                    amount=record.vat_amount,
                    currency=record.currency,
                    percentageRate=record.vat_rate,
                )
            )
        return cls(
            invoice_id=record.invoice_id,
            invoice_number=record.invoice_number,
            due_at=record.due_at,
            amount=record.amount,
            status=record.status,
            renewal_banner_visible=record.renewal_banner_visible,
            renewal_message=record.renewal_message,
            daysOverdue=(
                max(0, (date.today() - record.due_at).days)
                if record.due_at and record.status is InvoiceStatus.OVERDUE
                else 0
            ),
            lineItems=lines,
        )


class UpcomingChargeLineItemResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    description: str
    amount: Decimal
    currency: PricingCurrency
    kind: Literal["subscription", "vat"]
    quantity: int | None = None
    unit_amount: Decimal | None = Field(default=None, alias="unitAmount")
    percentage_rate: Decimal | None = Field(
        default=None,
        alias="percentageRate",
        description="Percentage, not a fraction: 7.5 means 7.5%.",
    )


class PaymentMethodRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    method_type: PaymentMethodType = Field(alias="methodType")
    display_name: str = Field(alias="displayName", min_length=2, max_length=120)
    last_four: str = Field(alias="lastFour", pattern=r"^\d{4}$")
    processor_name: str | None = Field(
        default=None,
        alias="processorName",
        max_length=80,
    )
    # processorPaymentMethodRef is gone. It was the token, and this route was
    # a second way for one to arrive - a client could store a chargeable
    # instrument by asking. Lydia's rule of 22 November: Nevo stores no
    # reusable payment token for any customer, school or individual. A
    # request that still sends the field is ignored rather than refused, so a
    # client mid-release does not break on it.
    card_brand: str | None = Field(default=None, alias="cardBrand", max_length=80)
    expiry_month: int | None = Field(default=None, alias="expiryMonth", ge=1, le=12)
    expiry_year: int | None = Field(default=None, alias="expiryYear", ge=2026)
    bank_name: str | None = Field(default=None, alias="bankName", max_length=120)
    account_holder_name: str | None = Field(
        default=None,
        alias="accountHolderName",
        max_length=255,
    )


class BillingContactRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    email: EmailStr
    phone: str | None = Field(default=None, max_length=50)
    address_line1: str = Field(alias="addressLine1", min_length=1, max_length=255)
    address_line2: str | None = Field(default=None, alias="addressLine2", max_length=255)
    city: str = Field(min_length=1, max_length=120)
    region: str | None = Field(default=None, max_length=120)
    postal_code: str | None = Field(default=None, alias="postalCode", max_length=40)
    country: str = Field(min_length=2, max_length=120)
    #: S97. Left out, what is held stays; "" clears a name or role.
    name: str | None = Field(default=None, max_length=200)
    role: str | None = Field(default=None, max_length=120)
    receives: ContactReceives | None = None

    @field_validator("name", "role")
    @classmethod
    def tidy(cls, value: str | None) -> str | None:
        return None if value is None else " ".join(value.split())

    @field_validator("phone")
    @classmethod
    def blank_phone_to_none(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


def _percent(rate: Decimal) -> str:
    """7.50 reads as 7.5 and 10.00 as 10, the way a rate is written.

    Decimal.normalize turns 10.00 into 1E+1, which is correct and unreadable
    on an invoice.
    """

    return str(rate).rstrip("0").rstrip(".") if "." in str(rate) else str(rate)


def _invoice_working(record: InvoicePdfRecord) -> list[str]:
    """The lines that let a bursar check the total rather than trust it."""
    if record.student_count is None or record.per_student_rate is None:
        return []
    currency = record.currency.value
    # The rate the invoice was charged at, not today's. A PDF is a record of
    # what a school was billed, and a hardcoded 7.5% would silently rewrite
    # every historical invoice the day the rate changes.
    vat_line = "VAT" if record.vat_rate is None else f"VAT ({_percent(record.vat_rate)}%)"
    return [
        f"Period: {record.period_label or 'Contract period'}",
        f"Students: {record.student_count}",
        f"Rate per student: {currency} {record.per_student_rate}",
        f"Subtotal: {currency} {record.total_before_vat}",
        f"{vat_line}: {currency} {record.vat_amount}",
    ]


def get_billing_service(request: Request) -> BillingService:
    service = getattr(request.app.state, "billing_service", None)
    if not isinstance(service, BillingService):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "service_unavailable",
                "message": "Billing is temporarily unavailable.",
            },
        )
    return service


@lru_cache(maxsize=1)
def bank_transfer_settings() -> BankTransferSettings:
    return BankTransferSettings()


BillingDependency = Annotated[BillingService, Depends(get_billing_service)]
BillingScopeDependency = Annotated[
    PermissionSnapshot,
    Depends(RequireScope(PermissionScope.BILLING)),
]
DateFromQuery = Annotated[date | None, Query(alias="dateFrom")]
DateToQuery = Annotated[date | None, Query(alias="dateTo")]
InvoiceStatusQuery = Annotated[InvoiceStatus | None, Query(alias="status")]


@router.get("/invoices/{school_id}/{invoice_number}.pdf")
async def invoice_pdf(
    school_id: UUID,
    invoice_number: str,
    actor: BillingScopeDependency,
    service: BillingDependency,
) -> Response:
    if actor.school_id != school_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invoice not found")
    record = await service.invoice_pdf_record(school_id=school_id, invoice_number=invoice_number)
    if record is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invoice not found")
    content = render_simple_pdf(
        [
            "NEVO LEARNING INVOICE",
            f"Invoice: {record.invoice_number}",
            f"School: {record.school_name}",
            *record.address_lines,
            *(
                [f"Tax ID: {record.tax_identification_number}"]
                if record.tax_identification_number
                else []
            ),
            *(
                [f"Purchase order: {record.purchase_order_number}"]
                if record.purchase_order_number
                else []
            ),
            f"Issued: {record.issued_at.isoformat()}",
            f"Due: {record.due_at.isoformat()}",
            *_invoice_working(record),
            f"Total: {record.currency.value} {record.amount}",
            f"Status: {record.status.value}",
            "This document was generated from the school's billing record.",
        ]
    )
    filename = f"{record.invoice_number}.pdf".replace('"', "")
    return Response(
        content=content,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/subscription", response_model=SubscriptionResponse)
async def current_subscription(
    actor: BillingScopeDependency,
    service: BillingDependency,
) -> SubscriptionResponse:
    try:
        return SubscriptionResponse.from_record(await service.subscription(_school_id(actor)))
    except BillingError as error:
        raise public_billing_error(error) from error


#: Which tag each plan carries in the picker, and the line under it. S33.
PLAN_LABELS: dict[PricingPlan, Literal["Recommended", "Flexible"]] = {
    PricingPlan.ANNUAL: "Recommended",
    PricingPlan.PER_TERM: "Flexible",
}
TAKES_EFFECT = "Takes effect at the start of your next billing cycle."


@router.get("/plan-options", response_model=list[BillingPlanOptionResponse])
async def billing_plan_options(
    actor: BillingScopeDependency,
    service: BillingDependency,
) -> list[BillingPlanOptionResponse]:
    """Published rates and this school's cost on each; switching is confirmed
    through the relationship manager. Nothing here charges anything.

    Before activation each schoolCost is what the pay step would invoice on
    that plan: the confirmed headcount at the school's own rate (S73).
    """

    try:
        record = await service.subscription(_school_id(actor))
    except BillingError as error:
        raise public_billing_error(error) from error
    current = record.quote
    at_pay_step = record.pay_step_quotes
    options = []
    plans: tuple[tuple[PricingPlan, str, Literal["year", "term"]], ...] = (
        (PricingPlan.ANNUAL, "Annual", "year"),
        (PricingPlan.PER_TERM, "Per term", "term"),
    )
    for plan, name, period in plans:
        quote = (
            at_pay_step[plan.value]
            if at_pay_step is not None
            else current
            if plan is current.pricing_plan
            else quote_per_student(
                plan=plan, student_count=current.student_count, rate_type=RateType.STANDARD
            )
        )
        options.append(
            BillingPlanOptionResponse(
                plan=plan,
                name=name,
                perStudentRate=PUBLISHED_RATES_NGN[plan],
                billingPeriod=period,
                accessWindow=ACCESS_WINDOWS[plan],
                label=PLAN_LABELS[plan],
                takesEffect=TAKES_EFFECT,
                current=plan is current.pricing_plan,
                schoolCost=PricingResponse.from_quote(quote),
            )
        )
    return options


@router.get("/invoices", response_model=list[InvoiceResponse])
async def invoice_history(
    actor: BillingScopeDependency,
    service: BillingDependency,
    date_from: DateFromQuery = None,
    date_to: DateToQuery = None,
    status_filter: InvoiceStatusQuery = None,
) -> list[InvoiceResponse]:
    try:
        records = await service.invoices(
            school_id=_school_id(actor),
            date_from=date_from,
            date_to=date_to,
            status=status_filter,
        )
        # Deliberately unfiltered: the outstanding count, the amount owed and
        # the overdue banner describe the school's position, not the page the
        # filters happen to be showing. Filtering to paid invoices should not
        # report nothing outstanding.
        #
        # The filters have no defaults, here or on the repository, so calling
        # this with school_id alone raised TypeError - a 500 on every request
        # to the invoices page rather than on some unusual one.
        all_records = await service.invoices(
            school_id=_school_id(actor), date_from=None, date_to=None, status=None
        )
    except BillingError as error:
        raise public_billing_error(error) from error
    today = datetime.now(UTC).date()
    outstanding = [record for record in all_records if record.status != InvoiceStatus.PAID]
    outstanding_total = sum((item.amount for item in outstanding), Decimal("0"))
    overdue_panel_applies = any(item.effective_due < today for item in outstanding)
    return [
        InvoiceResponse.from_record(
            record,
            today=today,
            outstanding_count=len(outstanding),
            outstanding_total=outstanding_total,
            overdue_panel_applies=overdue_panel_applies,
        )
        for record in records
    ]


@router.get("/upcoming", response_model=UpcomingChargeResponse)
async def upcoming_charge(
    actor: BillingScopeDependency,
    service: BillingDependency,
) -> UpcomingChargeResponse:
    try:
        return UpcomingChargeResponse.from_record(await service.upcoming(_school_id(actor)))
    except BillingError as error:
        raise public_billing_error(error) from error


@router.get("/bank-transfer-details", response_model=BankTransferDetailsResponse)
async def bank_transfer_details(
    actor: BillingScopeDependency,
) -> BankTransferDetailsResponse:
    """The account a school pays into, so no client has to hardcode it.

    Served rather than embedded because a stale account number in a shipped
    bundle sends fees somewhere they cannot be recovered from, and a frontend
    deploy is the slowest way to correct one.
    """
    del actor
    return BankTransferDetailsResponse.from_record(bank_transfer_settings().details())


@router.get(
    "/invoices/{invoice_id}/bank-transfer-details",
    response_model=InvoiceBankTransferDetailsResponse,
)
async def invoice_bank_transfer_details(
    invoice_id: UUID,
    actor: BillingScopeDependency,
    service: BillingDependency,
) -> InvoiceBankTransferDetailsResponse:
    """Bank details plus the exact reference for any unpaid invoice."""
    identity = await service.invoice_identity(school_id=_school_id(actor), invoice_id=invoice_id)
    if identity is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "invoice_not_found", "message": "Invoice not found."},
        )
    details = bank_transfer_settings().details()
    return InvoiceBankTransferDetailsResponse(
        bankName=details.bank_name,
        accountNumber=details.account_number,
        accountName=details.account_name,
        currency=details.currency,
        invoiceId=identity.id,
        reference=identity.invoice_number,
    )


@router.put("/payment-method", response_model=PaymentMethodResponse)
async def update_payment_method(
    payload: PaymentMethodRequest,
    actor: BillingScopeDependency,
    service: BillingDependency,
) -> PaymentMethodResponse:
    try:
        record = await service.update_payment_method(
            school_id=_school_id(actor),
            actor_user_id=actor.user_id,
            update_data=PaymentMethodUpdate(
                method_type=payload.method_type,
                display_name=payload.display_name,
                last_four=payload.last_four,
                processor_name=payload.processor_name,
                card_brand=payload.card_brand,
                expiry_month=payload.expiry_month,
                expiry_year=payload.expiry_year,
                bank_name=payload.bank_name,
                account_holder_name=payload.account_holder_name,
            ),
        )
    except BillingError as error:
        raise public_billing_error(error) from error
    return PaymentMethodResponse.from_record(record)


@router.put("/billing-contact", response_model=BillingContactResponse)
async def update_billing_contact(
    payload: BillingContactRequest,
    actor: BillingScopeDependency,
    service: BillingDependency,
) -> BillingContactResponse:
    try:
        record = await service.update_billing_contact(
            school_id=_school_id(actor),
            actor_user_id=actor.user_id,
            update_data=_billing_contact_request_update(payload),
        )
    except BillingError as error:
        raise public_billing_error(error) from error
    return BillingContactResponse.from_record(record)


def _billing_contact_request_update(payload: BillingContactRequest) -> BillingContactUpdate:
    return BillingContactUpdate(
        email=str(payload.email),
        phone=payload.phone,
        address_line1=payload.address_line1,
        address_line2=payload.address_line2,
        city=payload.city,
        region=payload.region,
        postal_code=payload.postal_code,
        country=payload.country,
        name=payload.name,
        role=payload.role,
        receives=payload.receives,
    )


class DefaultRecipientResponse(CamelResponse):
    """Who is sent the invoices no contact is set to receive.

    The founding admin while they are active, then the senior administrator
    who has been there longest.
    """

    name: str | None
    email: str | None
    #: Whether that person is the founding admin (S203).
    founding: bool
    #: True while no billing contact receives every invoice.
    in_use: bool


@router.get("/billing-contacts/default", response_model=DefaultRecipientResponse)
async def default_billing_recipient(
    actor: BillingScopeDependency, session: DatabaseSession
) -> DefaultRecipientResponse:
    """S97: who gets the invoices when nobody on the contacts list does."""

    from nevo.billing.issuance import invoice_emails
    from nevo.learning_support.grants import fallback_school_admin

    school_id = _school_id(actor)
    admin = await fallback_school_admin(session, school_id)
    _, defaulted = await invoice_emails(session, school_id, "issued")
    return DefaultRecipientResponse(
        name=" ".join(p for p in (admin.first_name, admin.last_name) if p) or None
        if admin
        else None,
        email=admin.email if admin else None,
        founding=(
            admin is not None
            and bool(
                await session.scalar(
                    select(Admin.id).where(
                        Admin.user_id == admin.id, Admin.created_by_user_id.is_(None)
                    )
                )
            )
        ),
        in_use=defaulted,
    )


class BillingReferences(CamelResponse):
    """S97: what the school's own bursar files a payment under."""

    purchase_order_number: str | None = Field(default=None, max_length=80)
    purchase_order_valid_until: date | None = None
    tax_identification_number: str | None = Field(default=None, max_length=60)

    @field_validator("purchase_order_number", "tax_identification_number")
    @classmethod
    def tidy(cls, value: str | None) -> str | None:
        return " ".join(value.split()) or None if value else None


@router.get("/references", response_model=BillingReferences)
async def read_billing_references(
    actor: BillingScopeDependency, session: DatabaseSession
) -> BillingReferences:
    school = await session.get_one(School, _school_id(actor))
    return BillingReferences(
        purchase_order_number=school.purchase_order_number,
        purchase_order_valid_until=school.purchase_order_valid_until,
        tax_identification_number=school.tax_identification_number,
    )


@router.put("/references", response_model=BillingReferences)
async def save_billing_references(
    payload: BillingReferences, actor: BillingScopeDependency, session: DatabaseSession
) -> BillingReferences:
    """All three together: one left out is cleared."""

    school = await session.get_one(School, _school_id(actor))
    school.purchase_order_number = payload.purchase_order_number
    school.purchase_order_valid_until = payload.purchase_order_valid_until
    school.tax_identification_number = payload.tax_identification_number
    await session.commit()
    return payload


@router.get("/billing-contacts", response_model=list[BillingContactResponse])
async def list_billing_contacts(
    actor: BillingScopeDependency,
    service: BillingDependency,
) -> list[BillingContactResponse]:
    records = await service.billing_contacts(_school_id(actor))
    return [BillingContactResponse.from_record(record) for record in records]


@router.post("/billing-contacts", response_model=BillingContactResponse, status_code=201)
async def add_billing_contact(
    payload: BillingContactRequest,
    actor: BillingScopeDependency,
    service: BillingDependency,
) -> BillingContactResponse:
    try:
        record = await service.add_billing_contact(
            school_id=_school_id(actor),
            actor_user_id=actor.user_id,
            update_data=_billing_contact_request_update(payload),
        )
    except SchoolNotFoundError as error:
        raise HTTPException(404, detail={"code": error.code}) from error
    except BillingContactExistsError as error:
        raise HTTPException(409, detail={"code": error.code}) from error
    return BillingContactResponse.from_record(record)


@router.put("/billing-contacts/{contact_id}", response_model=BillingContactResponse)
async def edit_billing_contact(
    contact_id: UUID,
    payload: BillingContactRequest,
    actor: BillingScopeDependency,
    service: BillingDependency,
) -> BillingContactResponse:
    try:
        record = await service.edit_billing_contact(
            contact_id=contact_id,
            school_id=_school_id(actor),
            actor_user_id=actor.user_id,
            update_data=_billing_contact_request_update(payload),
        )
    except BillingContactNotFoundError as error:
        raise HTTPException(404, detail={"code": error.code}) from error
    except BillingContactExistsError as error:
        raise HTTPException(409, detail={"code": error.code}) from error
    return BillingContactResponse.from_record(record)


@router.put("/billing-contacts/{contact_id}/primary", response_model=BillingContactResponse)
async def set_primary_billing_contact(
    contact_id: UUID,
    actor: BillingScopeDependency,
    service: BillingDependency,
) -> BillingContactResponse:
    try:
        record = await service.set_primary_billing_contact(
            contact_id=contact_id,
            school_id=_school_id(actor),
        )
    except BillingContactNotFoundError as error:
        raise HTTPException(404, detail={"code": error.code}) from error
    return BillingContactResponse.from_record(record)


# remove_billing_contact stays inline: tests/test_billing_reminders_and_the_last_contact.py
# inspects this function's own source text (the func.count guard, the 409,
# the exact wording, and that the guard precedes the primary reassignment),
# so moving the query into billing/repositories.py would break those
# assertions without changing any behaviour. SCRUM-311.
@router.delete("/billing-contacts/{contact_id}", status_code=204)
async def remove_billing_contact(
    contact_id: UUID,
    actor: BillingScopeDependency,
    session: DatabaseSession,
) -> None:
    record = await session.scalar(
        select(BillingContact)
        .where(
            BillingContact.id == contact_id,
            BillingContact.school_id == _school_id(actor),
        )
        .with_for_update()
    )
    if record is None:
        raise HTTPException(404, detail={"code": "billing_contact_not_found"})
    # SCRUM-311. Removing the last one left the school with nobody to invoice
    # and billing_contact_id null, which is not a state anyone chose: an
    # invoice would be issued and queued to an empty recipient list, and the
    # only sign would be a zero in the email worker's count.
    remaining = await session.scalar(
        select(func.count(BillingContact.id)).where(
            BillingContact.school_id == record.school_id,
            BillingContact.id != record.id,
        )
    )
    if not remaining:
        raise HTTPException(
            409,
            detail={
                "code": "last_billing_contact",
                "message": (
                    "This is the school's only billing contact. Add another one "
                    "before removing this one, or the school cannot be invoiced."
                ),
            },
        )
    school = await session.get(School, record.school_id, with_for_update=True)
    if school.billing_contact_id == record.id:
        replacement = await session.scalar(
            select(BillingContact.id)
            .where(
                BillingContact.school_id == school.id,
                BillingContact.id != record.id,
            )
            .order_by(BillingContact.created_at, BillingContact.id)
        )
        school.billing_contact_id = replacement
        await session.flush()
    await session.delete(record)
    await session.commit()


class StartPaymentRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    invoice_id: UUID = Field(alias="invoiceId")


class CheckoutSessionResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    transaction_id: UUID = Field(alias="transactionId")
    invoice_id: UUID = Field(alias="invoiceId")
    reference: str
    authorization_url: str = Field(alias="authorizationUrl")
    amount: Decimal
    currency: PricingCurrency

    @classmethod
    def from_record(cls, record: CheckoutSession) -> "CheckoutSessionResponse":
        return cls(
            transaction_id=record.transaction_id,
            invoice_id=record.invoice_id,
            reference=record.reference,
            authorization_url=record.authorization_url,
            amount=record.amount,
            currency=record.currency,
        )


class PaymentOutcomeResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    transaction_id: UUID = Field(alias="transactionId")
    invoice_id: UUID | None = Field(alias="invoiceId")
    reference: str
    status: PaymentTransactionStatus
    invoice_paid: bool = Field(alias="invoicePaid")
    payment_method_saved: bool = Field(alias="paymentMethodSaved")
    message: str

    @classmethod
    def from_record(cls, record: PaymentOutcome) -> "PaymentOutcomeResponse":
        return cls(
            transaction_id=record.transaction_id,
            invoice_id=record.invoice_id,
            reference=record.reference,
            status=record.status,
            invoice_paid=record.invoice_paid,
            payment_method_saved=record.payment_method_saved,
            message=record.message,
        )


class WebhookAckResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    received: bool
    applied: bool


def get_payment_service(request: Request) -> PaymentService:
    service = getattr(request.app.state, "payment_service", None)
    if not isinstance(service, PaymentService) or not service.configured:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "payment_provider_unavailable",
                "message": "Card payments are not configured.",
            },
        )
    return service


PaymentDependency = Annotated[PaymentService, Depends(get_payment_service)]


def get_manual_payment_service(request: Request) -> PaymentService:
    service = getattr(request.app.state, "payment_service", None)
    if not isinstance(service, PaymentService):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "service_unavailable", "message": "Billing is unavailable."},
        )
    return service


ManualPaymentDependency = Annotated[PaymentService, Depends(get_manual_payment_service)]


@router.post("/payments/checkout", response_model=CheckoutSessionResponse)
async def start_payment(
    payload: StartPaymentRequest,
    actor: BillingScopeDependency,
    service: PaymentDependency,
) -> CheckoutSessionResponse:
    """Open a Paystack checkout for an outstanding invoice."""
    try:
        record = await service.start_invoice_payment(
            school_id=_school_id(actor),
            invoice_id=payload.invoice_id,
            actor_user_id=actor.user_id,
        )
    except PaymentError as error:
        raise public_payment_error(error) from error
    return CheckoutSessionResponse.from_record(record)


@router.post("/payments/{reference}/verify", response_model=PaymentOutcomeResponse)
async def verify_payment(
    reference: str,
    actor: BillingScopeDependency,
    service: PaymentDependency,
) -> PaymentOutcomeResponse:
    """Confirm a payment with Paystack and apply it to the invoice."""
    _school_id(actor)
    try:
        outcome = await service.verify_reference(reference)
    except PaymentError as error:
        raise public_payment_error(error) from error
    return PaymentOutcomeResponse.from_record(outcome)


class ManualTransferRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    invoice_id: UUID = Field(alias="invoiceId")
    #: The reference from the bank, used as the idempotency key so confirming
    #: the same transfer twice cannot settle an invoice twice.
    bank_reference: str = Field(alias="bankReference", min_length=3, max_length=120)


class TransferReportResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    transaction_id: UUID = Field(alias="transactionId")
    invoice_id: UUID = Field(alias="invoiceId")
    bank_reference: str = Field(alias="bankReference")
    #: returned: it was confirmed and the bank then sent the money back
    #: (S185). The same reference reported after that is a new report.
    status: Literal["awaiting_confirmation", "confirmed", "returned"] = "awaiting_confirmation"
    reported_at: datetime = Field(alias="reportedAt")
    returned_at: datetime | None = Field(default=None, alias="returnedAt")
    message: str

    @classmethod
    def from_report(cls, report: TransferReport) -> "TransferReportResponse":
        if report.returned_at is not None:
            state, message = "returned", "The bank returned this payment."
        elif report.status is PaymentTransactionStatus.SUCCESS:
            state, message = "confirmed", "Transfer confirmed."
        else:
            state = "awaiting_confirmation"
            message = "Transfer reported. Nevo finance has not confirmed it yet."
        return cls(
            transactionId=report.transaction_id,
            invoiceId=report.invoice_id,
            bankReference=report.bank_reference,
            status=state,  # type: ignore[arg-type]
            reportedAt=report.reported_at,
            returnedAt=report.returned_at,
            message=message,
        )


@router.post("/payments/transfer-report", response_model=TransferReportResponse)
async def report_manual_transfer(
    payload: ManualTransferRequest,
    actor: BillingScopeDependency,
    service: BillingDependency,
) -> TransferReportResponse:
    """Record a payer's claim without marking the invoice paid."""
    try:
        report = await service.report_manual_transfer(
            school_id=_school_id(actor),
            invoice_id=payload.invoice_id,
            bank_reference=payload.bank_reference.strip(),
            actor_user_id=actor.user_id,
        )
    except InvoiceNotFoundError as error:
        raise HTTPException(
            status_code=404,
            detail={"code": error.code, "message": error.public_message},
        ) from error
    except InvoiceAlreadyPaidError as error:
        raise HTTPException(
            status_code=409,
            detail={"code": error.code, "message": error.public_message},
        ) from error
    return TransferReportResponse.from_report(report)


@router.get("/payments/transfer-reports", response_model=list[TransferReportResponse])
async def list_transfer_reports(
    actor: BillingScopeDependency,
    service: BillingDependency,
) -> list[TransferReportResponse]:
    reports = await service.transfer_reports(_school_id(actor))
    return [TransferReportResponse.from_report(report) for report in reports]


@router.post("/payments/manual-transfer", response_model=PaymentOutcomeResponse)
async def confirm_manual_transfer(
    payload: ManualTransferRequest,
    actor: BillingScopeDependency,
    service: ManualPaymentDependency,
    billing_service: BillingDependency,
    finance_key: Annotated[str | None, Header(alias="X-Nevo-Finance-Key")] = None,
) -> PaymentOutcomeResponse:
    """Record a bank transfer this school has been confirmed as sending.

    Separate from verify, which asks Paystack about a transaction it opened.
    Money moved by bank transfer never reaches the processor, so the only
    thing that can confirm it is a person with the billing scope looking at a
    bank statement - never the payer asserting it in the UI.
    """
    expected = bank_transfer_settings().finance_confirmation_key
    if expected is None:
        raise HTTPException(
            status_code=503,
            detail={
                "code": "finance_confirmation_unavailable",
                "message": "Manual settlement confirmation is not configured.",
            },
        )
    if finance_key is None or not secrets.compare_digest(finance_key, expected.get_secret_value()):
        raise HTTPException(
            status_code=403,
            detail={
                "code": "nevo_finance_required",
                "message": "Only Nevo finance can confirm a bank transfer.",
            },
        )
    try:
        outcome = await service.confirm_manual_transfer(
            school_id=_school_id(actor),
            invoice_id=payload.invoice_id,
            bank_reference=payload.bank_reference,
            confirmed_by_user_id=actor.user_id,
        )
    except PaymentError as error:
        raise public_payment_error(error) from error
    if outcome.status is PaymentTransactionStatus.SUCCESS:
        await billing_service.confirm_transfer_report(
            school_id=_school_id(actor),
            invoice_id=payload.invoice_id,
            bank_reference=payload.bank_reference.strip(),
        )
    return PaymentOutcomeResponse.from_record(outcome)


class PaymentReversalRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    invoice_id: UUID = Field(alias="invoiceId")
    reason: str = Field(default="Bank transfer returned", max_length=500)


class PaymentReversalResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    invoice_id: UUID = Field(alias="invoiceId")
    invoice_number: str = Field(alias="invoiceNumber")
    access_until: date | None = Field(alias="accessUntil")
    already_reversed: bool = Field(alias="alreadyReversed")


@router.post("/payments/reversal", response_model=PaymentReversalResponse)
async def reverse_bank_transfer(
    payload: PaymentReversalRequest,
    actor: BillingScopeDependency,
    service: ManualPaymentDependency,
    finance_key: Annotated[str | None, Header(alias="X-Nevo-Finance-Key")] = None,
) -> PaymentReversalResponse:
    """S97: record that the bank returned a payment for this invoice.

    Nevo finance only, as confirming a transfer is: the school never reverses
    its own payment. Card refunds arrive from Paystack on their own. The
    invoice reopens as unpaid with fourteen days' access, and the billing
    contacts and Billing admins are told. Nothing reaches a child or parent.
    """
    expected = bank_transfer_settings().finance_confirmation_key
    if expected is None:
        raise HTTPException(
            status_code=503,
            detail={
                "code": "finance_confirmation_unavailable",
                "message": "Manual settlement confirmation is not configured.",
            },
        )
    if finance_key is None or not secrets.compare_digest(finance_key, expected.get_secret_value()):
        raise HTTPException(
            status_code=403,
            detail={
                "code": "nevo_finance_required",
                "message": "Only Nevo finance can record a reversed payment.",
            },
        )
    reversal = await service.reverse_bank_transfer(
        school_id=_school_id(actor), invoice_id=payload.invoice_id, reason=payload.reason
    )
    if reversal is None:
        raise HTTPException(
            status_code=404,
            detail={
                "code": "no_settled_payment",
                "message": "This invoice has no settled payment to reverse.",
            },
        )
    return PaymentReversalResponse(
        invoiceId=reversal.invoice_id,
        invoiceNumber=reversal.invoice_number,
        accessUntil=reversal.access_until,
        alreadyReversed=reversal.already_reversed,
    )


@router.post("/payments/webhook", response_model=WebhookAckResponse, include_in_schema=True)
async def paystack_webhook(
    request: Request,
    service: PaymentDependency,
) -> WebhookAckResponse:
    """Receive a Paystack callback.

    Unauthenticated by design — the caller is Paystack. Trust comes from the
    HMAC-SHA512 signature over the raw body, and every event is de-duplicated
    before it can move money.
    """
    body = await request.body()
    try:
        outcome = await service.handle_webhook(
            payload=body,
            signature=request.headers.get("x-paystack-signature"),
        )
    except InvalidWebhookSignatureError as error:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": error.code, "message": error.public_message},
        ) from error
    except PaymentError as error:
        raise public_payment_error(error) from error
    return WebhookAckResponse(received=True, applied=outcome is not None)


def public_payment_error(error: PaymentError) -> HTTPException:
    status_code = status.HTTP_400_BAD_REQUEST
    if isinstance(error, PaymentNotFoundError):
        status_code = status.HTTP_404_NOT_FOUND
    elif isinstance(error, PaymentProviderUnavailableError):
        status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    elif isinstance(error, PaymentProviderRejectedError):
        status_code = status.HTTP_502_BAD_GATEWAY
    elif isinstance(
        error, InvoiceNotPayableError | NoReusablePaymentMethodError | PaymentsInTestModeError
    ):
        status_code = status.HTTP_409_CONFLICT
    elif isinstance(error, MissingBillingContactError):
        status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
    return HTTPException(
        status_code=status_code,
        detail={"code": error.code, "message": error.public_message},
    )


def _school_id(actor: PermissionSnapshot) -> UUID:
    if actor.school_id is None:
        raise public_billing_error(BillingSchoolContextError())
    return actor.school_id


def public_billing_error(error: BillingError) -> HTTPException:
    status_code = status.HTTP_400_BAD_REQUEST
    if isinstance(error, BillingNotFoundError):
        status_code = status.HTTP_404_NOT_FOUND
    if isinstance(error, BillingSchoolContextError):
        status_code = status.HTTP_403_FORBIDDEN
    if isinstance(error, BillingPaymentMethodError):
        status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
    return HTTPException(
        status_code=status_code,
        detail={
            "code": error.code,
            "message": error.public_message,
        },
    )
