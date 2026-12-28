"""/me Phase 4: a learner buys a month; the verified webhook grants it.

Done when: a learner can buy a month, the webhook grants it, the allowance
rises, and nothing anywhere stores an instrument.
"""

import asyncio
import hashlib
import hmac
import json
from datetime import UTC, date, datetime
from uuid import uuid4

import pytest
from sqlalchemy import select

from tests.integration.test_me_identity import URL, _address, _register

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]

SECRET = "sk_test_" + "x" * 40
WEBHOOK = "/api/billing/payments/webhook"


class FakePaystack:
    """Stands in for Paystack's API: checkout URLs out, verified state back."""

    def __init__(self) -> None:
        self.initialized: list[dict] = []
        self.verdicts: dict[str, tuple[str, int, str]] = {}

    def install(self, app, sessions):
        from nevo.domain.billing.vocabulary import PaymentMethodType
        from nevo.domain.payments.entities import ProviderAuthorization, ProviderTransaction
        from nevo.me.billing import IndividualSettler
        from nevo.payments.config import PaystackSettings
        from nevo.payments.paystack import STATUS_BY_PROVIDER_VALUE, PaystackClient
        from nevo.payments.repositories import SqlAlchemyPaymentRepository
        from nevo.payments.service import PaymentService

        fake = self

        class Client(PaystackClient):
            async def initialize_transaction(self, **kwargs):
                fake.initialized.append(kwargs)
                return f"https://checkout.paystack.test/{kwargs['reference']}"

            async def verify_transaction(self, reference, *, secret=None):
                status, amount, currency = fake.verdicts[reference]
                return ProviderTransaction(
                    reference=reference,
                    status=STATUS_BY_PROVIDER_VALUE[status],
                    amount_minor=amount,
                    currency=currency,
                    provider_reference=f"ps-{reference}",
                    paid_at=datetime.now(UTC),
                    customer_email=None,
                    authorization=ProviderAuthorization(
                        authorization_code="AUTH_never_on_a_purchase",
                        method_type=PaymentMethodType.CARD,
                        last_four="4081",
                        card_brand="visa",
                        bank_name="Test Bank",
                        expiry_month=12,
                        expiry_year=2030,
                        account_name=None,
                        reusable=True,
                    ),
                    gateway_message="Approved" if status == "success" else "Declined",
                )

        settings = PaystackSettings(PAYSTACK_SECRET_KEY=SECRET)
        app.state.payment_service = PaymentService(
            repository=SqlAlchemyPaymentRepository(sessions),
            client=Client(settings),
            settings=settings,
            individual_settler=IndividualSettler(sessions),
        )


def _signed_in(client, mailer, *, born=date(2001, 5, 1)):
    email = _address()
    _register(client, email, born=born)
    token = client.post(
        "/api/v1/auth/verify-email", json={"email": email, "code": mailer.code_for(email)}
    ).json()["accessToken"]
    return email, {"Authorization": f"Bearer {token}"}


def _webhook(client, reference, *, event="charge.success", secret=SECRET):
    body = json.dumps(
        {"event": event, "data": {"id": str(uuid4()), "reference": reference}}
    ).encode()
    signature = hmac.new(secret.encode(), body, hashlib.sha512).hexdigest()
    return client.post(
        WEBHOOK,
        content=body,
        headers={"x-paystack-signature": signature, "content-type": "application/json"},
    )


@pytest.fixture
def paying(me, monkeypatch):
    client, mailer, sessions = me
    from nevo.core.config import get_settings

    monkeypatch.setenv("ME_BILLING_ENABLED", "true")
    get_settings.cache_clear()
    fake = FakePaystack()
    fake.install(client.app, sessions)
    return client, mailer, sessions, fake


def _buy(client, auth, fake, tier="monthly_12", verdict=("success", 268_600, "NGN")):
    checkout = client.post("/api/v1/me/checkout", headers=auth, json={"tier": tier})
    assert checkout.status_code == 201, checkout.json()
    reference = checkout.json()["reference"]
    fake.verdicts[reference] = verdict
    return reference


def test_a_key_alone_never_opens_checkout(me, monkeypatch):
    client, mailer, sessions = me
    from nevo.core.config import get_settings

    monkeypatch.setenv("ME_BILLING_ENABLED", "false")
    get_settings.cache_clear()
    fake = FakePaystack()
    fake.install(client.app, sessions)  # a live-looking key is set
    _, auth = _signed_in(client, mailer)

    refused = client.post("/api/v1/me/checkout", headers=auth, json={"tier": "monthly_12"})

    assert refused.status_code == 404
    assert fake.initialized == []
    assert client.get("/api/v1/me/tiers", headers=auth).json()["purchasable"] is False


def test_tiers_are_the_configured_prices(paying):
    client, mailer, _, _ = paying
    _, auth = _signed_in(client, mailer)

    body = client.get("/api/v1/me/tiers", headers=auth).json()

    assert [(t["key"], t["lessonsPerMonth"], t.get("priceNaira")) for t in body["tiers"]] == [
        ("free", 3, None),
        ("monthly_12", 12, 2499),
        ("monthly_25", 25, 6999),
    ]
    # Lydia, 28 December: VAT on top, shown before the learner goes to pay.
    assert [(t.get("vatNaira"), t.get("totalNaira")) for t in body["tiers"]] == [
        (None, None),
        (187, 2686),
        (525, 7524),
    ]
    assert body["vatRate"] == "7.50"
    assert body["purchasable"] is True
    assert body["aboveTopTier"] == "contact"
    # ME-K7, ME-K15, ME-K29: names, the one recommended, and how far back.
    assert [
        (t["name"], t["recommended"], t["history"], t.get("historyDays")) for t in body["tiers"]
    ] == [
        ("Free", False, "none", None),
        ("Standard", True, "rolling", 90),
        ("Full", False, "all", None),
    ]


def test_checkout_is_pending_until_the_webhook_grants_the_month(paying):
    client, mailer, _, fake = paying
    _, auth = _signed_in(client, mailer)

    reference = _buy(client, auth, fake, verdict=("ongoing", 268_600, "NGN"))
    sent = fake.initialized[-1]
    assert sent["amount"] == 2686 and sent["channels"] == ["card", "bank", "ussd", "bank_transfer"]
    # Returned to the app before Paystack has confirmed - nothing is granted.
    assert client.get("/api/v1/me/subscription", headers=auth).json() == {
        "tier": "free",
        "autoRenews": False,
        "pendingPayment": {"reference": reference, "tier": "monthly_12"},
    }
    assert client.get("/api/v1/me/usage", headers=auth).json()["allowance"] == 3

    fake.verdicts[reference] = ("success", 268_600, "NGN")
    granted = _webhook(client, reference)

    assert granted.status_code == 200
    assert granted.json()["applied"] is True
    subscription = client.get("/api/v1/me/subscription", headers=auth).json()
    assert subscription["tier"] == "monthly_12"
    assert "periodEnd" in subscription
    assert client.get("/api/v1/me/usage", headers=auth).json()["allowance"] == 12


def test_a_replayed_webhook_is_applied_once(paying):
    client, mailer, _, fake = paying
    _, auth = _signed_in(client, mailer)
    reference = _buy(client, auth, fake)
    event = {"event": "charge.success", "data": {"id": str(uuid4()), "reference": reference}}
    body = json.dumps(event)
    signature = hmac.new(SECRET.encode(), body.encode(), hashlib.sha512).hexdigest()
    headers = {"x-paystack-signature": signature, "content-type": "application/json"}

    first = client.post(WEBHOOK, content=body, headers=headers)
    second = client.post(WEBHOOK, content=body, headers=headers)

    assert first.json()["applied"] is True
    assert second.json()["applied"] is False


def test_the_wrong_amount_grants_nothing(paying):
    client, mailer, _, fake = paying
    _, auth = _signed_in(client, mailer)
    reference = _buy(client, auth, fake, verdict=("success", 100, "NGN"))

    _webhook(client, reference)

    assert client.get("/api/v1/me/subscription", headers=auth).json()["tier"] == "free"


def test_an_unsigned_webhook_grants_nothing(paying):
    client, mailer, _, fake = paying
    _, auth = _signed_in(client, mailer)
    # Paystack has not confirmed it; a forged callback claiming it has must
    # not be believed.
    reference = _buy(client, auth, fake, verdict=("ongoing", 268_600, "NGN"))

    forged = _webhook(client, reference, secret="not-the-secret-" + "y" * 30)

    assert forged.status_code == 401
    assert client.get("/api/v1/me/subscription", headers=auth).json()["tier"] == "free"


def test_renewing_early_queues_the_next_month_behind_this_one(paying):
    client, mailer, _, fake = paying
    _, auth = _signed_in(client, mailer)
    _webhook(client, _buy(client, auth, fake))
    first_end = datetime.fromisoformat(
        client.get("/api/v1/me/subscription", headers=auth).json()["periodEnd"]
    )

    _webhook(client, _buy(client, auth, fake))

    second_end = datetime.fromisoformat(
        client.get("/api/v1/me/subscription", headers=auth).json()["periodEnd"]
    )
    assert second_end > first_end
    assert (second_end - first_end).days in {28, 29, 30, 31}
    # Renewing on purpose is not paying twice.
    assert "doublePayment" not in client.get("/api/v1/me/subscription", headers=auth).json()


@pytest.mark.parametrize(
    ("first", "second"),
    [
        (("monthly_25", ("success", 752_400, "NGN")), ("monthly_12", ("success", 268_600, "NGN"))),
        (("monthly_12", ("success", 268_600, "NGN")), ("monthly_25", ("success", 752_400, "NGN"))),
    ],
)
def test_a_different_plan_waits_its_turn_and_no_day_is_lost(paying, first, second):
    """Lydia's M11, 8 Dec (ME-K17): any plan bought mid-month starts when the running one ends."""
    client, mailer, _, fake = paying
    _, auth = _signed_in(client, mailer)
    running = _buy(client, auth, fake, *first)
    _webhook(client, running)
    running_end = client.get(f"/api/v1/me/checkout/{running}", headers=auth).json()["periodEnd"]

    queued = _buy(client, auth, fake, *second)
    _webhook(client, queued)
    status = client.get(f"/api/v1/me/checkout/{queued}", headers=auth).json()

    assert datetime.fromisoformat(status["periodStart"]) == datetime.fromisoformat(running_end)
    assert status["queued"] is True  # ME-K30, on the server's clock
    assert client.get(f"/api/v1/me/checkout/{running}", headers=auth).json()["queued"] is False
    subscription = client.get("/api/v1/me/subscription", headers=auth).json()
    assert subscription["tier"] == first[0], "the month already running stays in force"
    assert subscription["periodEnd"] == status["periodEnd"], "paid access runs to the queued end"
    allowance = {"monthly_12": 12, "monthly_25": 25}[first[0]]
    assert client.get("/api/v1/me/usage", headers=auth).json()["allowance"] == allowance


def test_a_month_that_ran_out_says_when_it_ended(paying):
    """56 Subscription and Lapsed: "Ended on [date]" needs the date, and a
    learner who never paid must not read as one whose month ended."""

    client, mailer, sessions, fake = paying
    _, never = _signed_in(client, mailer)
    assert "endedAt" not in client.get("/api/v1/me/subscription", headers=never).json()

    _, auth = _signed_in(client, mailer)
    reference = _buy(client, auth, fake)
    _webhook(client, reference)
    running = client.get("/api/v1/me/subscription", headers=auth).json()
    assert running["tier"] == "monthly_12" and "endedAt" not in running

    from datetime import timedelta

    from sqlalchemy import update

    from nevo.db.models.me import MePurchase

    ended = datetime(2026, 10, 18, 9, tzinfo=UTC)

    async def lapse():
        async with sessions.begin() as session:
            await session.execute(
                update(MePurchase)
                .where(MePurchase.reference == reference)
                .values(period_start=ended - timedelta(days=31), period_end=ended)
            )

    asyncio.run(lapse())
    lapsed = client.get("/api/v1/me/subscription", headers=auth).json()

    assert lapsed["tier"] == "free"
    assert "periodEnd" not in lapsed
    assert datetime.fromisoformat(lapsed["endedAt"]) == ended
    assert lapsed["endedTier"] == "monthly_12"  # ME-K16


def test_the_top_tier_lifts_the_allowance_to_twenty_five(paying):
    client, mailer, _, fake = paying
    _, auth = _signed_in(client, mailer)

    _webhook(client, _buy(client, auth, fake, "monthly_25", ("success", 752_400, "NGN")))

    assert client.get("/api/v1/me/usage", headers=auth).json()["allowance"] == 25


def test_an_under_18_without_consent_cannot_buy(paying):
    client, mailer, _, fake = paying
    today = datetime.now(UTC).date()
    _, auth = _signed_in(client, mailer, born=date(today.year - 16, 1, 1))

    refused = client.post("/api/v1/me/checkout", headers=auth, json={"tier": "monthly_12"})

    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "upload_consent_required"
    assert fake.initialized == []


def test_a_purchase_keeps_nothing_from_the_authorization(paying):
    client, mailer, sessions, fake = paying
    _, auth = _signed_in(client, mailer)
    reference = _buy(client, auth, fake)
    _webhook(client, reference)

    from nevo.db.models.me import MePurchase

    async def row():
        async with sessions() as session:
            return await session.scalar(select(MePurchase).where(MePurchase.reference == reference))

    purchase = asyncio.run(row())
    columns = MePurchase.__table__.columns
    stored = " ".join(str(getattr(purchase, column.name)) for column in columns)
    assert "AUTH_never_on_a_purchase" not in stored
    assert "4081" not in stored


# -- Pending, Lydia 26 November ------------------------------------------------
#
# A bank transfer or USSD payment can sit pending at Paystack. The app has to
# tell "waiting on the bank" from "didn't go through", or a learner whose money
# has already left will pay twice.


def _status(client, auth, reference):
    return client.get(f"/api/v1/me/checkout/{reference}", headers=auth)


def test_a_transfer_waiting_on_the_bank_reads_pending(paying):
    client, mailer, _, fake = paying
    _, auth = _signed_in(client, mailer)
    reference = _buy(client, auth, fake, verdict=("ongoing", 268_600, "NGN"))

    waiting = _status(client, auth, reference)

    assert waiting.status_code == 200
    assert waiting.json() == {"reference": reference, "tier": "monthly_12", "status": "pending"}


def test_once_paystack_confirms_the_status_grants_the_month(paying):
    client, mailer, _, fake = paying
    _, auth = _signed_in(client, mailer)
    reference = _buy(client, auth, fake, verdict=("pending", 268_600, "NGN"))
    assert _status(client, auth, reference).json()["status"] == "pending"

    fake.verdicts[reference] = ("success", 268_600, "NGN")
    done = _status(client, auth, reference).json()

    assert done["status"] == "success" and "periodEnd" in done
    assert client.get("/api/v1/me/subscription", headers=auth).json()["tier"] == "monthly_12"
    # The webhook arriving afterwards grants nothing twice.
    assert _webhook(client, reference).status_code == 200
    assert client.get("/api/v1/me/usage", headers=auth).json()["allowance"] == 12


@pytest.mark.parametrize("verdict", ["failed", "reversed"])
def test_a_payment_that_did_not_go_through_reads_failed(paying, verdict):
    client, mailer, _, fake = paying
    _, auth = _signed_in(client, mailer)
    reference = _buy(client, auth, fake, verdict=(verdict, 268_600, "NGN"))

    assert _status(client, auth, reference).json()["status"] == "failed"


def test_a_checkout_left_without_paying_reads_abandoned_and_can_be_finished(paying):
    """Lydia, 28 November: abandoned is not failed. The page is still payable."""
    client, mailer, _, fake = paying
    _, auth = _signed_in(client, mailer)
    reference = _buy(client, auth, fake, verdict=("abandoned", 268_600, "NGN"))

    assert _status(client, auth, reference).json() == {
        "reference": reference,
        "tier": "monthly_12",
        "status": "abandoned",
        "paymentUrl": f"https://checkout.paystack.test/{reference}",
    }


def test_a_left_checkout_that_is_paid_later_is_still_granted(paying):
    client, mailer, _, fake = paying
    _, auth = _signed_in(client, mailer)
    reference = _buy(client, auth, fake, verdict=("abandoned", 268_600, "NGN"))
    assert _status(client, auth, reference).json()["status"] == "abandoned"

    fake.verdicts[reference] = ("success", 268_600, "NGN")

    assert _status(client, auth, reference).json()["status"] == "success"


def test_a_learner_cannot_see_someone_elses_payment(paying):
    client, mailer, _, fake = paying
    _, owner = _signed_in(client, mailer)
    reference = _buy(client, owner, fake)
    _, stranger = _signed_in(client, mailer)

    assert _status(client, stranger, reference).status_code == 404
    assert _status(client, owner, "ME-nope").status_code == 404


def test_a_second_checkout_while_one_waits_on_the_bank_is_asked_first(paying):
    client, mailer, _, fake = paying
    _, auth = _signed_in(client, mailer)
    reference = _buy(client, auth, fake, verdict=("ongoing", 268_600, "NGN"))
    opened = len(fake.initialized)

    again = client.post("/api/v1/me/checkout", headers=auth, json={"tier": "monthly_12"})

    assert again.status_code == 409
    assert again.json()["detail"] == {"code": "payment_pending", "reference": reference}
    assert len(fake.initialized) == opened
    # The learner chose to pay again anyway.
    anyway = client.post(
        "/api/v1/me/checkout", headers=auth, json={"tier": "monthly_12", "payAgain": True}
    )
    assert anyway.status_code == 201


def test_a_checkout_left_without_paying_is_offered_back_before_a_second(paying):
    client, mailer, _, fake = paying
    _, auth = _signed_in(client, mailer)
    reference = _buy(client, auth, fake, verdict=("abandoned", 268_600, "NGN"))
    opened = len(fake.initialized)

    again = client.post("/api/v1/me/checkout", headers=auth, json={"tier": "monthly_12"})

    assert again.status_code == 409
    assert again.json()["detail"] == {
        "code": "payment_abandoned",
        "reference": reference,
        "paymentUrl": f"https://checkout.paystack.test/{reference}",
    }
    assert len(fake.initialized) == opened
    anyway = client.post(
        "/api/v1/me/checkout", headers=auth, json={"tier": "monthly_12", "payAgain": True}
    )
    assert anyway.status_code == 201


def test_an_old_abandoned_checkout_with_no_page_kept_does_not_hold_the_next(paying):
    client, mailer, sessions, fake = paying
    _, auth = _signed_in(client, mailer)
    reference = _buy(client, auth, fake, verdict=("abandoned", 268_600, "NGN"))
    _forget_page(sessions, reference)

    again = client.post("/api/v1/me/checkout", headers=auth, json={"tier": "monthly_12"})

    assert again.status_code == 201


def _forget_page(sessions, reference):
    from sqlalchemy import update

    from nevo.db.models.me import MePurchase

    async def run():
        async with sessions.begin() as session:
            await session.execute(
                update(MePurchase)
                .where(MePurchase.reference == reference)
                .values(checkout_url=None)
            )

    asyncio.run(run())


def test_paying_twice_keeps_both_months_tells_the_learner_and_the_team(paying, monkeypatch):
    """Lydia, 28 November: no automatic refund; the learner is told, the team emailed."""
    client, mailer, sessions, fake = paying
    monkeypatch.setenv("LEAD_ALERT_RECIPIENTS", "team@nevolearning-tests.com")
    _, auth = _signed_in(client, mailer)
    left = _buy(client, auth, fake, verdict=("abandoned", 268_600, "NGN"))
    assert _status(client, auth, left).json()["status"] == "abandoned"
    second = client.post(
        "/api/v1/me/checkout", headers=auth, json={"tier": "monthly_12", "payAgain": True}
    ).json()["reference"]
    fake.verdicts[second] = ("success", 268_600, "NGN")
    _webhook(client, second)
    one_month = client.get("/api/v1/me/subscription", headers=auth).json()
    assert "doublePayment" not in one_month

    # The page called dead goes through after all.
    fake.verdicts[left] = ("success", 268_600, "NGN")
    first = _status(client, auth, left).json()

    assert first["status"] == "success" and first["paidTwice"] is True
    assert _status(client, auth, second).json()["paidTwice"] is True
    both = client.get("/api/v1/me/subscription", headers=auth).json()
    assert both["doublePayment"] == {
        "references": [second, left],
        "tier": "monthly_12",
        "periodEnd": both["periodEnd"],
    }
    span = datetime.fromisoformat(both["periodEnd"]) - datetime.fromisoformat(
        one_month["periodEnd"]
    )
    assert span.days in {28, 29, 30, 31}

    from nevo.me.billing import alert_double_payments

    assert asyncio.run(alert_double_payments(sessions, mailer)).startswith(
        "double payments alerted 1"
    )
    assert asyncio.run(alert_double_payments(sessions, mailer)).startswith(
        "double payments alerted 0"
    )
    alerts = [m for m in mailer.sent if m["to"] == "team@nevolearning-tests.com"]
    assert len(alerts) == 1 and left in alerts[0]["subject"]
    assert "nothing was refunded" in alerts[0]["text"]

    seen = client.post("/api/v1/me/subscription/double-payment/seen", headers=auth)
    assert seen.status_code == 204
    assert "doublePayment" not in client.get("/api/v1/me/subscription", headers=auth).json()


def test_paystack_being_unreachable_does_not_block_a_checkout(paying):
    client, mailer, _, fake = paying
    _, auth = _signed_in(client, mailer)
    reference = _buy(client, auth, fake)
    del fake.verdicts[reference]  # verify_transaction now raises

    assert _status(client, auth, reference).json()["status"] == "pending"
    again = client.post("/api/v1/me/checkout", headers=auth, json={"tier": "monthly_12"})
    assert again.status_code == 201


def test_a_learner_who_comes_back_is_told_their_payment_is_still_waiting(paying):
    client, mailer, _, fake = paying
    _, auth = _signed_in(client, mailer)
    reference = _buy(client, auth, fake, verdict=("ongoing", 268_600, "NGN"))

    waiting = client.get("/api/v1/me/subscription", headers=auth).json()
    assert waiting["tier"] == "free"
    assert waiting["pendingPayment"] == {"reference": reference, "tier": "monthly_12"}

    fake.verdicts[reference] = ("success", 268_600, "NGN")
    confirmed = client.get("/api/v1/me/subscription", headers=auth).json()
    assert confirmed["tier"] == "monthly_12" and "pendingPayment" not in confirmed


def test_a_checkout_left_without_paying_is_not_shown_as_waiting(paying):
    client, mailer, _, fake = paying
    _, auth = _signed_in(client, mailer)
    _buy(client, auth, fake, verdict=("abandoned", 268_600, "NGN"))

    assert "pendingPayment" not in client.get("/api/v1/me/subscription", headers=auth).json()


def test_a_payment_paystack_still_calls_waiting_stays_waiting_however_old(paying):
    """Lydia, 26 November: out of pending on Paystack's answer, never our clock."""
    client, mailer, sessions, fake = paying
    _, auth = _signed_in(client, mailer)
    reference = _buy(client, auth, fake, verdict=("ongoing", 268_600, "NGN"))

    from sqlalchemy import update

    from nevo.db.models.me import MePurchase

    async def age_it():
        async with sessions.begin() as session:
            await session.execute(
                update(MePurchase)
                .where(MePurchase.reference == reference)
                .values(created_at=datetime(2020, 1, 1, tzinfo=UTC))
            )

    asyncio.run(age_it())

    assert _status(client, auth, reference).json()["status"] == "pending"
    subscription = client.get("/api/v1/me/subscription", headers=auth).json()
    assert subscription["pendingPayment"]["reference"] == reference
    again = client.post("/api/v1/me/checkout", headers=auth, json={"tier": "monthly_12"})
    assert again.status_code == 409


def test_a_purchase_in_test_mode_is_tagged_so_it_is_never_revenue(paying):
    from sqlalchemy import select

    from nevo.db.models.me import MePurchase

    client, mailer, sessions, fake = paying
    _, auth = _signed_in(client, mailer)
    reference = _buy(client, auth, fake, verdict=("ongoing", 268_600, "NGN"))

    async def tagged():
        async with sessions() as session:
            return await session.scalar(
                select(MePurchase.test_mode).where(MePurchase.reference == reference)
            )

    # SECRET is a sk_test_ key, so this suite pays in test mode.
    assert asyncio.run(tagged()) is True
