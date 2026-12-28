"""The issuance sweep against real Postgres, inside a transaction it rolls back.

Everything here runs on a connection whose outer transaction is discarded, so
a test contract can never leak into the live schedule and bill a real school.
"""

import os
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import null, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from nevo.billing.issuance import InvoiceIssuanceService
from nevo.core.config import get_settings
from nevo.db.models.account import School, User
from nevo.db.models.billing import Contract, Invoice
from nevo.db.models.consent import ParentLink
from nevo.db.session import create_engine
from nevo.domain.accounts.vocabulary import AuthMethod, UserRole, UserStatus
from nevo.domain.billing.vocabulary import (
    ContractStatus,
    PaymentSource,
    PricingCurrency,
    PricingPlan,
)
from nevo.domain.consent.vocabulary import ParentContactMethod

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.getenv("TEST_DATABASE_URL"),
        reason="TEST_DATABASE_URL is required for PostgreSQL integration tests",
    ),
]

TODAY = date(2026, 9, 8)


async def seeded(session, *, plan: PricingPlan, students: int, rate=None):  # type: ignore[no-untyped-def]
    token = uuid.uuid4().hex[:12]
    school = School(
        name="Issuance Test School",
        school_code=f"iss-{token}",
        school_url_slug=f"iss-{token}",
        pricing_plan=plan,
        per_student_rate=rate,
    )
    session.add(school)
    await session.flush()
    for _ in range(students):
        student = User(
            school_id=school.id,
            role=UserRole.STUDENT,
            auth_method=AuthMethod.PIN,
            status=UserStatus.ACTIVE,
        )
        session.add(student)
        await session.flush()
        # Since SCRUM-309 (5635213) a child is billed once a parent address
        # exists to send consent to.
        session.add(
            ParentLink(
                school_id=school.id,
                student_id=student.id,
                parent_name="Parent",
                parent_contact=f"parent-{student.id}@example.test",
                contact_method=ParentContactMethod.EMAIL,
            )
        )
    tier_id = await session.scalar(select(Contract.tier_id).limit(1))
    if tier_id is None:
        from nevo.db.models.billing import BillingSubscriptionTier

        tier_id = await session.scalar(select(BillingSubscriptionTier.tier_id).limit(1))
    session.add(
        Contract(
            school_id=school.id,
            tier_id=tier_id,
            status=ContractStatus.ACTIVE,
            is_founding_partner=False,
            payment_source=PaymentSource.DIRECT,
            start_date=TODAY - timedelta(days=1),
            end_date=TODAY + timedelta(days=364),
            current_year_index=1,
        )
    )
    await session.flush()
    return school


async def run_in_rollback(plan: PricingPlan, students: int, rate=None):  # type: ignore[no-untyped-def]
    engine = create_engine(get_settings().database_url)
    connection = await engine.connect()
    transaction = await connection.begin()
    try:
        sessions = async_sessionmaker(bind=connection, expire_on_commit=False)
        async with sessions() as setup:
            school = await seeded(setup, plan=plan, students=students, rate=rate)
            await setup.flush()

        service = InvoiceIssuanceService(sessions)
        first = await service.issue_due_invoices(today=TODAY)
        second = await service.issue_due_invoices(today=TODAY)

        async with sessions() as reader:
            invoices = list(
                await reader.scalars(
                    select(Invoice)
                    .where(Invoice.school_id == school.id)
                    .order_by(Invoice.invoice_number)
                )
            )
        return first, second, invoices
    finally:
        await transaction.rollback()
        await connection.close()
        await engine.dispose()


async def test_annual_school_is_billed_in_naira_per_student() -> None:
    _, second, invoices = await run_in_rollback(PricingPlan.ANNUAL, students=4)

    assert len(invoices) == 1
    invoice = invoices[0]
    assert invoice.currency is PricingCurrency.NGN
    assert invoice.student_count == 4
    assert invoice.per_student_rate == Decimal("150000.00")
    assert invoice.total_before_vat == Decimal("600000.00")
    assert invoice.vat_amount == Decimal("45000.00")
    assert invoice.amount == Decimal("645000.00")
    assert invoice.period_label == "Year 1"
    # Re-running the sweep must not bill the same school twice.
    assert second.issued == 0


async def test_per_term_school_gets_one_invoice_per_started_term() -> None:
    _, _, invoices = await run_in_rollback(PricingPlan.PER_TERM, students=4)

    # Only the first term has started as of TODAY.
    assert [invoice.period_label for invoice in invoices] == ["Year 1 Term 1"]
    assert invoices[0].per_student_rate == Decimal("55000.00")
    assert invoices[0].amount == Decimal("236500.00")


async def test_a_negotiated_rate_is_what_the_school_is_billed() -> None:
    _, _, invoices = await run_in_rollback(
        PricingPlan.ANNUAL, students=10, rate=Decimal("90000.00")
    )

    assert invoices[0].per_student_rate == Decimal("90000.00")
    assert invoices[0].total_before_vat == Decimal("900000.00")
    assert invoices[0].amount == Decimal("967500.00")


async def test_the_contract_year_advances_once_the_year_is_fully_invoiced() -> None:
    """Nothing moved this index before, so billing stopped after year one."""
    engine = create_engine(get_settings().database_url)
    connection = await engine.connect()
    transaction = await connection.begin()
    try:
        sessions = async_sessionmaker(bind=connection, expire_on_commit=False)
        async with sessions() as setup:
            school = await seeded(setup, plan=PricingPlan.ANNUAL, students=2)
            await setup.flush()

        service = InvoiceIssuanceService(sessions)
        await service.issue_due_invoices(today=TODAY)

        async with sessions() as reader:
            year_one = await reader.scalar(
                select(Contract.current_year_index).where(Contract.school_id == school.id)
            )

        # A year later the sweep runs again: the index moves and year two bills.
        await service.issue_due_invoices(today=TODAY + timedelta(days=366))

        async with sessions() as reader:
            year_two = await reader.scalar(
                select(Contract.current_year_index).where(Contract.school_id == school.id)
            )
            numbers = sorted(
                await reader.scalars(
                    select(Invoice.invoice_number).where(Invoice.school_id == school.id)
                )
            )

        assert year_one == 1
        assert year_two == 2
        assert [number.split("-")[-1] for number in numbers] == ["Y1", "Y2"]
    finally:
        await transaction.rollback()
        await connection.close()
        await engine.dispose()


# -- Children added since the invoice (Lydia, 28 December) -----------------


async def _with_additions(steps):  # type: ignore[no-untyped-def]
    """Raise the period invoice for three children, then let ``steps`` act."""

    engine = create_engine(get_settings().database_url)
    connection = await engine.connect()
    transaction = await connection.begin()
    try:
        sessions = async_sessionmaker(bind=connection, expire_on_commit=False)
        async with sessions() as setup:
            school = await seeded(setup, plan=PricingPlan.PER_TERM, students=3)
            await setup.flush()
        service = InvoiceIssuanceService(sessions)
        await service.issue_due_invoices(today=TODAY)
        return await steps(sessions, service, school)
    finally:
        await transaction.rollback()
        await connection.close()
        await engine.dispose()


async def _add(sessions, school, *, on: date, address=True, status=UserStatus.ACTIVE):  # type: ignore[no-untyped-def]
    async with sessions() as session:
        student = User(
            school_id=school.id,
            role=UserRole.STUDENT,
            auth_method=AuthMethod.PIN,
            status=status,
            created_at=datetime.combine(on, datetime.min.time(), tzinfo=UTC) + timedelta(hours=9),
        )
        session.add(student)
        await session.flush()
        if address:
            session.add(
                ParentLink(
                    school_id=school.id,
                    student_id=student.id,
                    parent_name="Parent",
                    parent_contact=f"parent-{student.id}@example.test",
                    contact_method=ParentContactMethod.EMAIL,
                )
            )
        await session.flush()
        return student.id


async def _additions(sessions, school):  # type: ignore[no-untyped-def]
    async with sessions() as session:
        return list(
            await session.scalars(
                select(Invoice)
                .where(Invoice.school_id == school.id, Invoice.adds_to_invoice_id.is_not(None))
                .order_by(Invoice.invoice_number)
            )
        )


async def test_a_student_added_partway_is_billed_in_full_once() -> None:
    async def steps(sessions, service, school):  # type: ignore[no-untyped-def]
        # Nine weeks in, and still the whole term's price.
        joined = TODAY + timedelta(days=63)
        child = await _add(sessions, school, on=joined, status=UserStatus.INVITED)
        await service.issue_addition_invoices(today=joined)
        assert await _additions(sessions, school) == []  # not the day they are entered
        await service.issue_addition_invoices(today=joined + timedelta(days=1))
        await service.issue_addition_invoices(today=joined + timedelta(days=2))
        return child, await _additions(sessions, school)

    child, invoices = await _with_additions(steps)

    assert len(invoices) == 1
    invoice = invoices[0]
    assert invoice.invoice_number.endswith("-Y1T1-A1")
    assert invoice.period_label == "Year 1 Term 1, students added"
    assert invoice.student_count == 1
    assert invoice.total_before_vat == Decimal("55000.00")
    assert invoice.amount == Decimal("59125.00")
    assert invoice.billed_student_ids == [str(child)]
    assert invoice.activation_student_ids == [str(child)]


async def test_a_second_addition_is_a_second_invoice_for_the_new_child_only() -> None:
    async def steps(sessions, service, school):  # type: ignore[no-untyped-def]
        for day in (10, 20):
            await _add(sessions, school, on=TODAY + timedelta(days=day))
            await service.issue_addition_invoices(today=TODAY + timedelta(days=day + 1))
        return await _additions(sessions, school)

    invoices = await _with_additions(steps)

    assert [invoice.student_count for invoice in invoices] == [1, 1]
    assert [invoice.invoice_number[-3:] for invoice in invoices] == ["-A1", "-A2"]


async def test_a_child_with_no_parent_address_is_not_an_addition_yet() -> None:
    async def steps(sessions, service, school):  # type: ignore[no-untyped-def]
        await _add(sessions, school, on=TODAY + timedelta(days=5), address=False)
        await service.issue_addition_invoices(today=TODAY + timedelta(days=9))
        return await _additions(sessions, school)

    assert await _with_additions(steps) == []


async def test_an_invoice_that_never_said_who_it_covers_is_not_guessed_from() -> None:
    async def steps(sessions, service, school):  # type: ignore[no-untyped-def]
        async with sessions() as session:
            await session.execute(
                update(Invoice)
                .where(Invoice.school_id == school.id)
                .values(billed_student_ids=null())
            )
            await session.flush()
        await _add(sessions, school, on=TODAY + timedelta(days=5))
        await service.issue_addition_invoices(today=TODAY + timedelta(days=9))
        return await _additions(sessions, school)

    assert await _with_additions(steps) == []
