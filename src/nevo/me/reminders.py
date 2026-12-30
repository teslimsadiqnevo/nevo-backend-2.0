"""Tell a /me learner before their paid month renews or runs out, and when it has.

A month paid by card renews (nevo.me.renewals), so that learner is told a week
ahead what will be charged and how to stop it, and is sent no lapse notice: a
refused card has an email of its own. Any other month lapses unless the
learner buys again. Lydia's ruling F (24 November 2026): two reminders.
Seven days before, because three alone is too late, and one on the day it
lapses, because without it the lapse is silent. Email only: this holds no
payment service and can charge nobody.

Who is told: a paid month that is the last the learner holds (a month bought
early and queued behind it means there is nothing to tell), not told before,
for a learner with a verified address, and neither notice while a payment the
learner has made is still confirming (harness spec section 4: a learner is never
invited to buy what they have already bought; when Paystack settles it, a
paid month queues behind and there is nothing to tell, and a failed one
leaves the next daily run to remind). Each marker is set only once its
email is sent, so a mail outage means the next run tries again.

Runs only while ME_BILLING_ENABLED is on: with checkout closed there is
nothing a reminder could ask the learner to do.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from nevo.core.config import get_settings
from nevo.db.models.account import User
from nevo.db.models.me import MePurchase, MeRenewal
from nevo.me import tiers
from nevo.me.renewals import CHARGE_LEAD
from nevo.me.usage import LAGOS
from nevo.notifications import me_copy
from nevo.notifications.branding import render_email
from nevo.notifications.email import EmailDeliveryUnavailableError, ResendEmailDelivery
from nevo.notifications.links import me_plan_url, me_tiers_url

logger = logging.getLogger(__name__)

#: How long before the month ends the first reminder goes (ruling F).
REMINDER_LEAD = timedelta(days=7)
#: How far back a lapse still counts as "today" for the second. A little over
#: a day, so a daily run that starts late does not skip a learner.
LAPSE_WINDOW = timedelta(hours=30)


def ends_on(moment: datetime) -> str:
    """The end date as a learner in Lagos would say it: 27 November 2026."""

    local = moment.astimezone(LAGOS)
    return f"{local.day} {local:%B %Y}"


def _last_month_held():
    later = aliased(MePurchase)
    return (
        select(func.count())
        .where(
            later.learner_id == MePurchase.learner_id,
            later.status == "success",
            later.period_end > MePurchase.period_end,
        )
        .scalar_subquery()
        == 0
    )


def _start_of_tomorrow(now: datetime) -> datetime:
    """Midnight starting tomorrow in Lagos, as UTC."""

    local = now.astimezone(LAGOS).replace(hour=0, minute=0, second=0, microsecond=0)
    return (local + timedelta(days=1)).astimezone(UTC)


def _no_payment_confirming() -> ColumnElement[bool]:
    confirming = aliased(MePurchase)
    return ~(
        select(confirming.id)
        .where(confirming.learner_id == MePurchase.learner_id, confirming.status == "pending")
        .exists()
    )


async def _due(session: AsyncSession, *conditions):
    return (
        await session.execute(
            select(MePurchase, User)
            .join(User, User.id == MePurchase.learner_id)
            .where(
                MePurchase.status == "success",
                User.email.is_not(None),
                User.email_confirmed_at.is_not(None),
                _last_month_held(),
                *conditions,
            )
        )
    ).all()


async def send_renewal_reminders(
    sessions: async_sessionmaker[AsyncSession],
    delivery: object,
    *,
    now: datetime | None = None,
) -> str:
    if not get_settings().me_billing_enabled:
        return "skipped: ME_BILLING_ENABLED is off"
    if not isinstance(delivery, ResendEmailDelivery):
        return "skipped: no email delivery"
    now = now or datetime.now(UTC)
    link = me_tiers_url(delivery.frontend_base_url)
    sent = {"ending": 0, "lapsed": 0}
    failed = 0

    async with sessions() as session:
        ending = await _due(
            session,
            MePurchase.reminder_sent_at.is_(None),
            # Only while the end date is still ahead (Lydia, 30 November): a
            # payment that fails on or after the day the month ends must not
            # bring a "your month is ending" email about something already
            # past. That learner gets the lapse notice instead.
            MePurchase.period_end >= _start_of_tomorrow(now),
            MePurchase.period_end <= now + REMINDER_LEAD,
            _no_payment_confirming(),
        )
        lapsed = await _due(
            session,
            MePurchase.lapse_notice_sent_at.is_(None),
            MePurchase.period_end <= now,
            MePurchase.period_end > now - LAPSE_WINDOW,
            _no_payment_confirming(),
        )
        renewing = {
            row.learner_id: row
            for row in await session.scalars(
                select(MeRenewal).where(
                    MeRenewal.learner_id.in_({learner.id for _, learner in [*ending, *lapsed]})
                )
            )
        }
        lapsed = [
            row
            for row in lapsed
            if (held := renewing.get(row[1].id)) is None or held.cancelled_at is not None
        ]
        for kind, rows in (("ending", ending), ("lapsed", lapsed)):
            for purchase, learner in rows:
                renewal = renewing.get(learner.id)
                tier = tiers.by_key(renewal.tier_key) if renewal is not None else None
                # Frame 56: the seven-day email has the button and the line
                # under it; the lapsed one has neither (ME-K25).
                cta = (me_copy.RENEWAL_CTA, link) if kind == "ending" else None
                if kind == "ending" and renewal is not None and renewal.on and tier is not None:
                    # The day the card is charged, which for a month ending just
                    # after midnight is the evening before (S212): "cancel it
                    # before then" has to come before the charge.
                    date = ends_on(purchase.period_end - CHARGE_LEAD)
                    subject = me_copy.renewing_subject(renews_on=date)
                    paragraphs = me_copy.renewing_paragraphs(
                        renews_on=date,
                        tier=tier,
                        card_last_four=renewal.card_last_four,
                    )
                    footnote = None
                    cta = (me_copy.RENEWING_CTA, me_plan_url(delivery.frontend_base_url))
                elif kind == "ending":
                    date = ends_on(purchase.period_end)
                    subject = me_copy.renewal_subject(ends_on=date)
                    paragraphs = me_copy.renewal_paragraphs(
                        first_name=learner.first_name, ends_on=date
                    )
                    footnote = me_copy.RENEWAL_FOOTNOTE
                else:
                    subject = me_copy.LAPSED_SUBJECT
                    paragraphs = me_copy.lapsed_paragraphs(first_name=learner.first_name)
                    footnote = None
                lines = [*paragraphs]
                if cta:
                    lines.append(f"{cta[0]}: {cta[1]}")
                if footnote:
                    lines.append(footnote)
                text = "\n\n".join(lines)
                try:
                    await delivery.send(
                        to=str(learner.email),
                        subject=subject,
                        text=text + "\n",
                        html=render_email(
                            heading=subject,
                            paragraphs=paragraphs,
                            cta=cta,
                            footnote=footnote,
                        ),
                    )
                except EmailDeliveryUnavailableError:
                    failed += 1
                    continue
                except Exception:
                    logger.warning("/me %s notice for %s failed", kind, purchase.id, exc_info=True)
                    failed += 1
                    continue
                if kind == "ending":
                    purchase.reminder_sent_at = now
                else:
                    purchase.lapse_notice_sent_at = now
                await session.commit()
                sent[kind] += 1
    return f"seven-day {sent['ending']}, lapsed {sent['lapsed']}, failed {failed}"
