"""S9 (L69): Confirm raises nothing; POST /onboarding/pay raises the invoice at a plan."""

import asyncio
import uuid

import pytest
from sqlalchemy import func, select

from tests.integration.test_me_identity import URL
from tests.integration.test_onboarding_activation_s53 import _call, _client

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]


def _uploaded_school(sessions):
    from nevo.db.models.account import School, User
    from nevo.db.models.onboarding import OnboardingRow, SchoolOnboarding
    from nevo.domain.onboarding.vocabulary import OnboardingRowKind

    tag = uuid.uuid4().hex[:6]

    async def run():
        async with sessions.begin() as session:
            school = School(
                name="S9", school_code=uuid.uuid4().hex[:10].upper(), school_url_slug=f"s9-{tag}"
            )
            session.add(school)
            await session.flush()
            admin = User(
                school_id=school.id,
                role="other_admin",
                status="active",
                auth_method="email_password",
                email=f"admin-{tag}@nevolearning-tests.com",
            )
            session.add(admin)
            record = SchoolOnboarding(school_id=school.id)
            session.add(record)
            await session.flush()
            for n in range(3):
                session.add(
                    OnboardingRow(
                        onboarding_id=record.id,
                        kind=OnboardingRowKind.STUDENT,
                        row_number=n + 1,
                        values={"first_name": f"C{n}", "admission_number": f"{tag}-{n}"},
                        class_name="JSS 1A",
                        normalised_class_name="jss 1a",
                    )
                )
            return admin.id, school.id

    return asyncio.run(run())


def _invoices(sessions, school_id):
    from nevo.db.models.billing import Invoice

    async def run():
        async with sessions() as session:
            return await session.scalar(
                select(func.count(Invoice.id)).where(Invoice.school_id == school_id)
            )

    return asyncio.run(run())


def _post(app, path, body=None):
    import httpx

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://t"
        ) as client:
            return await client.post(path, json=body)

    return asyncio.run(run())


def test_confirm_raises_nothing_and_pay_raises_one_invoice_at_the_plan(me):
    _, _, sessions = me
    admin_id, school_id = _uploaded_school(sessions)
    app = _client(sessions, admin_id)

    confirmed = _call(app, "POST", "/api/v1/onboarding/confirm")
    assert confirmed.status_code == 200, confirmed.text
    body = confirmed.json()
    assert body["stage"] == "confirmed"
    assert body["invoiceId"] is None
    assert body["canChoosePlan"] is True
    assert body["canPay"] is False
    assert _invoices(sessions, school_id) == 0

    paid = _post(app, "/api/v1/onboarding/pay", {"plan": "per_term"})
    assert paid.status_code == 200, paid.text
    body = paid.json()
    assert body["stage"] == "awaiting_payment"
    assert body["plan"] == "per_term"
    assert body["invoiceId"] is not None
    assert body["canChoosePlan"] is False
    assert body["canPay"] is True
    assert _invoices(sessions, school_id) == 1

    # A double click returns the same invoice rather than a second.
    again = _post(app, "/api/v1/onboarding/pay", {"plan": "per_term"})
    assert again.json()["invoiceId"] == body["invoiceId"]
    assert _invoices(sessions, school_id) == 1

    other = _post(app, "/api/v1/onboarding/pay", {"plan": "annual"})
    assert other.status_code == 409
    assert other.json()["detail"]["code"] == "plan_already_chosen"


def test_pay_before_confirm_is_refused(me):
    _, _, sessions = me
    admin_id, school_id = _uploaded_school(sessions)
    app = _client(sessions, admin_id)

    refused = _post(app, "/api/v1/onboarding/pay", {"plan": "annual"})
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "not_confirmed"
    assert _invoices(sessions, school_id) == 0


def test_the_plan_is_one_of_two(me):
    _, _, sessions = me
    admin_id, _ = _uploaded_school(sessions)
    app = _client(sessions, admin_id)
    assert _post(app, "/api/v1/onboarding/pay", {"plan": "monthly"}).status_code == 422


def test_the_plan_panel_quotes_what_the_pay_step_will_invoice(me):
    """S73: the confirmed headcount, at the school's own rate, on both plans."""
    from decimal import Decimal

    from sqlalchemy import update

    from nevo.billing.repositories import SqlAlchemyBillingRepository
    from nevo.db.models.account import School
    from nevo.db.models.billing import Invoice

    _, _, sessions = me
    admin_id, school_id = _uploaded_school(sessions)
    app = _client(sessions, admin_id)

    async def founding_partner():
        async with sessions.begin() as session:
            await session.execute(
                update(School)
                .where(School.id == school_id)
                .values(is_founding_partner=True, per_student_rate=Decimal("1000"))
            )

    asyncio.run(founding_partner())
    assert _call(app, "POST", "/api/v1/onboarding/confirm").status_code == 200

    record = asyncio.run(SqlAlchemyBillingRepository(sessions).subscription(school_id))
    quotes = record.pay_step_quotes
    assert quotes is not None
    for plan in ("annual", "per_term"):
        assert quotes[plan].student_count == 3, plan  # the roster just confirmed
        assert quotes[plan].per_student_rate == Decimal("1000"), plan  # its own rate

    assert _post(app, "/api/v1/onboarding/pay", {"plan": "per_term"}).status_code == 200

    async def invoiced():
        async with sessions() as session:
            return await session.scalar(
                select(Invoice.amount).where(Invoice.school_id == school_id)
            )

    assert asyncio.run(invoiced()) == quotes["per_term"].total_with_vat
