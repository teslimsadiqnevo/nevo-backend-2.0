"""/me: a month paid by card renews until the learner cancels it.

Lydia, 28 December 2026. What matters most here is every way a learner must
not be charged.
"""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select, update

from tests.integration.test_me_billing import (  # noqa: F401 - paying is a fixture
    FakePaystack,
    _buy,
    _signed_in,
    _webhook,
    paying,
)
from tests.integration.test_me_identity import URL

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]


class RenewingPaystack:
    """The fake, with the one call a renewal adds."""

    def __init__(self, client, fake: FakePaystack) -> None:
        self.charges: list[dict] = []
        self.answer = "success"
        self.fake = fake
        self.service = client.app.state.payment_service
        provider = self.service.client
        verify = provider.verify_transaction

        async def charge_authorization(**kwargs):
            from nevo.payments.errors import (
                PaymentProviderRejectedError,
                PaymentProviderUnavailableError,
            )

            self.charges.append(kwargs)
            if self.answer == "refused":
                raise PaymentProviderRejectedError("Invalid authorization")
            if self.answer == "lost":  # charged, and the answer never arrives
                fake.verdicts[kwargs["reference"]] = ("success", kwargs["amount_minor"], "NGN")
                raise PaymentProviderUnavailableError
            fake.verdicts[kwargs["reference"]] = (self.answer, kwargs["amount_minor"], "NGN")

        async def verify_transaction(reference, *, secret=None):
            from nevo.payments.errors import PaymentProviderRejectedError

            if reference not in fake.verdicts:
                raise PaymentProviderRejectedError("Transaction reference not found")
            return await verify(reference, secret=secret)

        provider.charge_authorization = charge_authorization
        provider.verify_transaction = verify_transaction

    def run(self, sessions, mailer, *, now=None) -> str:
        from nevo.me.renewals import charge_due_renewals

        return asyncio.run(charge_due_renewals(sessions, self.service, mailer, now=now))


@pytest.fixture
def renewing(paying):  # noqa: F811
    client, mailer, sessions, fake = paying

    # Another test's learner must not be swept up here.
    async def clear():
        from nevo.db.models.me import MeRenewal

        async with sessions.begin() as session:
            await session.execute(update(MeRenewal).values(cancelled_at=datetime.now(UTC)))

    asyncio.run(clear())
    return client, mailer, sessions, fake, RenewingPaystack(client, fake)


def _paid(client, mailer, fake, tier="monthly_12", kobo=268_600):
    email, auth = _signed_in(client, mailer)
    _webhook(client, _buy(client, auth, fake, tier, ("success", kobo, "NGN")))
    return email, auth


def _end_the_month(sessions, email, *, ends_in=timedelta(minutes=30)):
    from nevo.db.models.account import User
    from nevo.db.models.me import MePurchase

    ends = datetime.now(UTC) + ends_in

    async def run():
        async with sessions.begin() as session:
            learner = await session.scalar(select(User.id).where(User.email == email))
            await session.execute(
                update(MePurchase)
                .where(MePurchase.learner_id == learner)
                .values(period_start=ends - timedelta(days=30), period_end=ends)
            )

    asyncio.run(run())
    return ends


def _subscription(client, auth):
    return client.get("/api/v1/me/subscription", headers=auth).json()


def test_a_month_paid_by_card_says_it_renews_and_never_shows_the_token(renewing):
    client, mailer, _, fake, _ = renewing
    _, auth = _paid(client, mailer, fake)

    answer = client.get("/api/v1/me/subscription", headers=auth)

    assert answer.json()["autoRenews"] is True
    renewal = answer.json()["renewal"]
    assert renewal.pop("nextChargeAt") < answer.json()["periodEnd"]
    assert renewal == {
        "tier": "monthly_12",
        "totalNaira": 2686,
        "cardBrand": "visa",
        "cardLastFour": "4081",
    }
    assert "AUTH" not in answer.text


def test_the_month_renews_once_with_vat_and_leaves_no_gap(renewing):
    client, mailer, sessions, fake, paystack = renewing
    email, auth = _paid(client, mailer, fake)
    ends = _end_the_month(sessions, email)

    assert paystack.run(sessions, mailer).startswith("renewed 1")
    assert paystack.run(sessions, mailer).startswith("renewed 0")

    assert len(paystack.charges) == 1
    assert paystack.charges[0]["amount_minor"] == 268_600
    after = _subscription(client, auth)
    assert after["tier"] == "monthly_12" and after["autoRenews"] is True
    assert timedelta(days=27) < datetime.fromisoformat(after["periodEnd"]) - ends
    assert "doublePayment" not in after


def test_a_month_with_time_left_is_not_charged(renewing):
    client, mailer, sessions, fake, paystack = renewing
    email, _ = _paid(client, mailer, fake)
    _end_the_month(sessions, email, ends_in=timedelta(days=2))

    paystack.run(sessions, mailer)

    assert paystack.charges == []


def test_a_cancelled_month_is_kept_to_its_end_and_never_charged(renewing):
    client, mailer, sessions, fake, paystack = renewing
    email, auth = _paid(client, mailer, fake)

    for _ in range(2):
        assert (
            client.post("/api/v1/me/subscription/renewal/cancel", headers=auth).status_code == 204
        )

    held = _subscription(client, auth)
    assert held["tier"] == "monthly_12" and held["autoRenews"] is False
    assert held["renewal"]["stopped"] == "cancelled"
    _end_the_month(sessions, email)
    paystack.run(sessions, mailer)
    assert paystack.charges == []

    # Once the month has run out the card is not kept.
    _end_the_month(sessions, email, ends_in=-timedelta(minutes=1))
    paystack.run(sessions, mailer)
    assert "renewal" not in _subscription(client, auth)


def test_a_cancellation_can_be_undone_while_the_month_runs(renewing):
    client, mailer, sessions, fake, paystack = renewing
    email, auth = _paid(client, mailer, fake)
    client.post("/api/v1/me/subscription/renewal/cancel", headers=auth)

    resumed = client.post("/api/v1/me/subscription/renewal/resume", headers=auth)

    assert resumed.status_code == 204
    assert _subscription(client, auth)["autoRenews"] is True
    _end_the_month(sessions, email)
    assert paystack.run(sessions, mailer).startswith("renewed 1")


def test_a_learner_with_nothing_to_renew_is_told_so(renewing):
    client, mailer, _, _, _ = renewing
    _, auth = _signed_in(client, mailer)

    cancel = client.post("/api/v1/me/subscription/renewal/cancel", headers=auth)
    resume = client.post("/api/v1/me/subscription/renewal/resume", headers=auth)

    assert cancel.json()["detail"]["code"] == "nothing_to_cancel"
    assert resume.json()["detail"]["code"] == "renewal_not_resumable"


def test_a_charge_whose_answer_was_lost_is_not_made_again(renewing):
    client, mailer, sessions, fake, paystack = renewing
    email, auth = _paid(client, mailer, fake)
    _end_the_month(sessions, email)
    paystack.answer = "lost"

    paystack.run(sessions, mailer)
    paystack.answer = "success"
    assert paystack.run(sessions, mailer).startswith("renewed 1")

    assert len(paystack.charges) == 1
    assert _subscription(client, auth)["tier"] == "monthly_12"


@pytest.mark.parametrize("answer", ["failed", "refused"])
def test_a_declined_card_is_tried_three_days_running_then_left(renewing, answer):
    client, mailer, sessions, fake, paystack = renewing
    email, auth = _paid(client, mailer, fake)
    _end_the_month(sessions, email)
    paystack.answer = answer
    start = datetime.now(UTC)

    for hours in (0, 1, 25, 49, 60, 97):
        paystack.run(sessions, mailer, now=start + timedelta(hours=hours))

    assert len(paystack.charges) == 3
    assert len({charge["reference"] for charge in paystack.charges}) == 3
    after = _subscription(client, auth)
    assert after["autoRenews"] is False and after["renewal"]["stopped"] == "card_declined"
    told = [m for m in mailer.sent if m["to"] == email and "could not renew" in m["subject"]]
    assert len(told) == 2
    first, last = (m["text"].split("\n\n") for m in told)
    assert first[:2] == [
        "We could not charge your card ending 4081, so your Nevo month has not renewed. "
        "Your lessons are all still here.",
        "We will try again tomorrow, or you can pay now from Your Nevo month.",
    ]
    assert first[2].startswith("Pay now: ") and first[2].strip().endswith("/me/plan")
    assert last[:2] == [
        "We will not try this card again. Your Standard month has ended, so you are on the "
        "free three lessons a month for now.",
        "Your lessons and your progress are still here, and you can start Standard again "
        "whenever you are ready.",
    ]
    assert last[2].startswith("Start Standard again: ")


def test_a_failed_renewal_ends_on_the_free_plan_and_nothing_is_taken_away(renewing):
    """Lydia, 28 December: free three a month, never a suspension."""

    client, mailer, sessions, fake, paystack = renewing
    email, auth = _paid(client, mailer, fake)
    # Tried as the month ended, and not paid for by the last try.
    start = _end_the_month(sessions, email, ends_in=-timedelta(minutes=1))
    paystack.answer = "failed"
    for hours in (0, 25, 49):
        paystack.run(sessions, mailer, now=start + timedelta(minutes=1, hours=hours))
    assert len(paystack.charges) == 3

    after = _subscription(client, auth)
    assert after["tier"] == "free" and after["autoRenews"] is False
    assert client.get("/api/v1/me/usage", headers=auth).json()["allowance"] == 3
    for path in ("/api/v1/lessons", "/api/v1/me/mastery", "/api/v1/me/progress"):
        assert client.get(path, headers=auth).status_code == 200, path


def test_a_refused_card_keeps_the_plan_until_the_last_try(renewing):
    """S204: a failed renewal never cuts access while it is still being tried."""

    client, mailer, sessions, fake, paystack = renewing
    email, auth = _paid(client, mailer, fake)
    ends = _end_the_month(sessions, email)
    waiting = _subscription(client, auth)["renewal"]
    assert datetime.fromisoformat(waiting["nextChargeAt"]) == ends - timedelta(hours=2)
    assert "paymentFailedAt" not in waiting

    ends = _end_the_month(sessions, email, ends_in=-timedelta(minutes=1))
    paystack.answer = "failed"
    paystack.run(sessions, mailer)
    trying = _subscription(client, auth)
    assert trying["tier"] == "monthly_12" and trying["autoRenews"] is True
    assert "endedAt" not in trying
    failed = datetime.fromisoformat(trying["renewal"]["paymentFailedAt"])
    again = datetime.fromisoformat(trying["renewal"]["nextChargeAt"])
    assert again - failed == timedelta(hours=24)
    usage = client.get("/api/v1/me/usage", headers=auth).json()
    assert usage["allowance"] == 12 and usage["resetsAt"] is None

    async def asking():
        from nevo.db.models.account import User
        from nevo.me.ask import ask_plan

        async with sessions() as session:
            learner = await session.scalar(select(User).where(User.email == email))
            return await ask_plan(session, learner)

    allowance = asyncio.run(asking()).allowance
    assert allowance.month_resets_at is None and allowance.available_again_at is not None

    paystack.answer = "success"
    paystack.run(sessions, mailer, now=again + timedelta(minutes=1))
    after = _subscription(client, auth)
    assert after["tier"] == "monthly_12" and "paymentFailedAt" not in after["renewal"]


def test_a_month_nobody_could_charge_for_stops_saying_it_renews(renewing):
    client, mailer, sessions, fake, _ = renewing
    email, auth = _paid(client, mailer, fake)
    _end_the_month(sessions, email, ends_in=-timedelta(days=3, minutes=1))

    after = _subscription(client, auth)
    assert after["tier"] == "free" and after["autoRenews"] is False
    assert after["renewal"]["stopped"] == "not_charged"
    assert "nextChargeAt" not in after["renewal"]


def test_paying_by_transfer_does_not_renew(renewing):
    from nevo.domain.billing.vocabulary import PaymentMethodType

    client, mailer, sessions, fake, paystack = renewing
    provider = paystack.service.client
    verify = provider.verify_transaction

    async def by_transfer(reference, *, secret=None):
        paid = await verify(reference, secret=secret)
        return replace(
            paid,
            authorization=replace(
                paid.authorization, method_type=PaymentMethodType.DIRECT_DEBIT, reusable=False
            ),
        )

    provider.verify_transaction = by_transfer
    email, auth = _paid(client, mailer, fake)

    held = _subscription(client, auth)
    assert held["tier"] == "monthly_12"
    assert held["autoRenews"] is False and "renewal" not in held
    _end_the_month(sessions, email)
    paystack.run(sessions, mailer)
    assert paystack.charges == []


def test_a_checkout_from_before_renewal_does_not_start_one(renewing):
    from nevo.db.models.me import MePurchase

    client, mailer, sessions, fake, _ = renewing
    _, auth = _signed_in(client, mailer)
    reference = _buy(client, auth, fake, "monthly_12", ("success", 268_600, "NGN"))

    async def older():
        async with sessions.begin() as session:
            await session.execute(
                update(MePurchase).where(MePurchase.reference == reference).values(renews=False)
            )

    asyncio.run(older())
    _webhook(client, reference)

    assert _subscription(client, auth)["autoRenews"] is False


def test_a_deactivated_learner_is_not_charged(renewing):
    from nevo.db.models.account import User
    from nevo.domain.accounts.vocabulary import UserStatus

    client, mailer, sessions, fake, paystack = renewing
    email, _ = _paid(client, mailer, fake)
    _end_the_month(sessions, email)

    async def deactivate():
        async with sessions.begin() as session:
            await session.execute(
                update(User)
                .where(User.email == email)
                .values(status=UserStatus.DEACTIVATED, deactivated_at=datetime.now(UTC))
            )

    asyncio.run(deactivate())
    paystack.run(sessions, mailer)

    assert paystack.charges == []


def test_a_card_saved_in_test_mode_is_never_charged_live(renewing):
    from nevo.db.models.me import MeRenewal

    client, mailer, sessions, fake, paystack = renewing
    email, _ = _paid(client, mailer, fake)
    _end_the_month(sessions, email)

    async def other_mode():
        async with sessions.begin() as session:
            await session.execute(
                update(MeRenewal)
                .where(MeRenewal.cancelled_at.is_(None))
                .values(test_mode=~MeRenewal.test_mode)
            )

    asyncio.run(other_mode())
    paystack.run(sessions, mailer)

    assert paystack.charges == []


def test_the_week_ahead_email_says_what_will_be_charged_and_how_to_stop_it(renewing):
    from nevo.me.reminders import send_renewal_reminders

    client, mailer, sessions, fake, _ = renewing
    email, _ = _paid(client, mailer, fake)
    _end_the_month(sessions, email, ends_in=timedelta(days=5))

    asyncio.run(send_renewal_reminders(sessions, mailer))

    message = next(m for m in mailer.sent if m["to"] == email and "renews on" in m["subject"])
    renews_on = message["subject"].removeprefix("Your Nevo month renews on ")
    assert message["text"].split("\n\n")[:2] == [
        f"Your Nevo month renews on {renews_on}. We will charge ₦2,686 to your card ending "
        "4081, which is ₦2,499 plus ₦187 VAT.",
        "If you do not want it to renew, cancel it in Your Nevo month before then, and you "
        "keep the month you have already paid for.",
    ]
    assert "Nothing renews on its own" not in message["text"]


def test_the_purchase_records_its_vat(renewing):
    from nevo.db.models.account import User
    from nevo.db.models.me import MePurchase

    client, mailer, sessions, fake, _ = renewing
    email, _ = _paid(client, mailer, fake, "monthly_25", 752_400)

    async def read():
        async with sessions() as session:
            return (
                await session.execute(
                    select(MePurchase.amount_minor, MePurchase.vat_minor, func.now())
                    .join(User, User.id == MePurchase.learner_id)
                    .where(User.email == email)
                )
            ).one()

    amount, vat, _ = asyncio.run(read())
    assert (amount, vat) == (752_400, 52_500)
