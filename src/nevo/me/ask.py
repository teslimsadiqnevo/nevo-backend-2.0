"""Ask Nevo for a /me learner: what their plan allows, and what they are told.

The same Ask Nevo as a school's (nevo.ask_nevo): the same safety screen,
compliance check, conversation memory and allowance ledger. What differs is
who it is for. A /me learner has no teacher and no school, studies material
they uploaded themselves, and pays for a plan, so:

- the allowance comes from the plan (nevo.me.tiers), as a day's share and a
  ceiling for the plan period, rather than from the role;
- when it runs out the learner is told when it comes back and, below the top
  plan, which plan gives more - never pointed at a teacher they do not have;
- the lessons Nevo may read are the learner's own uploads.

Spending is recorded in the same daily ledger as everyone's
(AskNevoDailyUsage), so the period's total is the sum of its days.

The words a learner reads here were approved by Lydia on 17 Dec. Changing
them needs her approval again.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.ask_nevo.allowance import RESERVE_UNITS, Allowance, next_reset, school_day
from nevo.db.models.account import User
from nevo.db.models.ask_nevo import AskNevoDailyUsage
from nevo.domain.ask_nevo.vocabulary import AskNevoRole
from nevo.me import tiers
from nevo.me.tiers import Tier
from nevo.me.usage import LAGOS, allowance_period


@dataclass(frozen=True)
class AskPlan:
    """A /me learner's Ask Nevo allowance, with the plan it comes from."""

    tier: Tier
    allowance: Allowance

    @property
    def questions_left_today(self) -> int:
        return max(0, self.allowance.day_remaining_units // RESERVE_UNITS)

    @property
    def questions_left_this_period(self) -> int:
        month = self.allowance.month_remaining_units or 0
        return max(0, month // RESERVE_UNITS)

    @property
    def questions_left(self) -> int:
        """What can actually be asked now: the smaller of the two."""

        return max(0, self.allowance.remaining_units // RESERVE_UNITS)

    @property
    def exhausted(self) -> bool:
        return self.allowance.exhausted

    @property
    def limit(self) -> Literal["day", "plan"] | None:
        """Which allowance stopped them, so the screen can say the right thing."""

        if not self.exhausted:
            return None
        return "plan" if self.allowance.month_exhausted else "day"

    @property
    def upgrade_to(self) -> Tier | None:
        """The next plan up, which allows more asking; None on the top plan."""

        bigger = [t for t in tiers.TIERS if t.ask_units_per_month > self.tier.ask_units_per_month]
        return min(bigger, key=lambda t: t.ask_units_per_month) if bigger else None

    @property
    def offer(self) -> Literal["upgrade", "contact"] | None:
        if not self.exhausted:
            return None
        return "upgrade" if self.upgrade_to is not None else "contact"

    def message(self) -> str:
        """What a learner reads when asking has run out (Lydia, approved 17 Dec)."""

        if not self.exhausted:
            return ""
        upgrade = self.upgrade_to
        again = self.allowance.available_again_at
        if again is None:
            # A refused renewal is still being tried, so no day is true (S212).
            # Lydia's own lines without their date, until she writes this one.
            if upgrade is not None:
                return (
                    "You've used this month's questions on your plan. "
                    f"{upgrade.name} gives you more."
                )
            return "You've used this month's questions. If you need more, get in touch."
        when = again.astimezone(LAGOS)
        if self.limit == "day":
            return (
                "You've asked all the questions you can today. Ask Nevo is back "
                f"{when.strftime('%A morning')}. Your lessons are all still here."
            )
        if upgrade is not None:
            return (
                "You've used this month's questions on your plan. They come back on "
                f"{when.strftime('%-d %B')}, or {upgrade.name} gives you more."
            )
        return (
            "You've used this month's questions. They come back on "
            f"{when.strftime('%-d %B')}. If you need more, get in touch."
        )


async def ask_plan(session: AsyncSession, user: User, now: datetime | None = None) -> AskPlan:
    """What this learner's plan lets them ask, today and this period."""

    now = now or datetime.now(UTC)
    tier, start, end = await allowance_period(session, user, now)
    day = school_day(now)
    today = await session.scalar(
        select(AskNevoDailyUsage).where(
            AskNevoDailyUsage.actor_user_id == user.id,
            AskNevoDailyUsage.usage_date == day,
        )
    )
    # Whole Lagos days: a period that starts mid-afternoon counts that
    # morning's asking too. Errs towards the learner's plan, never against
    # the cost ceiling by more than a part of one day.
    period_spent = await session.scalar(
        select(func.coalesce(func.sum(AskNevoDailyUsage.units_spent), 0)).where(
            AskNevoDailyUsage.actor_user_id == user.id,
            AskNevoDailyUsage.usage_date >= school_day(start),
            *([AskNevoDailyUsage.usage_date < school_day(end)] if end is not None else []),
        )
    )
    return AskPlan(
        tier=tier,
        allowance=Allowance(
            role=AskNevoRole.STUDENT,
            day=day,
            spent_units=today.units_spent if today else 0,
            exchanges=today.exchanges if today else 0,
            resets_at=next_reset(now),
            daily_limit=tier.ask_units_per_day,
            month_limit=tier.ask_units_per_month,
            month_spent=int(period_spent or 0),
            month_resets_at=end,
        ),
    )
