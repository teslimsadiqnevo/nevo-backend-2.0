from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from nevo.api.auth import authenticated_principal
from nevo.api.billing import router
from nevo.billing.service import BillingService, quote_per_student
from nevo.domain.auth.entities import AuthPrincipal
from nevo.domain.billing.entities import (
    BillingContactRecord,
    InvoiceRecord,
    PaymentMethodRecord,
    SubscriptionRecord,
    UpcomingCharge,
)
from nevo.domain.billing.vocabulary import (
    InvoiceStatus,
    PaymentMethodType,
    PricingPlan,
    RateType,
)
from nevo.domain.permissions.entities import PermissionSnapshot

USER_ID = uuid4()
SCHOOL_ID = uuid4()


class FakeBillingService(BillingService):
    def __init__(self) -> None:
        self.payment_update = None
        self.contact_update = None
        self.invoice_calls: list[dict] = []

    async def subscription(self, school_id):
        assert school_id == SCHOOL_ID
        return SubscriptionRecord(
            school_id=school_id,
            school_name="Nevo School",
            quote=quote_per_student(
                plan=PricingPlan.ANNUAL,
                student_count=8,
                rate_type=RateType.FOUNDING_PARTNER,
                rate_locked_until=datetime(2029, 9, 1, tzinfo=UTC),
            ),
            contract_start=datetime(2026, 1, 1, tzinfo=UTC),
            contract_end=datetime(2026, 9, 15, tzinfo=UTC),
            renewal_banner_visible=True,
            renewal_message="Your current contract renews on 2026-09-15.",
            billing_contact=_contact(),
            payment_method=_payment_method(),
        )

    async def invoices(self, *, school_id, date_from, date_to, status):
        assert school_id == SCHOOL_ID
        # Two calls per request, and only the first carries the filters: the
        # outstanding total and the overdue banner describe the school's
        # position, so they are computed over every invoice. Asserting PAID
        # unconditionally hid that the second call was being made wrongly.
        self.invoice_calls.append({"date_from": date_from, "date_to": date_to, "status": status})
        return (
            InvoiceRecord(
                id=uuid4(),
                invoice_number="NEVO-2026-001",
                issued_at=date(2026, 1, 1),
                amount=Decimal("1200000.00"),
                status=InvoiceStatus.PAID,
                due_at=date(2026, 1, 31),
                paid_at=datetime(2026, 1, 15, tzinfo=UTC),
                pdf_url="https://cdn.nevo.app/invoices/NEVO-2026-001.pdf",
                school_name_at_issue="Greenfield Academy (old name)",
            ),
        )

    async def upcoming(self, school_id):
        assert school_id == SCHOOL_ID
        return UpcomingCharge(
            invoice_id=uuid4(),
            invoice_number="NEVO-2026-002",
            due_at=date(2026, 9, 15),
            amount=Decimal("1200000.00"),
            status=InvoiceStatus.PENDING,
            renewal_banner_visible=True,
            renewal_message="Your current contract renews on 2026-09-15.",
        )

    async def update_payment_method(self, **kwargs):
        self.payment_update = kwargs
        return _payment_method(last_four=kwargs["update_data"].last_four)

    async def update_billing_contact(self, **kwargs):
        self.contact_update = kwargs
        return _contact(email=kwargs["update_data"].email)


def _contact(email: str = "finance@school.example") -> BillingContactRecord:
    return BillingContactRecord(
        id=uuid4(),
        email=email,
        phone="+2348000000000",
        address_line1="1 Learning Street",
        address_line2=None,
        city="Lagos",
        region="Lagos",
        postal_code=None,
        country="Nigeria",
    )


def _payment_method(last_four: str = "4242") -> PaymentMethodRecord:
    return PaymentMethodRecord(
        id=uuid4(),
        method_type=PaymentMethodType.CARD,
        display_name="Visa ending 4242",
        last_four=last_four,
        card_brand="visa",
        expiry_month=12,
        expiry_year=2028,
        bank_name=None,
        account_holder_name=None,
        updated_at=datetime(2026, 8, 22, tzinfo=UTC),
    )


def client_for(
    *,
    school_id=SCHOOL_ID,
) -> tuple[TestClient, FakeBillingService]:
    principal = AuthPrincipal(user_id=USER_ID, role="other_admin", session_id=uuid4())
    service = FakeBillingService()
    app = FastAPI()
    app.state.billing_service = service
    app.dependency_overrides[authenticated_principal] = lambda: principal
    from nevo.api.billing import BillingScopeDependency

    dependency = BillingScopeDependency.__metadata__[0].dependency
    app.dependency_overrides[dependency] = lambda: PermissionSnapshot(
        user_id=principal.user_id,
        school_id=school_id,
        role=principal.role,
        status="active",
        school_auth_method="email_password",
        assigned_scopes=frozenset(),
    )
    app.include_router(router)
    return TestClient(app), service


def test_subscription_endpoint_returns_contract_and_masked_payment_details() -> None:
    client, _ = client_for()

    response = client.get("/api/billing/subscription")

    assert response.status_code == 200
    body = response.json()
    # The tier fields are gone: pricing is per student on one rate card.
    assert "subscriptionTier" not in body
    assert "studentCountBand" not in body
    assert "contractValue" not in body
    pricing = body["pricing"]
    assert pricing["pricingPlan"] == "annual"
    assert pricing["accessWindow"] == "year_round"
    assert pricing["studentCount"] == 8
    assert pricing["perStudentRate"] == "150000.00"
    assert pricing["rateType"] == "founding_partner"
    assert pricing["totalBeforeVat"] == "1200000.00"
    assert pricing["vatAmount"] == "90000.00"
    assert pricing["totalWithVat"] == "1290000.00"
    assert pricing["currency"] == "NGN"
    assert body["renewalBannerVisible"] is True
    assert body["paymentMethod"]["lastFour"] == "4242"
    assert "processor" not in body["paymentMethod"]


def test_plan_options_publish_prices_and_relationship_manager_switching() -> None:
    client, _ = client_for()

    response = client.get("/api/billing/plan-options")

    assert response.status_code == 200
    body = response.json()
    published = [
        {
            key: item[key]
            for key in (
                "plan",
                "name",
                "perStudentRate",
                "currency",
                "billingPeriod",
                "accessWindow",
                "switchMethod",
            )
        }
        for item in body
    ]
    assert published == [
        {
            "plan": "annual",
            "name": "Annual",
            "perStudentRate": "150000.00",
            "currency": "NGN",
            "billingPeriod": "year",
            "accessWindow": "year_round",
            "switchMethod": "relationship_manager",
        },
        {
            "plan": "per_term",
            "name": "Per term",
            "perStudentRate": "55000.00",
            "currency": "NGN",
            "billingPeriod": "term",
            "accessWindow": "school_session",
            "switchMethod": "relationship_manager",
        },
    ]


def test_each_plan_option_carries_its_label_line_and_the_school_cost() -> None:
    """S33: the picker's tag, the takes-effect line and this school's cost."""
    client, _ = client_for()

    annual, per_term = client.get("/api/billing/plan-options").json()

    assert (annual["label"], per_term["label"]) == ("Recommended", "Flexible")
    for option in (annual, per_term):
        assert option["takesEffect"] == ("Takes effect at the start of your next billing cycle.")
        cost = option["schoolCost"]
        assert cost["pricingPlan"] == option["plan"]
        assert cost["totalWithVat"]
    assert [annual["current"], per_term["current"]].count(True) == 1
    # Same headcount on both, so the two costs compare like for like.
    assert annual["schoolCost"]["studentCount"] == per_term["schoolCost"]["studentCount"]


def test_invoice_history_endpoint_filters_by_status() -> None:
    client, service = client_for()

    response = client.get(
        "/api/billing/invoices",
        params={"status": "paid", "dateFrom": "2026-01-01"},
    )

    assert response.status_code == 200
    assert response.json()[0]["invoiceNumber"] == "NEVO-2026-001"
    assert response.json()[0]["pdfUrl"].endswith(".pdf")
    assert response.json()[0]["schoolNameAtIssue"] == "Greenfield Academy (old name)"
    filtered, unfiltered = service.invoice_calls
    assert filtered == {
        "date_from": date(2026, 1, 1),
        "date_to": None,
        "status": InvoiceStatus.PAID,
    }
    assert unfiltered == {"date_from": None, "date_to": None, "status": None}


def test_upcoming_charge_endpoint_returns_next_invoice() -> None:
    client, _ = client_for()

    response = client.get("/api/billing/upcoming")

    assert response.status_code == 200
    assert response.json()["invoiceNumber"] == "NEVO-2026-002"
    assert response.json()["renewalBannerVisible"] is True


def test_payment_method_update_accepts_only_masked_details() -> None:
    client, service = client_for()

    response = client.put(
        "/api/billing/payment-method",
        json={
            "methodType": "card",
            "displayName": "Visa ending 1111",
            "lastFour": "1111",
            "cardBrand": "visa",
            "expiryMonth": 12,
            "expiryYear": 2028,
            "processorPaymentMethodRef": "pm_safe_reference",
        },
    )

    assert response.status_code == 200
    assert response.json()["lastFour"] == "1111"
    assert service.payment_update["actor_user_id"] == USER_ID


def test_billing_contact_update_keeps_finance_contact_separate() -> None:
    client, service = client_for()

    response = client.put(
        "/api/billing/billing-contact",
        json={
            "email": "accounts@school.example",
            "phone": "+2348111111111",
            "addressLine1": "2 Finance Road",
            "city": "Abuja",
            "country": "Nigeria",
        },
    )

    assert response.status_code == 200
    assert response.json()["email"] == "accounts@school.example"
    assert service.contact_update["actor_user_id"] == USER_ID


def test_billing_endpoints_require_school_context() -> None:
    client, _ = client_for(school_id=None)

    response = client.get("/api/billing/subscription")

    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "missing_school_context"


def test_bank_transfer_details_are_served_not_hardcoded() -> None:
    client, _ = client_for()

    response = client.get("/api/billing/bank-transfer-details")

    assert response.status_code == 200
    # The placeholder, because the real receiving account lives in the
    # deployed environment and not in this repository. SCRUM-205.
    assert response.json() == {
        "bankName": "Kuda Bank",
        "accountNumber": "0000000000",
        "accountName": "Nevo Learning Limited",
        "currency": "NGN",
    }


def test_bank_transfer_details_require_the_billing_scope() -> None:
    """The account is not secret, but it is not anonymous either."""
    from nevo.api.billing import router as billing_router
    from nevo.api.permissions import RequireScope
    from nevo.domain.permissions.vocabulary import PermissionScope

    route = next(
        item
        for item in billing_router.routes
        if getattr(item, "path", None) == "/api/billing/bank-transfer-details"
    )
    guards = [
        dependency.call
        for dependency in route.dependant.dependencies
        if isinstance(dependency.call, RequireScope)
    ]

    assert any(guard.scope is PermissionScope.BILLING for guard in guards)
