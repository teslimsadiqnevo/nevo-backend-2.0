import logging
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.billing.address import address_at_issue
from nevo.billing.service import quote_per_student
from nevo.db.models.account import School, User
from nevo.db.models.billing import BillingContact, BillingEmailDelivery, Contract, Invoice
from nevo.db.models.consent import ParentLink
from nevo.domain.accounts.vocabulary import NotificationType, UserRole, UserStatus
from nevo.domain.billing.entities import PerStudentQuote
from nevo.domain.billing.vocabulary import (
    ContractStatus,
    InvoiceStatus,
    PricingCurrency,
    PricingPlan,
    RateType,
)
from nevo.notifications.dispatch import notify_each

logger = logging.getLogger(__name__)

PAYMENT_TERM_DAYS = 30
DAYS_PER_CONTRACT_YEAR = 365
MAX_CONTRACT_YEARS = 6
"""The contracts table constrains current_year_index to 1..6."""

TERMS_PER_YEAR = 3
"""Nigerian schools run three terms, so a per-term contract bills three times."""

TERM_DATES_KEY = "term_start_dates"
"""Where a school's own term start dates live in ``academic_config``."""


@dataclass(frozen=True, slots=True)
class BillingPeriod:
    """One thing to invoice for: a contract year, or a term within one."""

    number: str
    label: str
    starts_on: date


@dataclass(frozen=True, slots=True)
class IssuanceResult:
    considered: int
    issued: int

    def summary(self) -> str:
        return f"issued {self.issued} invoices from {self.considered} active contracts"


class InvoiceIssuanceService:
    """Raises each school's invoices as their billing periods come due.

    Prices per student off the school's own rate and live head count, in
    naira. An invoice is issued at most once per period: the deterministic
    invoice number doubles as the idempotency key, so re-running the sweep
    cannot bill a school twice.
    """

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        *,
        billed_currency: PricingCurrency = PricingCurrency.NGN,
    ) -> None:
        self._sessions = sessions
        self._billed_currency = billed_currency

    async def issue_due_invoices(self, *, today: date | None = None) -> IssuanceResult:
        issue_date = today or datetime.now(UTC).date()
        issued = 0
        async with self._sessions.begin() as session:
            rows = (
                await session.execute(
                    select(Contract, School)
                    .join(School, School.id == Contract.school_id)
                    # A seeded school is never invoiced (nevo.synthetic).
                    .where(Contract.status == ContractStatus.ACTIVE, School.synthetic.is_(False))
                )
            ).all()

            for contract, school in rows:
                billed_ids, activation_ids = await self._billable_students(session, school.id)
                term_starts = self._configured_terms(school)
                # Catch up year by year: a sweep that has not run in a while
                # still bills every period it missed, in order.
                for _ in range(MAX_CONTRACT_YEARS):
                    outstanding = 0
                    for period in self.periods_for(
                        plan=school.pricing_plan,
                        school_code=school.school_code,
                        contract_start=contract.start_date,
                        year_index=contract.current_year_index,
                        term_start_dates=term_starts,
                    ):
                        already_issued = await session.scalar(
                            select(Invoice.id).where(Invoice.invoice_number == period.number)
                        )
                        if already_issued is not None:
                            continue
                        if period.starts_on > issue_date:
                            outstanding += 1
                            continue
                        quote = quote_per_student(
                            plan=school.pricing_plan,
                            student_count=len(billed_ids),
                            rate_type=(
                                RateType.FOUNDING_PARTNER
                                if contract.is_founding_partner or school.is_founding_partner
                                else RateType.STANDARD
                            ),
                            per_student_rate=school.per_student_rate,
                            rate_locked_until=school.price_lock_expiry,
                            currency=self._billed_currency,
                        )
                        await self._raise(
                            session,
                            school=school,
                            number=period.number,
                            label=period.label,
                            quote=quote,
                            issue_date=issue_date,
                            billed_ids=billed_ids,
                            activation_ids=activation_ids,
                        )
                        issued += 1
                    if outstanding or not self._advance_contract_year(contract, issue_date):
                        break
        return IssuanceResult(considered=len(rows), issued=issued)

    async def issue_addition_invoices(self, *, today: date | None = None) -> IssuanceResult:
        """Bill the children a school has added since its last period invoice.

        Lydia, 28 December: the full cost for that student, no pro rata. The
        period invoice is never changed. The children added are one new
        invoice, once a day, from the day after they were added, so a child
        entered by mistake and removed the same day is not billed.

        A child leaves no gap to fill: somebody joining after another has
        left is still an addition, and pays in full.
        """

        issue_date = today or datetime.now(UTC).date()
        day_start = datetime.combine(issue_date, datetime.min.time(), tzinfo=UTC)
        issued = 0
        async with self._sessions.begin() as session:
            schools = list(await session.scalars(select(School).where(School.synthetic.is_(False))))
            for school in schools:
                base = await session.scalar(
                    select(Invoice)
                    .where(
                        Invoice.school_id == school.id,
                        Invoice.adds_to_invoice_id.is_(None),
                        # Past a year the period itself is over, and what is
                        # owed is a renewal and not an addition.
                        Invoice.issued_at > issue_date - timedelta(days=DAYS_PER_CONTRACT_YEAR),
                    )
                    .order_by(Invoice.issued_at.desc(), Invoice.created_at.desc())
                    .limit(1)
                    .with_for_update()
                )
                if base is None or base.billed_student_ids is None:
                    continue
                earlier = list(
                    await session.scalars(
                        select(Invoice).where(Invoice.adds_to_invoice_id == base.id)
                    )
                )
                paid_for = {
                    student
                    for item in [base, *earlier]
                    for student in item.billed_student_ids or []
                }
                roster, invited = await self._billable_students(
                    session, school.id, added_before=day_start
                )
                added = [student for student in roster if student not in paid_for]
                if not added:
                    continue
                founding = school.is_founding_partner or bool(
                    await session.scalar(
                        select(Contract.contract_id).where(
                            Contract.school_id == school.id,
                            Contract.status == ContractStatus.ACTIVE,
                            Contract.is_founding_partner.is_(True),
                        )
                    )
                )
                quote = quote_per_student(
                    plan=school.pricing_plan,
                    student_count=len(added),
                    rate_type=RateType.FOUNDING_PARTNER if founding else RateType.STANDARD,
                    per_student_rate=school.per_student_rate,
                    rate_locked_until=school.price_lock_expiry,
                    currency=self._billed_currency,
                )
                number = f"{base.invoice_number}-A{len(earlier) + 1}"
                await self._raise(
                    session,
                    school=school,
                    number=number,
                    label=f"{base.period_label or base.invoice_number}, students added"[:80],
                    quote=quote,
                    issue_date=issue_date,
                    billed_ids=added,
                    activation_ids=[student for student in invited if student in set(added)],
                    adds_to=base.id,
                )
                issued += 1
        return IssuanceResult(considered=len(schools), issued=issued)

    async def _raise(
        self,
        session: AsyncSession,
        *,
        school: School,
        number: str,
        label: str,
        quote: PerStudentQuote,
        issue_date: date,
        billed_ids: list[str],
        activation_ids: list[str],
        adds_to: UUID | None = None,
    ) -> None:
        """Write one invoice, email it, and tell whoever handles the money."""

        due_on = issue_date + timedelta(days=PAYMENT_TERM_DAYS)
        invoice = Invoice(
            invoice_number=number,
            school_id=school.id,
            issued_at=issue_date,
            amount=quote.total_with_vat,
            currency=quote.currency,
            student_count=quote.student_count,
            activation_student_ids=activation_ids,
            billed_student_ids=billed_ids,
            adds_to_invoice_id=adds_to,
            per_student_rate=quote.per_student_rate,
            total_before_vat=quote.total_before_vat,
            vat_amount=quote.vat_amount,
            vat_rate=quote.vat_rate,
            period_label=label,
            status=InvoiceStatus.PENDING,
            due_at=due_on,
            pdf_url=f"/api/billing/invoices/{school.id}/{number}.pdf",
            school_name_at_issue=school.name,
            billing_address_at_issue=await address_at_issue(session, school.billing_contact_id),
        )
        session.add(invoice)
        await session.flush()
        await queue_billing_emails(session, invoice=invoice, kind="issued")
        # An invoice nobody is told about is an invoice nobody pays.
        # invoice_issued had a category and a preference switch and was never
        # once raised.
        await _notify_billing_contacts(
            session,
            school=school,
            number=number,
            label=label,
            amount=quote.total_with_vat,
            currency=quote.currency,
            due_on=due_on,
        )

    @classmethod
    def _advance_contract_year(cls, contract: Contract, issue_date: date) -> bool:
        """Move to the next contract year once this one is fully invoiced.

        Nothing moved this index before, so a contract stopped being billed
        after its first year. Returns whether it moved.
        """
        next_index = contract.current_year_index + 1
        if next_index > MAX_CONTRACT_YEARS:
            return False
        next_start = cls._period_start(contract.start_date, next_index)
        if next_start > issue_date or next_start > contract.end_date:
            return False
        contract.current_year_index = next_index
        return True

    @staticmethod
    async def _billable_students(
        session: AsyncSession, school_id: UUID, *, added_before: datetime | None = None
    ) -> tuple[list[str], list[str]]:
        """The children a school pays for this period, and which to activate.

        The roster, whether or not consent has come back: the school is the
        only party who can chase a parent, and a lower bill for an
        outstanding consent would be a reason not to.

        SCRUM-309 is the one exception. A child with no parent address has
        nothing to send, so no consent request exists and no removal
        countdown has started - they would sit on the roster being billed
        with nothing counting down, which is the indefinite billing that
        countdown exists to prevent, arriving by another door. They enter
        the count on the day an address is added and the request goes out.
        That is not the school being let off; it is a child nobody can act
        on yet, and the screen listing them stays so somebody adds it.
        """

        rows = (
            await session.execute(
                select(User.id, User.status).where(
                    User.school_id == school_id,
                    User.role == UserRole.STUDENT,
                    User.status.in_([UserStatus.ACTIVE, UserStatus.INVITED]),
                    *([User.created_at < added_before] if added_before else []),
                    select(ParentLink.id)
                    .where(
                        ParentLink.student_id == User.id,
                        ParentLink.parent_contact != "",
                    )
                    .exists(),
                )
            )
        ).all()
        return (
            [str(user_id) for user_id, _ in rows],
            [str(user_id) for user_id, state in rows if state == UserStatus.INVITED],
        )

    @classmethod
    def periods_for(
        cls,
        *,
        plan: PricingPlan,
        school_code: str,
        contract_start: date,
        year_index: int,
        term_start_dates: tuple[date, ...] = (),
    ) -> tuple[BillingPeriod, ...]:
        """The periods of one contract year that this school pays for."""
        year_start = cls._period_start(contract_start, year_index)
        if plan is PricingPlan.ANNUAL:
            return (
                BillingPeriod(
                    number=cls._invoice_number(school_code, year_index),
                    label=f"Year {year_index}",
                    starts_on=year_start,
                ),
            )
        starts = cls._term_starts(year_start, term_start_dates)
        return tuple(
            BillingPeriod(
                number=cls._invoice_number(school_code, year_index, term=term_index),
                label=f"Year {year_index} Term {term_index}",
                starts_on=starts[term_index - 1],
            )
            for term_index in range(1, TERMS_PER_YEAR + 1)
        )

    @classmethod
    def _term_starts(
        cls,
        year_start: date,
        term_start_dates: tuple[date, ...],
    ) -> tuple[date, ...]:
        """Prefer the school's own term dates; divide the year if it has none.

        A school that has not configured its calendar still has to be billed,
        and an evenly divided year is at least predictable. The fallback is
        logged so it is visible rather than silently assumed.
        """
        if len(term_start_dates) == TERMS_PER_YEAR:
            return term_start_dates
        if term_start_dates:
            logger.warning(
                "School term dates ignored: expected %s, got %s",
                TERMS_PER_YEAR,
                len(term_start_dates),
            )
        span = DAYS_PER_CONTRACT_YEAR // TERMS_PER_YEAR
        return tuple(year_start + timedelta(days=span * index) for index in range(TERMS_PER_YEAR))

    @staticmethod
    def _configured_terms(school: School) -> tuple[date, ...]:
        raw = school.academic_config.get(TERM_DATES_KEY)
        if not isinstance(raw, list):
            return ()
        parsed: list[date] = []
        for item in raw:
            try:
                parsed.append(date.fromisoformat(str(item)))
            except ValueError:
                logger.warning(
                    "School %s has an unreadable term start date: %r",
                    school.id,
                    item,
                )
                return ()
        return tuple(sorted(parsed))

    @staticmethod
    def _period_start(start_date: date, year_index: int) -> date:
        """The date the given contract year begins."""
        return start_date + timedelta(days=DAYS_PER_CONTRACT_YEAR * (year_index - 1))

    @staticmethod
    def _invoice_number(school_code: str, year_index: int, *, term: int | None = None) -> str:
        slug = "".join(char for char in school_code.upper() if char.isalnum())[:20]
        if term is None:
            return f"NEVO-{slug}-Y{year_index}"
        return f"NEVO-{slug}-Y{year_index}T{term}"


async def _notify_billing_contacts(
    session: AsyncSession,
    *,
    school: School,
    number: str,
    label: str,
    amount: Decimal,
    currency: PricingCurrency,
    due_on: date,
) -> None:
    """Tell whoever handles this school's money that a bill exists."""

    from nevo.notifications.admin_recipients import admin_recipients

    admins = await admin_recipients(session, school.id, NotificationType.INVOICE_ISSUED)
    if not admins:
        logger.warning("Invoice %s raised for %s with no active admin to tell", number, school.id)
        return
    await notify_each(
        session,
        recipients=admins,
        notification_type=NotificationType.INVOICE_ISSUED,
        title=f"Invoice {number} is ready",
        description=(f"{label}: {currency.value} {amount:,.2f}, due {due_on.isoformat()}."),
        navigates_to="/admin/billing",
    )


#: The messages somebody set to attention_only is not sent: the invoice itself,
#: and the reminders before it is late.
ROUTINE_KINDS = frozenset({"issued", "reminder_7d", "reminder_due"})


async def invoice_emails(
    session: AsyncSession, school_id: UUID, kind: str
) -> tuple[set[str], bool]:
    """Who is emailed this kind of message, and whether that is the default.

    The contacts set to receive it. With none, the founding admin (S97): an
    invoice always goes to somebody.
    """

    from nevo.learning_support.grants import fallback_school_admin

    query = select(BillingContact.email).where(BillingContact.school_id == school_id)
    if kind in ROUTINE_KINDS:
        query = query.where(BillingContact.receives == "every_invoice")
    emails = set(await session.scalars(query))
    if emails:
        return emails, False
    admin = await fallback_school_admin(session, school_id)
    return ({admin.email} if admin and admin.email else set()), True


async def queue_billing_emails(session: AsyncSession, *, invoice: Invoice, kind: str) -> int:
    """Queue each invoice message once per listed address and milestone.

    Every contact the school has listed, not only the primary one. The
    primary is who checkout is attributed to; being able to read the bill is
    a different question, and naming several people is the point of the
    screen.
    """

    emails, _ = await invoice_emails(session, invoice.school_id, kind)
    if not emails:
        # No contact and no active admin with an address either, so the
        # invoice reaches nobody by email. Said out loud because the
        # alternative is an unpaid invoice nobody was ever sent.
        logger.warning(
            "Invoice %s for school %s has no billing contact to email",
            invoice.invoice_number,
            invoice.school_id,
        )
        return 0
    existing = set(
        await session.scalars(
            select(BillingEmailDelivery.email).where(
                BillingEmailDelivery.invoice_id == invoice.id,
                BillingEmailDelivery.kind == kind,
            )
        )
    )
    for email in emails - existing:
        session.add(
            BillingEmailDelivery(
                invoice_id=invoice.id,
                email=email,
                kind=kind,
            )
        )
    return len(emails - existing)
