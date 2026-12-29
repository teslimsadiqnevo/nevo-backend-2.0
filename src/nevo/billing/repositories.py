import hashlib
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import Select, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.billing.address import address_lines
from nevo.billing.errors import (
    BillingContactExistsError,
    BillingContactNotFoundError,
    BillingNotFoundError,
    InvoiceAlreadyPaidError,
    InvoiceNotFoundError,
    SchoolNotFoundError,
)
from nevo.billing.service import quote_per_student
from nevo.db.models.account import School, User
from nevo.db.models.billing import BillingContact, BillingPaymentMethod, Invoice, PaymentTransaction
from nevo.domain.accounts.vocabulary import UserRole, UserStatus
from nevo.domain.billing.entities import (
    BillingContactRecord,
    BillingContactUpdate,
    InvoiceIdentity,
    InvoicePdfRecord,
    InvoiceRecord,
    PaymentMethodRecord,
    PaymentMethodUpdate,
    SubscriptionRecord,
    TransferReport,
    UpcomingCharge,
)
from nevo.domain.billing.vocabulary import InvoiceStatus, PaymentTransactionStatus, RateType

#: The provider name a payer's own claim to have sent a bank transfer is
#: recorded under, before Nevo finance confirms it against a statement.
#: Distinct from payments.repositories.MANUAL_PROVIDER ("manual_transfer"),
#: which is the settled transaction a confirmation creates.
TRANSFER_REPORT_PROVIDER = "bank_transfer_report"

RENEWAL_NOTICE_DAYS = 60


class SqlAlchemyBillingRepository:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        *,
        today: Callable[[], date] | None = None,
    ) -> None:
        self._sessions = sessions
        self._today = today or (lambda: datetime.now(UTC).date())

    async def subscription(self, school_id: UUID) -> SubscriptionRecord:
        async with self._sessions() as session:
            school = await session.get(School, school_id)
            if school is None:
                raise BillingNotFoundError
            contact = await _billing_contact(session, school.billing_contact_id)
            contacts = (
                await session.scalars(
                    select(BillingContact)
                    .where(BillingContact.school_id == school_id)
                    .order_by(BillingContact.created_at, BillingContact.id)
                )
            ).all()
            payment_method = await session.scalar(
                select(BillingPaymentMethod).where(BillingPaymentMethod.school_id == school_id)
            )
            active_student_count = int(
                await session.scalar(
                    select(func.count(User.id)).where(
                        User.school_id == school_id,
                        User.role == UserRole.STUDENT,
                        User.status.in_([UserStatus.ACTIVE, UserStatus.INVITED]),
                    )
                )
                or 0
            )
            from nevo.onboarding.repositories import pay_step_quotes

            at_pay_step = await pay_step_quotes(session, school)
        visible, message = _renewal_notice(school.contract_end, self._today())
        return SubscriptionRecord(
            school_id=school.id,
            school_name=school.name,
            contract_start=school.contract_start,
            contract_end=school.contract_end,
            renewal_banner_visible=visible,
            renewal_message=message,
            billing_contact=_contact_record(contact) if contact else None,
            billing_contacts=tuple(_contact_record(item) for item in contacts),
            payment_method=(_payment_method_record(payment_method) if payment_method else None),
            quote=quote_per_student(
                plan=school.pricing_plan,
                student_count=active_student_count,
                rate_type=(
                    RateType.FOUNDING_PARTNER if school.is_founding_partner else RateType.STANDARD
                ),
                per_student_rate=school.per_student_rate,
                rate_locked_until=school.price_lock_expiry,
            ),
            pay_step_quotes=(
                {plan.value: quote for plan, quote in at_pay_step.items()} if at_pay_step else None
            ),
        )

    async def invoices(
        self,
        *,
        school_id: UUID,
        date_from: date | None,
        date_to: date | None,
        status: InvoiceStatus | None,
    ) -> tuple[InvoiceRecord, ...]:
        query: Select[tuple[Invoice]] = select(Invoice).where(Invoice.school_id == school_id)
        if date_from is not None:
            query = query.where(Invoice.issued_at >= date_from)
        if date_to is not None:
            query = query.where(Invoice.issued_at <= date_to)
        if status is not None:
            query = query.where(Invoice.status == status)
        query = query.order_by(Invoice.issued_at.desc(), Invoice.invoice_number.desc())
        async with self._sessions() as session:
            rows = (await session.scalars(query)).all()
        return tuple(_invoice_record(row) for row in rows)

    async def upcoming(self, school_id: UUID) -> UpcomingCharge:
        today = self._today()
        async with self._sessions() as session:
            school = await session.get(School, school_id)
            if school is None:
                raise BillingNotFoundError
            invoice = await session.scalar(
                select(Invoice)
                .where(
                    Invoice.school_id == school_id,
                    Invoice.status.in_([InvoiceStatus.PENDING, InvoiceStatus.OVERDUE]),
                    Invoice.due_at >= today,
                )
                .order_by(Invoice.due_at)
                .limit(1)
            )
        visible, message = _renewal_notice(school.contract_end, today)
        if invoice is None:
            return UpcomingCharge(
                invoice_id=None,
                invoice_number=None,
                due_at=None,
                amount=None,
                status=None,
                renewal_banner_visible=visible,
                renewal_message=message,
            )
        return UpcomingCharge(
            invoice_id=invoice.id,
            invoice_number=invoice.invoice_number,
            due_at=invoice.due_at,
            amount=invoice.amount,
            status=invoice.status,
            renewal_banner_visible=visible,
            renewal_message=message,
            currency=invoice.currency,
            student_count=invoice.student_count,
            per_student_rate=invoice.per_student_rate,
            total_before_vat=invoice.total_before_vat,
            vat_amount=invoice.vat_amount,
            vat_rate=invoice.vat_rate,
        )

    async def update_payment_method(
        self,
        *,
        school_id: UUID,
        actor_user_id: UUID,
        update_data: PaymentMethodUpdate,
    ) -> PaymentMethodRecord:
        async with self._sessions.begin() as session:
            record = await session.scalar(
                select(BillingPaymentMethod).where(BillingPaymentMethod.school_id == school_id)
            )
            values = {
                "method_type": update_data.method_type,
                "processor_name": update_data.processor_name,
                # Always cleared. Nothing may write a token here, and an
                # update wipes one that predates the rule. Lydia,
                # 22 November.
                "processor_payment_method_ref": None,
                "display_name": update_data.display_name,
                "last_four": update_data.last_four,
                "card_brand": update_data.card_brand,
                "expiry_month": update_data.expiry_month,
                "expiry_year": update_data.expiry_year,
                "bank_name": update_data.bank_name,
                "account_holder_name": update_data.account_holder_name,
                "updated_by_user_id": actor_user_id,
                "updated_at": datetime.now(UTC),
            }
            if record is None:
                record = BillingPaymentMethod(
                    id=uuid4(),
                    school_id=school_id,
                    **values,
                )
                session.add(record)
                await session.flush()
            else:
                await session.execute(
                    update(BillingPaymentMethod)
                    .where(BillingPaymentMethod.id == record.id)
                    .values(**values)
                )
                await session.refresh(record)
        return _payment_method_record(record)

    async def update_billing_contact(
        self,
        *,
        school_id: UUID,
        actor_user_id: UUID,
        update_data: BillingContactUpdate,
    ) -> BillingContactRecord:
        async with self._sessions.begin() as session:
            record = await session.scalar(
                select(BillingContact)
                .join(School, School.billing_contact_id == BillingContact.id)
                .where(School.id == school_id)
            )
            values = {
                "email": update_data.email,
                "phone": update_data.phone,
                "address_line1": update_data.address_line1,
                "address_line2": update_data.address_line2,
                "city": update_data.city,
                "region": update_data.region,
                "postal_code": update_data.postal_code,
                "country": update_data.country,
                **_said(update_data),
                "updated_by_user_id": actor_user_id,
                "updated_at": datetime.now(UTC),
            }
            if record is None:
                record = BillingContact(
                    id=uuid4(),
                    school_id=school_id,
                    **values,
                )
                session.add(record)
                await session.flush()
                await session.execute(
                    update(School)
                    .where(School.id == school_id)
                    .values(billing_contact_id=record.id)
                )
            else:
                await session.execute(
                    update(BillingContact).where(BillingContact.id == record.id).values(**values)
                )
                await session.refresh(record)
        return _contact_record(record)

    async def billing_contacts(self, school_id: UUID) -> tuple[BillingContactRecord, ...]:
        async with self._sessions() as session:
            records = (
                await session.scalars(
                    select(BillingContact)
                    .where(BillingContact.school_id == school_id)
                    .order_by(BillingContact.created_at, BillingContact.id)
                )
            ).all()
        return tuple(_contact_record(record) for record in records)

    async def add_billing_contact(
        self,
        *,
        school_id: UUID,
        actor_user_id: UUID,
        update_data: BillingContactUpdate,
    ) -> BillingContactRecord:
        async with self._sessions() as session:
            school = await session.get(School, school_id, with_for_update=True)
            if school is None:
                raise SchoolNotFoundError
            existing = await session.scalar(
                select(BillingContact).where(
                    BillingContact.school_id == school.id,
                    BillingContact.email == update_data.email,
                )
            )
            if existing is not None:
                raise BillingContactExistsError
            record = BillingContact(
                id=uuid4(),
                school_id=school.id,
                email=update_data.email,
                phone=update_data.phone,
                address_line1=update_data.address_line1,
                address_line2=update_data.address_line2,
                city=update_data.city,
                region=update_data.region,
                postal_code=update_data.postal_code,
                country=update_data.country,
                **_said(update_data),
                updated_by_user_id=actor_user_id,
            )
            session.add(record)
            await session.flush()
            if school.billing_contact_id is None:
                school.billing_contact_id = record.id
            try:
                await session.commit()
            except IntegrityError as error:
                await session.rollback()
                raise BillingContactExistsError from error
        return _contact_record(record)

    async def edit_billing_contact(
        self,
        *,
        contact_id: UUID,
        school_id: UUID,
        actor_user_id: UUID,
        update_data: BillingContactUpdate,
    ) -> BillingContactRecord:
        async with self._sessions() as session:
            record = await session.scalar(
                select(BillingContact)
                .where(
                    BillingContact.id == contact_id,
                    BillingContact.school_id == school_id,
                )
                .with_for_update()
            )
            if record is None:
                raise BillingContactNotFoundError
            duplicate = await session.scalar(
                select(BillingContact.id).where(
                    BillingContact.school_id == record.school_id,
                    BillingContact.email == update_data.email,
                    BillingContact.id != record.id,
                )
            )
            if duplicate is not None:
                raise BillingContactExistsError
            for field in (
                "email",
                "phone",
                "address_line1",
                "address_line2",
                "city",
                "region",
                "postal_code",
                "country",
            ):
                setattr(record, field, getattr(update_data, field))
            for field, value in _said(update_data).items():
                setattr(record, field, value)
            record.updated_by_user_id = actor_user_id
            record.updated_at = datetime.now(UTC)
            try:
                await session.commit()
            except IntegrityError as error:
                await session.rollback()
                raise BillingContactExistsError from error
        return _contact_record(record)

    async def set_primary_billing_contact(
        self,
        *,
        contact_id: UUID,
        school_id: UUID,
    ) -> BillingContactRecord:
        async with self._sessions() as session:
            record = await session.scalar(
                select(BillingContact).where(
                    BillingContact.id == contact_id,
                    BillingContact.school_id == school_id,
                )
            )
            if record is None:
                raise BillingContactNotFoundError
            school = await session.get(School, record.school_id, with_for_update=True)
            school.billing_contact_id = record.id
            await session.commit()
        return _contact_record(record)

    async def invoice_pdf_record(
        self,
        *,
        school_id: UUID,
        invoice_number: str,
    ) -> InvoicePdfRecord | None:
        async with self._sessions() as session:
            invoice = await session.scalar(
                select(Invoice).where(
                    Invoice.school_id == school_id,
                    Invoice.invoice_number == invoice_number,
                )
            )
            school = await session.get(School, school_id)
        if invoice is None or school is None:
            return None
        return InvoicePdfRecord(
            invoice_number=invoice.invoice_number,
            school_name=invoice.school_name_at_issue or school.name,
            address_lines=tuple(address_lines(invoice.billing_address_at_issue)),
            purchase_order_number=(
                school.purchase_order_number
                if school.purchase_order_valid_until is None
                or school.purchase_order_valid_until >= invoice.issued_at
                else None
            ),
            tax_identification_number=school.tax_identification_number,
            issued_at=invoice.issued_at,
            due_at=invoice.due_at,
            amount=invoice.amount,
            status=invoice.status,
            currency=invoice.currency,
            period_label=invoice.period_label,
            student_count=invoice.student_count,
            per_student_rate=invoice.per_student_rate,
            total_before_vat=invoice.total_before_vat,
            vat_amount=invoice.vat_amount,
            vat_rate=invoice.vat_rate,
        )

    async def invoice_identity(
        self,
        *,
        school_id: UUID,
        invoice_id: UUID,
    ) -> InvoiceIdentity | None:
        async with self._sessions() as session:
            invoice = await session.scalar(
                select(Invoice).where(
                    Invoice.id == invoice_id,
                    Invoice.school_id == school_id,
                )
            )
        if invoice is None:
            return None
        return InvoiceIdentity(id=invoice.id, invoice_number=invoice.invoice_number)

    async def report_manual_transfer(
        self,
        *,
        school_id: UUID,
        invoice_id: UUID,
        bank_reference: str,
        actor_user_id: UUID,
    ) -> TransferReport:
        async with self._sessions() as session:
            invoice = await session.scalar(
                select(Invoice).where(Invoice.id == invoice_id, Invoice.school_id == school_id)
            )
            if invoice is None:
                raise InvoiceNotFoundError
            if invoice.status is InvoiceStatus.PAID:
                raise InvoiceAlreadyPaidError
            earlier = list(
                await session.scalars(
                    select(PaymentTransaction).where(
                        PaymentTransaction.school_id == school_id,
                        PaymentTransaction.invoice_id == invoice.id,
                        PaymentTransaction.provider == TRANSFER_REPORT_PROVIDER,
                        PaymentTransaction.provider_reference == bank_reference,
                    )
                )
            )
            # A report whose payment came back is finished: the same bank
            # reference after it is money sent again, so a report of its own
            # (S185). Otherwise a repeat press answers with the one on file.
            existing = next((row for row in earlier if row.reversed_at is None), None)
            if existing is None:
                again = f":{len(earlier)}" if earlier else ""
                digest = hashlib.sha256(
                    f"{school_id}:{invoice.id}:{bank_reference}{again}".encode()
                ).hexdigest()[:24]
                existing = PaymentTransaction(
                    school_id=school_id,
                    invoice_id=invoice.id,
                    reference=f"transfer-report-{digest}",
                    provider=TRANSFER_REPORT_PROVIDER,
                    provider_reference=bank_reference,
                    status=PaymentTransactionStatus.PENDING,
                    amount=invoice.amount,
                    amount_minor=int(invoice.amount * 100),
                    currency=invoice.currency,
                    initiated_by_user_id=actor_user_id,
                )
                session.add(existing)
                try:
                    await session.commit()
                except IntegrityError:
                    await session.rollback()
                    existing = await session.scalar(
                        select(PaymentTransaction).where(
                            PaymentTransaction.reference == f"transfer-report-{digest}"
                        )
                    )
                    if existing is None:
                        raise
        return TransferReport(
            transaction_id=existing.id,
            invoice_id=invoice.id,
            bank_reference=bank_reference,
            status=existing.status,
            reported_at=existing.created_at,
            returned_at=existing.reversed_at,
        )

    async def transfer_reports(self, school_id: UUID) -> tuple[TransferReport, ...]:
        async with self._sessions() as session:
            rows = list(
                await session.scalars(
                    select(PaymentTransaction)
                    .where(
                        PaymentTransaction.school_id == school_id,
                        PaymentTransaction.provider == TRANSFER_REPORT_PROVIDER,
                    )
                    .order_by(PaymentTransaction.created_at.desc())
                )
            )
        return tuple(
            TransferReport(
                transaction_id=row.id,
                invoice_id=row.invoice_id,
                bank_reference=row.provider_reference or "",
                status=row.status,
                reported_at=row.created_at,
                returned_at=row.reversed_at,
            )
            for row in rows
            if row.invoice_id is not None
        )

    async def confirm_transfer_report(
        self,
        *,
        school_id: UUID,
        invoice_id: UUID,
        bank_reference: str,
    ) -> None:
        async with self._sessions() as session:
            await session.execute(
                update(PaymentTransaction)
                .where(
                    PaymentTransaction.school_id == school_id,
                    PaymentTransaction.invoice_id == invoice_id,
                    PaymentTransaction.provider == TRANSFER_REPORT_PROVIDER,
                    PaymentTransaction.provider_reference == bank_reference,
                    PaymentTransaction.status == PaymentTransactionStatus.PENDING,
                )
                .values(status=PaymentTransactionStatus.SUCCESS, paid_at=datetime.now(UTC))
            )
            await session.commit()


async def _billing_contact(
    session: AsyncSession,
    billing_contact_id: UUID | None,
) -> BillingContact | None:
    if billing_contact_id is None:
        return None
    return await session.get(BillingContact, billing_contact_id)


def _renewal_notice(
    contract_end: datetime | None,
    today: date,
) -> tuple[bool, str | None]:
    if contract_end is None:
        return False, None
    renewal_date = contract_end.date()
    if today <= renewal_date <= today + timedelta(days=RENEWAL_NOTICE_DAYS):
        return (
            True,
            f"Your current contract renews on {renewal_date.isoformat()}.",
        )
    return False, None


def _contact_record(record: BillingContact) -> BillingContactRecord:
    return BillingContactRecord(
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
        receives=record.receives,
    )


def _said(update_data: BillingContactUpdate) -> dict[str, str | None]:
    """The name, role and receives an update gave; blank clears a name or role."""

    given = {
        "name": update_data.name,
        "role": update_data.role,
        "receives": update_data.receives,
    }
    return {field: value or None for field, value in given.items() if value is not None}


def _payment_method_record(record: BillingPaymentMethod) -> PaymentMethodRecord:
    return PaymentMethodRecord(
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


def _invoice_record(record: Invoice) -> InvoiceRecord:
    return InvoiceRecord(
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
        school_name_at_issue=record.school_name_at_issue,
        reopened_at=record.reopened_at,
        access_until=record.access_until,
    )


def invoice_pdf_url(
    *,
    school_id: UUID,
    invoice_number: str,
) -> str:
    """Stable storage path used when invoice issue jobs create PDFs."""

    return f"/api/billing/invoices/{school_id}/{invoice_number}.pdf"
