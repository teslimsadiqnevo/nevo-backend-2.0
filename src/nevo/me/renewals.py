"""/me: a paid month renews by itself until the learner cancels it.

Lydia, 28 December 2026: the terms say a month renews until it is cancelled.
This replaces, for /me alone, her rule of 22 November that no path charges a
stored instrument with nobody present. Schools keep that rule whole: nothing
here can reach an invoice, and tests/test_nevo_stores_no_payment_token.py
holds both halves.

Only a card can renew. A bank transfer or a USSD payment gives nothing that
can be charged again, so that month ends as it always did, with a reminder.

What keeps a learner from being charged wrongly:

* only a checkout started after renewal shipped is remembered, because an
  earlier one was made on a screen that said nothing renews;
* the amount is the plan's own price with its VAT, never one passed in;
* one attempt a day, three at most, each a purchase row written before the
  charge under a reference worked out from the month it follows. Paystack
  refuses a reference it has seen, so a run that dies half way, or two running
  at once, cannot charge twice;
* nothing is charged for a learner who cancelled, was deactivated, is waiting
  on a guardian, or has another payment still confirming.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Literal
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.consent.guardian import upload_blocked_by_consent
from nevo.core.config import get_settings
from nevo.db.models.account import User
from nevo.db.models.me import MePurchase, MeRenewal
from nevo.domain.accounts.vocabulary import UserStatus
from nevo.domain.billing.vocabulary import PaymentMethodType, PricingCurrency
from nevo.domain.payments.entities import ProviderTransaction
from nevo.me import tiers
from nevo.me.references import REFERENCE_PREFIX
from nevo.notifications import me_copy
from nevo.notifications.branding import render_email
from nevo.notifications.email import ResendEmailDelivery
from nevo.notifications.links import me_plan_url, me_tiers_url
from nevo.payments.errors import PaymentProviderRejectedError
from nevo.payments.paystack import to_minor_units
from nevo.payments.service import PaymentService
from nevo.synthetic import is_live_paystack_key

logger = logging.getLogger(__name__)

#: How long before the month ends its renewal is charged, so an hourly job
#: leaves no gap between the two months.
CHARGE_LEAD = timedelta(hours=2)
MAX_ATTEMPTS = 3
RETRY_AFTER = timedelta(hours=24)


@dataclass(frozen=True)
class RenewalView:
    """What the learner is shown about their renewal. Never the token."""

    on: bool
    tier: tiers.Tier
    card_brand: str | None
    card_last_four: str
    #: not_charged: three days passed without a charge being possible, so none
    #: will be made.
    stopped: Literal["cancelled", "card_declined", "not_charged"] | None
    #: The card was refused for the month now due, and it will be tried again.
    failed_at: datetime | None = None
    #: When the card is next charged, while it is on.
    next_charge_at: datetime | None = None


def still_trying(renewal: MeRenewal, ends: datetime | None, now: datetime) -> bool:
    """Whether the month that ended at ``ends`` may still be renewed."""

    return renewal.on and ends is not None and ends > now - MAX_ATTEMPTS * RETRY_AFTER


async def remember_card(
    session: AsyncSession, purchase: MePurchase, transaction: ProviderTransaction
) -> None:
    """Turn renewal on for a month the learner has just paid for by card.

    Paying by anything else leaves an earlier card's renewal as it was: that
    is still the last thing the learner agreed a card may be charged for.
    """

    card = transaction.authorization
    if (
        not purchase.renews
        or purchase.automatic
        or card is None
        or not card.reusable
        or card.method_type is not PaymentMethodType.CARD
    ):
        return
    learner = await session.get(User, purchase.learner_id)
    if learner is None or not learner.email:
        return
    renewal = await session.get(MeRenewal, purchase.learner_id)
    if renewal is None:
        renewal = MeRenewal(learner_id=purchase.learner_id)
        session.add(renewal)
    renewal.tier_key = purchase.tier_key
    renewal.authorization_code = card.authorization_code
    # Paystack accepts the token only with the email it was made under.
    renewal.authorization_email = transaction.customer_email or learner.email
    renewal.card_brand = card.card_brand
    renewal.card_last_four = card.last_four
    renewal.test_mode = purchase.test_mode
    renewal.cancelled_at = None
    renewal.declined_at = None


async def month_being_renewed(
    session: AsyncSession, learner_id: UUID, now: datetime
) -> MePurchase | None:
    """The month that has ended and may still be renewed.

    A refused card never cuts a learner off: they keep their plan until the
    last try has failed, which is when Lydia's last email says they are on the
    free three (S204).
    """

    renewal = await session.get(MeRenewal, learner_id)
    ends = await _paid_until(session, learner_id)
    if renewal is None or ends is None or not still_trying(renewal, ends, now):
        return None
    return await session.scalar(
        select(MePurchase)
        .where(
            MePurchase.learner_id == learner_id,
            MePurchase.status == "success",
            MePurchase.period_end == ends,
        )
        .limit(1)
    )


async def renewal_for(
    session: AsyncSession, learner_id: UUID, now: datetime | None = None
) -> RenewalView | None:
    now = now or datetime.now(UTC)
    renewal = await session.get(MeRenewal, learner_id)
    if renewal is None:
        return None
    ends = await _paid_until(session, learner_id)
    trying = still_trying(renewal, ends, now)
    failed_at = next_charge_at = None
    if trying and ends is not None:
        last = await session.scalar(
            select(MePurchase)
            .where(
                MePurchase.learner_id == learner_id,
                MePurchase.reference.startswith(_reference(learner_id, ends, 0)[:-1]),
            )
            .order_by(MePurchase.created_at.desc())
            .limit(1)
        )
        if last is None:
            next_charge_at = ends - CHARGE_LEAD
        elif last.status != "pending":
            failed_at = last.created_at
            next_charge_at = last.created_at + RETRY_AFTER
    stopped: Literal["cancelled", "card_declined", "not_charged"] | None = None
    if renewal.cancelled_at is not None:
        stopped = "cancelled"
    elif renewal.declined_at is not None:
        stopped = "card_declined"
    elif not trying:
        stopped = "not_charged"
    return RenewalView(
        on=trying,
        failed_at=failed_at,
        next_charge_at=next_charge_at,
        tier=tiers.by_key(renewal.tier_key) or tiers.FREE,
        card_brand=renewal.card_brand,
        card_last_four=renewal.card_last_four,
        stopped=stopped,
    )


async def cancel(session: AsyncSession, learner_id: UUID) -> bool:
    """Stop renewing. The month already paid for runs to its end."""

    renewal = await session.get(MeRenewal, learner_id, with_for_update=True)
    if renewal is None:
        return False
    if renewal.cancelled_at is None:
        renewal.cancelled_at = datetime.now(UTC)
    await session.commit()
    return True


async def resume(session: AsyncSession, learner_id: UUID) -> bool:
    """Undo a cancellation while the paid month still runs."""

    renewal = await session.get(MeRenewal, learner_id, with_for_update=True)
    ends = await _paid_until(session, learner_id)
    if (
        renewal is None
        or renewal.declined_at is not None
        or ends is None
        or ends <= datetime.now(UTC)
    ):
        return False
    renewal.cancelled_at = None
    await session.commit()
    return True


async def _paid_until(session: AsyncSession, learner_id: UUID) -> datetime | None:
    return await session.scalar(
        select(func.max(MePurchase.period_end)).where(
            MePurchase.learner_id == learner_id, MePurchase.status == "success"
        )
    )


def _reference(learner_id: UUID, ends: datetime, attempt: int) -> str:
    return f"{REFERENCE_PREFIX}r{ends.astimezone(UTC):%Y%m%d%H%M%S}-{learner_id.hex}-{attempt}"


async def _next_charge(
    session: AsyncSession, renewal: MeRenewal, service: PaymentService, now: datetime
) -> MePurchase | None:
    """The attempt to make now for this learner, recorded, or None."""

    client = service.client
    tier = tiers.by_key(renewal.tier_key)
    learner = await session.get(User, renewal.learner_id)
    ends = await _paid_until(session, renewal.learner_id)
    if (
        tier is None
        or tier.total_naira is None
        or learner is None
        or learner.status is not UserStatus.ACTIVE
        or ends is None
        or ends > now + CHARGE_LEAD
        or renewal.test_mode is not client.test_mode
        or (learner.synthetic and is_live_paystack_key(client.secret()))
        or await upload_blocked_by_consent(session, learner)
    ):
        return None
    prefix = _reference(learner.id, ends, 0)[:-1]
    earlier = list(
        await session.scalars(
            select(MePurchase)
            .where(MePurchase.learner_id == learner.id, MePurchase.reference.startswith(prefix))
            .order_by(MePurchase.created_at)
        )
    )
    unsettled = next((item for item in earlier if item.status == "pending"), None)
    if unsettled is not None:
        return unsettled
    waiting = await session.scalar(
        select(MePurchase.id)
        .where(MePurchase.learner_id == learner.id, MePurchase.status == "pending")
        .limit(1)
    )
    if (
        waiting is not None
        or len(earlier) >= MAX_ATTEMPTS
        or (earlier and earlier[-1].created_at + RETRY_AFTER > now)
        # Never a surprise charge weeks after the month ended, for instance
        # once a guardian's answer or an outage has cleared.
        or ends < now - MAX_ATTEMPTS * RETRY_AFTER
    ):
        return None
    purchase = MePurchase(
        learner_id=learner.id,
        tier_key=tier.key,
        amount_minor=to_minor_units(Decimal(tier.total_naira)),
        vat_minor=to_minor_units(Decimal(tier.vat_naira or 0)),
        currency=PricingCurrency.NGN.value,
        reference=_reference(learner.id, ends, len(earlier) + 1),
        status="pending",
        created_at=now,
        test_mode=client.test_mode,
        renews=True,
        automatic=True,
    )
    session.add(purchase)
    return purchase


async def _settled(service: PaymentService, reference: str) -> bool:
    """Apply what Paystack says of this charge. False if it has never seen it."""

    try:
        await service.recheck_individual(reference)
    except PaymentProviderRejectedError:
        return False
    return True


async def _charge(
    sessions: async_sessionmaker[AsyncSession],
    service: PaymentService,
    purchase: MePurchase,
    renewal: MeRenewal,
) -> str:
    """Make one recorded attempt and return where it ended up."""

    if not await _settled(service, purchase.reference):
        try:
            await service.client.charge_authorization(
                authorization_code=renewal.authorization_code,
                email=renewal.authorization_email,
                amount_minor=purchase.amount_minor,
                currency=PricingCurrency(purchase.currency),
                reference=purchase.reference,
                metadata={"purpose": "me_month_renewal", "tier": purchase.tier_key},
            )
        except PaymentProviderRejectedError as error:
            if not await _settled(service, purchase.reference):
                # Refused outright: Paystack holds no charge by this reference.
                async with sessions.begin() as session:
                    row = await session.get(MePurchase, purchase.id, with_for_update=True)
                    if row is not None and row.status == "pending":
                        row.status = "failed"
                        row.failure_reason = str(error)[:1000]
        else:
            await _settled(service, purchase.reference)
    async with sessions() as session:
        row = await session.get(MePurchase, purchase.id)
        return row.status if row is not None else "failed"


async def _tell_declined(
    delivery: object, learner: User, renewal: MeRenewal, *, last: bool
) -> None:
    if not isinstance(delivery, ResendEmailDelivery) or not learner.email:
        return
    tier = tiers.by_key(renewal.tier_key) or tiers.TWELVE
    if last:
        paragraphs = me_copy.renewal_ended_paragraphs(tier_name=tier.name)
        cta = (
            me_copy.RENEWAL_ENDED_CTA.format(tier_name=tier.name),
            me_tiers_url(delivery.frontend_base_url),
        )
    else:
        paragraphs = me_copy.renewal_declined_paragraphs(card_last_four=renewal.card_last_four)
        cta = (me_copy.RENEWAL_DECLINED_CTA, me_plan_url(delivery.frontend_base_url))
    try:
        await delivery.send(
            to=learner.email,
            subject=me_copy.RENEWAL_DECLINED_SUBJECT,
            text="\n\n".join([*paragraphs, f"{cta[0]}: {cta[1]}"]) + "\n",
            html=render_email(
                heading=me_copy.RENEWAL_DECLINED_SUBJECT,
                paragraphs=paragraphs,
                cta=cta,
            ),
        )
    except Exception:
        logger.warning("/me declined-renewal email for %s failed", learner.id, exc_info=True)


async def _forget_finished_cards(sessions: async_sessionmaker[AsyncSession], now: datetime) -> None:
    """A card is kept only while it may still be charged."""

    async with sessions.begin() as session:
        running = (
            select(MePurchase.id)
            .where(
                MePurchase.learner_id == MeRenewal.learner_id,
                MePurchase.status == "success",
                MePurchase.period_end > now,
            )
            .exists()
        )
        await session.execute(
            delete(MeRenewal).where(MeRenewal.cancelled_at.is_not(None), ~running)
        )


async def charge_due_renewals(
    sessions: async_sessionmaker[AsyncSession],
    service: PaymentService | None,
    delivery: object,
    *,
    now: datetime | None = None,
) -> str:
    """Renew every month that is ending. Run hourly."""

    if not get_settings().me_billing_enabled:
        return "skipped: ME_BILLING_ENABLED is off"
    if service is None or not service.configured:
        return "skipped: no payment provider"
    now = now or datetime.now(UTC)
    await _forget_finished_cards(sessions, now)
    async with sessions() as session:
        learner_ids = list(
            await session.scalars(
                select(MeRenewal.learner_id).where(
                    MeRenewal.cancelled_at.is_(None), MeRenewal.declined_at.is_(None)
                )
            )
        )
    renewed = declined = unknown = 0
    for learner_id in learner_ids:
        try:
            outcome = await _renew_one(sessions, service, delivery, learner_id, now)
        except Exception:
            # One learner's failure never stops the rest. The attempt is
            # recorded, so the next run asks Paystack before charging again.
            logger.exception("/me renewal for %s did not finish", learner_id)
            outcome = "pending"
        renewed += outcome == "success"
        declined += outcome == "failed"
        unknown += outcome == "pending"
    return f"renewed {renewed}, declined {declined}, still confirming {unknown}"


async def _renew_one(
    sessions: async_sessionmaker[AsyncSession],
    service: PaymentService,
    delivery: object,
    learner_id: UUID,
    now: datetime,
) -> str | None:
    try:
        async with sessions.begin() as session:
            renewal = await session.get(MeRenewal, learner_id, with_for_update=True)
            if renewal is None or not renewal.on:
                return None
            purchase = await _next_charge(session, renewal, service, now)
            if purchase is None:
                return None
            await session.flush()
            attempt = int(purchase.reference.rsplit("-", 1)[1])
            session.expunge(purchase)
            session.expunge(renewal)
    except IntegrityError:
        return None  # Another run recorded this very attempt first.
    outcome = await _charge(sessions, service, purchase, renewal)
    if outcome != "success" and outcome != "pending":
        last = attempt >= MAX_ATTEMPTS
        async with sessions.begin() as session:
            learner = await session.get(User, learner_id)
            row = await session.get(MeRenewal, learner_id, with_for_update=True)
            if last and row is not None:
                row.declined_at = now
        # The first failure and the last, not the one between.
        if learner is not None and (attempt == 1 or last):
            await _tell_declined(delivery, learner, renewal, last=last)
        return "failed"
    return outcome
