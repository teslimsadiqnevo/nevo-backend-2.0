from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from nevo.domain.billing.vocabulary import (
    AccessWindow,
    InvoiceStatus,
    PaymentMethodType,
    PaymentTransactionStatus,
    PricingCurrency,
    PricingPlan,
    RateType,
)


@dataclass(frozen=True, slots=True)
class BillingContactRecord:
    id: UUID
    email: str
    phone: str | None
    address_line1: str
    address_line2: str | None
    city: str
    region: str | None
    postal_code: str | None
    country: str
    name: str | None = None
    role: str | None = None
    receives: str = "every_invoice"


@dataclass(frozen=True, slots=True)
class PaymentMethodRecord:
    id: UUID
    method_type: PaymentMethodType
    display_name: str
    last_four: str
    card_brand: str | None
    expiry_month: int | None
    expiry_year: int | None
    bank_name: str | None
    account_holder_name: str | None
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class PerStudentQuote:
    """What a school owes, derived from its head count and its rate."""

    pricing_plan: PricingPlan
    student_count: int
    per_student_rate: Decimal
    rate_type: RateType
    rate_locked_until: datetime | None
    access_window: AccessWindow
    total_before_vat: Decimal
    vat_rate: Decimal
    vat_amount: Decimal
    total_with_vat: Decimal
    currency: PricingCurrency


@dataclass(frozen=True, slots=True)
class SubscriptionRecord:
    school_id: UUID
    school_name: str
    contract_start: datetime | None
    contract_end: datetime | None
    renewal_banner_visible: bool
    renewal_message: str | None
    billing_contact: BillingContactRecord | None
    payment_method: PaymentMethodRecord | None
    quote: PerStudentQuote
    billing_contacts: tuple[BillingContactRecord, ...] = ()
    #: Before activation: what the pay step would invoice on each plan,
    #: keyed by the plan's value (S73). None once the school is active.
    pay_step_quotes: dict[str, PerStudentQuote] | None = None


@dataclass(frozen=True, slots=True)
class BankTransferDetails:
    """Where a school sends money when it pays by transfer."""

    bank_name: str
    account_number: str
    account_name: str
    currency: PricingCurrency


@dataclass(frozen=True, slots=True)
class InvoiceRecord:
    id: UUID
    invoice_number: str
    issued_at: date
    amount: Decimal
    status: InvoiceStatus
    due_at: date
    paid_at: datetime | None
    pdf_url: str
    currency: PricingCurrency = PricingCurrency.NGN
    # How the amount was reached. Null on anything issued before per-student
    # pricing; a school cannot check a total it cannot see the working for.
    period_label: str | None = None
    student_count: int | None = None
    per_student_rate: Decimal | None = None
    total_before_vat: Decimal | None = None
    vat_amount: Decimal | None = None
    #: The percentage charged, not a fraction: 7.5% is 7.50.
    vat_rate: Decimal | None = None
    #: S143: the school's name as the invoice was issued under.
    school_name_at_issue: str | None = None
    #: S97: set when a payment was reversed and the invoice reopened.
    reopened_at: datetime | None = None
    access_until: date | None = None

    @property
    def effective_due(self) -> date:
        """The date the overdue rule counts from: the later of the due date
        and the end of a reversal's fourteen days."""

        if self.access_until is not None and self.access_until > self.due_at:
            return self.access_until
        return self.due_at


@dataclass(frozen=True, slots=True)
class UpcomingCharge:
    invoice_id: UUID | None
    invoice_number: str | None
    due_at: date | None
    amount: Decimal | None
    status: InvoiceStatus | None
    renewal_banner_visible: bool
    renewal_message: str | None
    currency: PricingCurrency = PricingCurrency.NGN
    student_count: int | None = None
    per_student_rate: Decimal | None = None
    total_before_vat: Decimal | None = None
    vat_amount: Decimal | None = None
    vat_rate: Decimal | None = None


@dataclass(frozen=True, slots=True)
class PaymentMethodUpdate:
    method_type: PaymentMethodType
    display_name: str
    last_four: str
    processor_name: str | None = None
    card_brand: str | None = None
    expiry_month: int | None = None
    expiry_year: int | None = None
    bank_name: str | None = None
    account_holder_name: str | None = None


@dataclass(frozen=True, slots=True)
class BillingContactUpdate:
    email: str
    phone: str | None
    address_line1: str
    address_line2: str | None
    city: str
    region: str | None
    postal_code: str | None
    country: str
    #: S97. None leaves what is held as it is, since an app that does not know
    #: these yet sends the rest without them; "" clears a name or role.
    name: str | None = None
    role: str | None = None
    receives: str | None = None


@dataclass(frozen=True, slots=True)
class InvoicePdfRecord:
    """Everything the invoice PDF needs, read in one pass."""

    invoice_number: str
    school_name: str
    issued_at: date
    due_at: date
    amount: Decimal
    status: InvoiceStatus
    currency: PricingCurrency
    period_label: str | None
    student_count: int | None
    per_student_rate: Decimal | None
    total_before_vat: Decimal | None
    vat_amount: Decimal | None
    vat_rate: Decimal | None
    #: Printed under the school's name (S102, AO-230). Empty when none.
    address_lines: tuple[str, ...] = ()
    #: What the school's own bursar files a payment under (S203), as the
    #: school has them now: a purchase order often follows the invoice.
    purchase_order_number: str | None = None
    tax_identification_number: str | None = None


@dataclass(frozen=True, slots=True)
class InvoiceIdentity:
    """Just enough to confirm an invoice exists and name it as a reference."""

    id: UUID
    invoice_number: str


@dataclass(frozen=True, slots=True)
class TransferReport:
    """A payer's claim to have sent a bank transfer, confirmed or not."""

    transaction_id: UUID
    invoice_id: UUID
    bank_reference: str
    status: PaymentTransactionStatus
    reported_at: datetime
    #: S185: when the bank returned the payment this report was confirmed as.
    returned_at: datetime | None = None
