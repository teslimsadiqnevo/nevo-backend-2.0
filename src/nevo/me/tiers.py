"""The /me tiers: what each costs and how many lessons a month it allows.

Read by the upload gate (Phase 3) and by GET /me/tiers and checkout (Phase 4),
so the prices live here and nowhere in the app.

Three lessons free, twelve at N2,499, twenty-five at N6,999, per calendar
month in Lagos time, no roll-over. Above twenty-five a learner is routed to
contact, not offered a fourth price.

Prices are before VAT (Lydia, 28 December): 7.5% goes on top, so N2,499 is
charged as N2,686 and N6,999 as N7,524, in whole naira.

N2,499 was chosen to stay under N2,500, where Paystack adds a flat N100 to its
1.5% (ruling C4, 24 November). The fee is worked out on what is charged, so
with VAT on top the flat N100 now applies: about N140 a sale, not N37.

Tier keys are neutral identifiers. What a learner reads them as is Lydia's.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from nevo.domain.billing.vat import VAT_RATE


@dataclass(frozen=True)
class Tier:
    key: str
    lessons_per_month: int
    #: Whole naira, before VAT. None for the free tier.
    price_naira: int | None
    #: What a learner reads it as (Lydia's M16, 8 Dec; ME-K7).
    name: str = ""
    #: How far back progress shows: "none" (locked), "rolling" (history_days
    #: back) or "all" (ME-K29). The rule itself is nevo.me.mastery's.
    history: Literal["none", "rolling", "all"] = "none"
    history_days: int | None = None
    #: Ask Nevo on /me, in the allowance's units (nevo.ask_nevo.allowance:
    #: one input token's worth, output at five). A day's, so one sitting
    #: cannot spend the month, and the plan period's, so the month has a
    #: ceiling on what it costs. See ASK_COST below for the sums.
    ask_units_per_day: int = 0
    ask_units_per_month: int = 0

    @property
    def total_naira(self) -> int | None:
        """What a learner is charged: the price with VAT on top, in whole naira."""

        if self.price_naira is None:
            return None
        total = Decimal(self.price_naira) * (100 + VAT_RATE) / 100
        return int(total.quantize(Decimal(1), rounding=ROUND_HALF_UP))

    @property
    def vat_naira(self) -> int | None:
        if self.price_naira is None or self.total_naira is None:
            return None
        return self.total_naira - self.price_naira


#: The rolling progress window for a tier that has one (nevo.me.mastery).
ROLLING_DAYS = 90

#: ASK_COST. Ask Nevo answers on Haiku 4.5: $1 per million input tokens and
#: $5 per million output, so one allowance unit is $0.000001 and a million
#: units is $1. A real answer, tools included, is 2,600-5,000 units (the
#: allowance holds back 4,000 before starting one). So, at most a month:
#:   Free      100,000 units, about 25 questions, at most $0.10
#:   Standard  600,000 units, about 150 questions, at most $0.60 of N2,499
#:   Full    1,500,000 units, about 400 questions, at most $1.50 of N6,999
#: and a day's share is about 5, 15 and 40 questions.
FREE = Tier(
    key="free",
    lessons_per_month=3,
    price_naira=None,
    name="Free",
    ask_units_per_day=20_000,
    ask_units_per_month=100_000,
)
TWELVE = Tier(
    key="monthly_12",
    lessons_per_month=12,
    price_naira=2_499,
    name="Standard",
    history="rolling",
    history_days=ROLLING_DAYS,
    ask_units_per_day=60_000,
    ask_units_per_month=600_000,
)
TWENTY_FIVE = Tier(
    key="monthly_25",
    lessons_per_month=25,
    price_naira=6_999,
    name="Full",
    history="all",
    ask_units_per_day=150_000,
    ask_units_per_month=1_500_000,
)

TIERS: tuple[Tier, ...] = (FREE, TWELVE, TWENTY_FIVE)
TOP = TWENTY_FIVE

#: The tier the tiers screen gives the navy button (Lydia, 6 Dec; her M12 has
#: the server name it, ME-K15). Standard until she says otherwise.
RECOMMENDED = TWELVE


def by_key(key: str) -> Tier | None:
    return next((tier for tier in TIERS if tier.key == key), None)
