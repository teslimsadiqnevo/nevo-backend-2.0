import json
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.db.models.account import School, User
from nevo.db.models.billing import (
    BillingContact,
    Invoice,
    PaymentTransaction,
    PaymentWebhookEvent,
)
from nevo.domain.accounts.vocabulary import NotificationType, UserRole, UserStatus
from nevo.domain.billing.vocabulary import (
    InvoiceStatus,
    PaymentTransactionStatus,
    PricingCurrency,
    WebhookEventStatus,
)
from nevo.domain.payments.entities import ProviderAuthorization
from nevo.notifications.admin_recipients import admin_recipients
from nevo.notifications.dispatch import notify_each

MANUAL_PROVIDER = "manual_transfer"
#: A school's own word that it has sent a transfer (nevo.billing.repositories).
TRANSFER_REPORT_PROVIDER = "bank_transfer_report"
"""Distinguishes money confirmed by a human from money the processor saw."""

#: S97: how long a school keeps full access after a payment is reversed.
#: Lydia, 19 Dec: a reversal is usually a balance or a bank query a bursar
#: fixes in an afternoon, and cutting children off the same day punishes them
#: for something nobody at the school may know about yet.
REVERSAL_GRACE_DAYS = 14


@dataclass(frozen=True, slots=True)
class PaymentReversal:
    transaction_id: UUID
    invoice_id: UUID
    invoice_number: str
    access_until: date | None
    already_reversed: bool


@dataclass(frozen=True, slots=True)
class PayableInvoice:
    invoice_id: UUID
    school_id: UUID
    invoice_number: str
    amount: Decimal
    status: InvoiceStatus
    billing_email: str | None


@dataclass(frozen=True, slots=True)
class TransactionRecord:
    id: UUID
    school_id: UUID
    invoice_id: UUID | None
    reference: str
    status: PaymentTransactionStatus
    amount: Decimal
    amount_minor: int
    currency: PricingCurrency


@dataclass(frozen=True, slots=True)
class SavedMethod:
    authorization_code: str
    billing_email: str


class SqlAlchemyPaymentRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def payable_invoice(
        self,
        *,
        school_id: UUID,
        invoice_id: UUID,
    ) -> PayableInvoice | None:
        async with self._sessions() as session:
            row = (
                await session.execute(
                    select(Invoice, BillingContact.email)
                    .outerjoin(School, School.id == Invoice.school_id)
                    .outerjoin(BillingContact, BillingContact.id == School.billing_contact_id)
                    .where(Invoice.id == invoice_id, Invoice.school_id == school_id)
                )
            ).first()
        if row is None:
            return None
        invoice, billing_email = row
        return PayableInvoice(
            invoice_id=invoice.id,
            school_id=invoice.school_id,
            invoice_number=invoice.invoice_number,
            amount=invoice.amount,
            status=invoice.status,
            billing_email=billing_email,
        )

    async def create_transaction(
        self,
        *,
        school_id: UUID,
        invoice_id: UUID,
        reference: str,
        amount: Decimal,
        amount_minor: int,
        currency: PricingCurrency,
        initiated_by_user_id: UUID | None,
    ) -> UUID:
        transaction_id = uuid4()
        async with self._sessions.begin() as session:
            session.add(
                PaymentTransaction(
                    id=transaction_id,
                    school_id=school_id,
                    invoice_id=invoice_id,
                    reference=reference,
                    amount=amount,
                    amount_minor=amount_minor,
                    currency=currency,
                    initiated_by_user_id=initiated_by_user_id,
                    status=PaymentTransactionStatus.PENDING,
                )
            )
        return transaction_id

    async def set_authorization_url(self, transaction_id: UUID, url: str) -> None:
        async with self._sessions.begin() as session:
            record = await session.get(PaymentTransaction, transaction_id)
            if record is not None:
                record.authorization_url = url

    async def transaction_by_reference(self, reference: str) -> TransactionRecord | None:
        async with self._sessions() as session:
            record = await session.scalar(
                select(PaymentTransaction).where(PaymentTransaction.reference == reference)
            )
        if record is None:
            return None
        return TransactionRecord(
            id=record.id,
            school_id=record.school_id,
            invoice_id=record.invoice_id,
            reference=record.reference,
            status=record.status,
            amount=record.amount,
            amount_minor=record.amount_minor,
            currency=record.currency,
        )

    async def settle(
        self,
        *,
        reference: str,
        status: PaymentTransactionStatus,
        provider_reference: str | None,
        paid_at: datetime | None,
        error: str | None,
        authorization: ProviderAuthorization | None,
        customer_code: str | None,
    ) -> tuple[bool, bool]:
        """Apply a processor outcome exactly once.

        Returns ``(invoice_paid, payment_method_saved)``. Re-settling a
        transaction that already succeeded is a no-op, so a duplicated webhook
        and a manual verify cannot mark the same invoice paid twice.
        """
        async with self._sessions.begin() as session:
            record = await session.scalar(
                select(PaymentTransaction)
                .where(PaymentTransaction.reference == reference)
                .with_for_update()
            )
            if record is None or record.status is PaymentTransactionStatus.SUCCESS:
                return False, False
            record.status = status
            record.provider_reference = provider_reference or record.provider_reference
            record.last_error = error
            record.paid_at = (
                (paid_at or datetime.now(UTC))
                if status is PaymentTransactionStatus.SUCCESS
                else None
            )
            if status is not PaymentTransactionStatus.SUCCESS:
                return False, False

            invoice_paid = False
            if record.invoice_id is not None:
                invoice = await session.get(Invoice, record.invoice_id)
                if invoice is not None and invoice.status is not InvoiceStatus.PAID:
                    invoice.status = InvoiceStatus.PAID
                    invoice.paid_at = record.paid_at
                    await _activate_paid_students(session, invoice)
                    invoice_paid = True
                    await _announce_cleared(session, invoice)

            # Nothing is stored from the authorization, ever.
            #
            # This used to keep the token, the last four digits, the brand and
            # the expiry whenever Paystack returned a reusable card, which is
            # how a stored instrument came to exist at all - nobody asked for
            # one; a successful payment created it. Lydia's rule of
            # 22 November: Nevo stores no reusable payment token for any
            # customer, school or individual.
            #
            # The second element of the pair stays for the callers that read
            # it and is now always False.
            return invoice_paid, False

    # _upsert_payment_method and saved_method were here, and they are gone:
    # one wrote the token, the other read it back so a charge could be made
    # with nobody present. Neither has a caller now. Lydia's rule of
    # 22 November.

    async def reverse_payment(
        self,
        *,
        reason: str,
        reference: str | None = None,
        school_id: UUID | None = None,
        invoice_id: UUID | None = None,
    ) -> PaymentReversal | None:
        """S97: the bank returned or reversed a payment. Lydia, 19 Dec.

        Four things happen and none of them touches a child:

        - the invoice reopens as unpaid the moment we know;
        - the billing contacts are emailed and the school's Billing admins
          (S144, every admin if none holds Billing) get a payment_reversed
          notice at once;
        - access continues for fourteen days (``access_until``), after which
          the overdue rule stops new activations as for any unpaid invoice;
        - nothing reaches a child or a parent, and no screen they see changes.

        Found by the processor's reference, or for a bank transfer by its
        invoice: the latest settled payment on it. A payment already reversed
        is left alone, so a repeated callback changes nothing. None when
        there is no settled school payment to reverse.
        """

        from datetime import timedelta

        from nevo.billing.issuance import queue_billing_emails

        async with self._sessions.begin() as session:
            query = select(PaymentTransaction).where(
                PaymentTransaction.status == PaymentTransactionStatus.SUCCESS
            )
            if reference is not None:
                query = query.where(PaymentTransaction.reference == reference)
            elif invoice_id is not None and school_id is not None:
                query = query.where(
                    PaymentTransaction.invoice_id == invoice_id,
                    PaymentTransaction.school_id == school_id,
                    PaymentTransaction.reversed_at.is_(None),
                    # A school's own report is a claim, not a payment. Once
                    # confirmed it is a success row too, and a later one.
                    PaymentTransaction.provider != TRANSFER_REPORT_PROVIDER,
                ).order_by(PaymentTransaction.paid_at.desc())
            else:
                return None
            record = await session.scalar(query.limit(1).with_for_update())
            if record is None or record.invoice_id is None:
                return None
            invoice = await session.get(Invoice, record.invoice_id, with_for_update=True)
            if invoice is None:
                return None
            if record.reversed_at is not None:
                return PaymentReversal(
                    transaction_id=record.id,
                    invoice_id=invoice.id,
                    invoice_number=invoice.invoice_number,
                    access_until=invoice.access_until,
                    already_reversed=True,
                )
            now = datetime.now(UTC)
            record.reversed_at = now
            record.last_error = reason[:1000]
            if record.provider == MANUAL_PROVIDER:
                # S185: the report this payment was confirmed from says so too.
                await session.execute(
                    update(PaymentTransaction)
                    .where(
                        PaymentTransaction.school_id == record.school_id,
                        PaymentTransaction.invoice_id == record.invoice_id,
                        PaymentTransaction.provider == TRANSFER_REPORT_PROVIDER,
                        PaymentTransaction.provider_reference == record.provider_reference,
                        PaymentTransaction.status == PaymentTransactionStatus.SUCCESS,
                        PaymentTransaction.reversed_at.is_(None),
                    )
                    .values(reversed_at=now)
                )
            if invoice.status is InvoiceStatus.PAID:
                invoice.status = InvoiceStatus.PENDING
                invoice.paid_at = None
            invoice.reopened_at = now
            invoice.access_until = now.date() + timedelta(days=REVERSAL_GRACE_DAYS)
            await notify_each(
                session,
                recipients=await admin_recipients(
                    session, invoice.school_id, NotificationType.PAYMENT_REVERSED
                ),
                notification_type=NotificationType.PAYMENT_REVERSED,
                title="A payment was reversed",
                description=(
                    f"The bank returned or reversed the payment for invoice "
                    f"{invoice.invoice_number}, so it is unpaid again. The school "
                    f"keeps full access until {invoice.access_until.isoformat()}. "
                    "Children's learning is not affected."
                ),
                navigates_to="/admin/billing",
            )
            await queue_billing_emails(session, invoice=invoice, kind="reversed")
            return PaymentReversal(
                transaction_id=record.id,
                invoice_id=invoice.id,
                invoice_number=invoice.invoice_number,
                access_until=invoice.access_until,
                already_reversed=False,
            )

    async def claim_webhook_event(
        self,
        *,
        event_key: str,
        event_type: str,
        payload: dict[str, Any],
        provider: str = "paystack",
    ) -> bool:
        """Record the event; return False when it has already been seen."""
        async with self._sessions.begin() as session:
            statement = (
                insert(PaymentWebhookEvent)
                .values(
                    provider=provider,
                    event_key=event_key,
                    event_type=event_type,
                    payload=json.loads(json.dumps(payload, default=str)),
                    status=WebhookEventStatus.RECEIVED,
                )
                .on_conflict_do_nothing(constraint="uq_payment_webhook_events_provider_key")
                .returning(PaymentWebhookEvent.id)
            )
            return await session.scalar(statement) is not None

    async def finish_webhook_event(
        self,
        *,
        event_key: str,
        status: WebhookEventStatus,
        error: str | None = None,
        provider: str = "paystack",
    ) -> None:
        async with self._sessions.begin() as session:
            record = await session.scalar(
                select(PaymentWebhookEvent).where(
                    PaymentWebhookEvent.provider == provider,
                    PaymentWebhookEvent.event_key == event_key,
                )
            )
            if record is not None:
                record.status = status
                record.last_error = error
                record.processed_at = datetime.now(UTC)

    async def record_manual_settlement(
        self,
        *,
        school_id: UUID,
        invoice_id: UUID,
        reference: str,
        bank_reference: str,
        amount: Decimal,
        currency: PricingCurrency,
        confirmed_by_user_id: UUID,
        confirmed_at: datetime,
    ) -> tuple[UUID, bool]:
        """Record money that arrived outside the processor.

        Written as a transaction so a bank transfer appears in the same ledger
        as a card payment - a finance view that only sees Paystack rows would
        show a paid school as unpaid.

        Returns ``(transaction_id, invoice_paid)``. Idempotent on the bank
        reference: confirming the same transfer twice reports the original and
        does not re-settle.
        """
        async with self._sessions.begin() as session:
            existing = await session.scalar(
                select(PaymentTransaction).where(
                    PaymentTransaction.provider_reference == bank_reference,
                    PaymentTransaction.provider == MANUAL_PROVIDER,
                    # One the bank returned is finished; the same reference
                    # after it is a new payment (S185).
                    PaymentTransaction.reversed_at.is_(None),
                )
            )
            if existing is not None:
                return existing.id, False

            transaction_id = uuid4()
            session.add(
                PaymentTransaction(
                    id=transaction_id,
                    school_id=school_id,
                    invoice_id=invoice_id,
                    reference=reference,
                    provider=MANUAL_PROVIDER,
                    provider_reference=bank_reference,
                    status=PaymentTransactionStatus.SUCCESS,
                    amount=amount,
                    amount_minor=int(amount * 100),
                    currency=currency,
                    initiated_by_user_id=confirmed_by_user_id,
                    paid_at=confirmed_at,
                )
            )
            invoice = await session.get(Invoice, invoice_id)
            invoice_paid = False
            if invoice is not None and invoice.status is not InvoiceStatus.PAID:
                invoice.status = InvoiceStatus.PAID
                invoice.paid_at = confirmed_at
                await _activate_paid_students(session, invoice)
                invoice_paid = True
                # S186: a transfer is confirmed days after it was sent, with
                # nobody from the school watching the page.
                await _announce_cleared(session, invoice)
            return transaction_id, invoice_paid


async def _announce_cleared(session: AsyncSession, invoice: Invoice) -> None:
    """Tell the school its invoice is paid, by card or by bank transfer."""
    await notify_each(
        session,
        recipients=await admin_recipients(
            session, invoice.school_id, NotificationType.PAYMENT_CLEARED
        ),
        notification_type=NotificationType.PAYMENT_CLEARED,
        title="Payment received",
        description=f"Payment for invoice {invoice.invoice_number} has been confirmed.",
        navigates_to="/admin/billing",
    )


async def _activate_paid_students(session: AsyncSession, invoice: Invoice) -> None:
    if not invoice.activation_student_ids:
        return
    student_ids = [UUID(value) for value in invoice.activation_student_ids]
    await session.execute(
        update(User)
        .where(
            User.id.in_(student_ids),
            User.school_id == invoice.school_id,
            User.role == UserRole.STUDENT,
            User.status == UserStatus.INVITED,
        )
        .values(status=UserStatus.ACTIVE)
    )
