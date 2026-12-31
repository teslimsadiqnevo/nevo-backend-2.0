"""S97 and S144, Lydia's rulings of 19 Dec.

S97: a reversed payment reopens its invoice as unpaid, tells the billing
contact and the Billing admins at once, keeps the school covered for
fourteen days, and reaches no child or parent.

S144: billing, consent and roster, and SSO notices follow an admin's scopes,
and go to every admin when nobody at the school holds the scope.
"""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from tests.integration.test_me_identity import URL

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]


async def _school_with_admins(session, *, billing_holder: bool):
    from nevo.db.models.account import School, User
    from nevo.db.models.permission import Admin, AdminScopeAssignment

    school = School(
        name="Reversal",
        school_code=uuid.uuid4().hex[:10].upper(),
        school_url_slug=f"rev-{uuid.uuid4().hex[:8]}",
    )
    session.add(school)
    await session.flush()
    admins = [
        User(
            school_id=school.id,
            role="other_admin",
            status="active",
            auth_method="email_password",
            first_name=name,
            email=f"{name.lower()}-{uuid.uuid4().hex[:6]}@nevolearning-tests.com",
        )
        for name in ("Bursar", "Head")
    ]
    session.add_all(admins)
    await session.flush()
    rows = [Admin(user_id=user.id, school_id=school.id) for user in admins]
    session.add_all(rows)
    await session.flush()
    if billing_holder:
        session.add(AdminScopeAssignment(admin_id=rows[0].id, scope="billing"))
    session.add(AdminScopeAssignment(admin_id=rows[1].id, scope="roster"))
    await session.flush()
    return school, admins


def test_a_reversed_payment_reopens_the_invoice_with_fourteen_days(me):
    from nevo.api.product_common import covered_by_a_current_invoice
    from nevo.db.models.billing import (
        BillingContact,
        BillingEmailDelivery,
        Invoice,
        PaymentTransaction,
    )
    from nevo.db.models.frontend_support import Notification
    from nevo.payments.repositories import SqlAlchemyPaymentRepository

    _, _, sessions = me
    reference = f"nevo-rev-{uuid.uuid4().hex[:10]}"

    async def run():
        async with sessions.begin() as session:
            school, admins = await _school_with_admins(session, billing_holder=True)
            paid_at = datetime.now(UTC) - timedelta(days=40)
            invoice = Invoice(
                invoice_number=f"NEVO-REV-{uuid.uuid4().hex[:6]}",
                school_id=school.id,
                issued_at=datetime.now(UTC).date() - timedelta(days=60),
                amount=Decimal("1000.00"),
                status="paid",
                due_at=datetime.now(UTC).date() - timedelta(days=30),
                paid_at=paid_at,
                pdf_url="invoices/x.pdf",
            )
            session.add(invoice)
            await session.flush()
            session.add(
                PaymentTransaction(
                    school_id=school.id,
                    invoice_id=invoice.id,
                    reference=reference,
                    status="success",
                    amount=Decimal("1000.00"),
                    amount_minor=100000,
                    currency="NGN",
                    paid_at=paid_at,
                )
            )
            session.add(
                BillingContact(
                    school_id=school.id,
                    email="bursar@nevolearning-tests.com",
                    address_line1="1 School Road",
                    city="Lagos",
                    country="Nigeria",
                    updated_by_user_id=admins[0].id,
                )
            )
            school_id, invoice_id = school.id, invoice.id
            bursar, head = admins[0].id, admins[1].id

        repository = SqlAlchemyPaymentRepository(sessions)
        first = await repository.reverse_payment(reference=reference, reason="returned")
        again = await repository.reverse_payment(reference=reference, reason="returned")
        async with sessions() as session:
            invoice = await session.get(Invoice, invoice_id)
            notices = list(
                await session.scalars(
                    select(Notification).where(Notification.type == "payment_reversed")
                )
            )
            emails = list(
                await session.scalars(
                    select(BillingEmailDelivery).where(
                        BillingEmailDelivery.invoice_id == invoice_id
                    )
                )
            )
            covered = await covered_by_a_current_invoice(session, school_id)
        return first, again, invoice, notices, emails, covered, bursar, head

    first, again, invoice, notices, emails, covered, bursar, head = asyncio.run(run())
    assert first is not None and not first.already_reversed
    assert again is not None and again.already_reversed
    assert invoice.status.value == "pending" and invoice.paid_at is None
    assert invoice.access_until == datetime.now(UTC).date() + timedelta(days=14)
    # The due date passed while it stood paid, yet children can still join.
    assert covered is True
    recipients = {notice.recipient_id for notice in notices}
    assert bursar in recipients and head not in recipients
    assert [(e.kind, e.email) for e in emails] == [("reversed", "bursar@nevolearning-tests.com")]


def test_a_school_in_setup_is_told_its_bank_transfer_cleared(me):
    """S186: only a card payment said so. A repeat confirmation says it once."""
    from nevo.db.models.billing import Invoice
    from nevo.db.models.frontend_support import Notification
    from nevo.db.models.onboarding import SchoolOnboarding
    from nevo.domain.billing.vocabulary import PricingCurrency
    from nevo.payments.repositories import SqlAlchemyPaymentRepository

    _, _, sessions = me

    async def run():
        async with sessions.begin() as session:
            school, admins = await _school_with_admins(session, billing_holder=True)
            session.add(SchoolOnboarding(school_id=school.id))
            invoice = Invoice(
                invoice_number=f"NEVO-TRF-{uuid.uuid4().hex[:6]}",
                school_id=school.id,
                issued_at=datetime.now(UTC).date(),
                amount=Decimal("1000.00"),
                status="pending",
                due_at=datetime.now(UTC).date() + timedelta(days=14),
                pdf_url="invoices/x.pdf",
            )
            session.add(invoice)
            await session.flush()
            ids = school.id, invoice.id, admins[0].id, admins[1].id
            number = invoice.invoice_number
        school_id, invoice_id, bursar, head = ids
        paid = [
            (
                await SqlAlchemyPaymentRepository(sessions).record_manual_settlement(
                    school_id=school_id,
                    invoice_id=invoice_id,
                    reference=f"nevo-trf-{uuid.uuid4().hex[:10]}",
                    bank_reference=f"GTB/{invoice_id}",
                    amount=Decimal("1000.00"),
                    currency=PricingCurrency.NGN,
                    confirmed_by_user_id=bursar,
                    confirmed_at=datetime.now(UTC),
                )
            )[1]
            for _ in range(2)
        ]
        async with sessions() as session:
            notices = list(
                await session.scalars(
                    select(Notification).where(Notification.recipient_id.in_([bursar, head]))
                )
            )
        return paid, notices, bursar, number

    paid, notices, bursar, number = asyncio.run(run())
    assert paid == [True, False]
    (notice,) = notices
    assert notice.recipient_id == bursar and notice.type == "payment_cleared"
    assert notice.title == "Payment received" and number in notice.description


def test_a_scoped_notice_goes_to_everyone_when_nobody_holds_the_scope(me):
    from nevo.domain.accounts.vocabulary import NotificationCategory, NotificationType
    from nevo.notifications.admin_recipients import admin_receives, admin_recipients

    _, _, sessions = me

    async def run():
        async with sessions.begin() as session:
            school, admins = await _school_with_admins(session, billing_holder=False)
        async with sessions() as session:
            billing = await admin_recipients(session, school.id, NotificationType.INVOICE_ISSUED)
            consent = await admin_recipients(
                session, school.id, NotificationType.CONSENT_ACTION_REQUIRED
            )
            bursar_sees_consent = await admin_receives(
                session,
                school_id=school.id,
                user_id=admins[0].id,
                category=NotificationCategory.CONSENT,
            )
            bursar_sees_billing = await admin_receives(
                session,
                school_id=school.id,
                user_id=admins[0].id,
                category=NotificationCategory.BILLING,
            )
        return admins, billing, consent, bursar_sees_consent, bursar_sees_billing

    admins, billing, consent, sees_consent, sees_billing = asyncio.run(run())
    # Nobody holds Billing, so the invoice goes to both rather than nobody.
    assert {user_id for user_id, _ in billing} == {admins[0].id, admins[1].id}
    # The Head holds Roster, so consent goes to the Head alone.
    assert [user_id for user_id, _ in consent] == [admins[1].id]
    assert sees_consent is False and sees_billing is True


def test_the_wording_rulings_of_19_dec():
    from nevo.api import ai_gateway
    from nevo.api.product_learning import _result_note

    note = _result_note([{"conceptName": "Fractions"}], [])
    assert note == "You worked on Fractions."
    import inspect

    assert "use Share feedback in Settings." in inspect.getsource(ai_gateway)
