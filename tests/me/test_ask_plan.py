"""Each /me plan's Ask Nevo allowance: what is left, which limit stops, what gives more."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

from nevo.ask_nevo.allowance import RESERVE_UNITS, Allowance
from nevo.domain.ask_nevo.vocabulary import AskNevoRole
from nevo.me import tiers
from nevo.me.ask import AskPlan

NOW = datetime(2026, 12, 16, 12, tzinfo=UTC)


def _plan(tier, *, today=0, period=0):
    return AskPlan(
        tier=tier,
        allowance=Allowance(
            role=AskNevoRole.STUDENT,
            day=date(2026, 12, 16),
            spent_units=today,
            exchanges=0,
            resets_at=NOW + timedelta(hours=11),
            daily_limit=tier.ask_units_per_day,
            month_limit=tier.ask_units_per_month,
            month_spent=period,
            month_resets_at=NOW + timedelta(days=15),
        ),
    )


def test_every_plan_has_a_day_and_a_period_and_bigger_plans_give_more():
    for tier in tiers.TIERS:
        assert 0 < tier.ask_units_per_day <= tier.ask_units_per_month
    days = [tier.ask_units_per_day for tier in tiers.TIERS]
    months = [tier.ask_units_per_month for tier in tiers.TIERS]
    assert days == sorted(days) and months == sorted(months)
    assert len(set(months)) == len(tiers.TIERS)


def test_no_paid_plan_can_spend_half_its_price_on_asking():
    # One unit is $0.000001 on Haiku 4.5 (nevo.me.tiers ASK_COST), at N1,600
    # to the dollar. A guard on raising a ceiling without doing the sum.
    for tier in (tiers.TWELVE, tiers.TWENTY_FIVE):
        most_naira = tier.ask_units_per_month / 1_000_000 * 1_600
        assert most_naira < tier.price_naira / 2


def test_a_fresh_plan_is_limited_by_the_day():
    plan = _plan(tiers.TWELVE)
    assert not plan.exhausted and plan.limit is None and plan.offer is None
    assert plan.questions_left == tiers.TWELVE.ask_units_per_day // RESERVE_UNITS
    assert plan.message() == ""


def test_the_day_runs_out_and_comes_back_tomorrow():
    plan = _plan(tiers.FREE, today=tiers.FREE.ask_units_per_day)
    assert plan.exhausted and plan.limit == "day"
    assert plan.allowance.available_again_at == plan.allowance.resets_at
    assert plan.upgrade_to is tiers.TWELVE and plan.offer == "upgrade"


def test_the_period_runs_out_and_comes_back_when_it_renews():
    plan = _plan(tiers.TWELVE, period=tiers.TWELVE.ask_units_per_month)
    assert plan.exhausted and plan.limit == "plan"
    assert plan.questions_left_today > 0
    assert plan.allowance.available_again_at == plan.allowance.month_resets_at
    assert plan.upgrade_to is tiers.TWENTY_FIVE
    assert "Full" in plan.message()


def test_no_day_is_named_while_a_refused_renewal_is_still_being_tried():
    for tier in (tiers.TWELVE, tiers.TOP):
        plan = _plan(tier, period=tier.ask_units_per_month)
        plan = replace(plan, allowance=replace(plan.allowance, month_resets_at=None))
        assert plan.limit == "plan" and plan.allowance.available_again_at is None
        assert "come back" not in plan.message() and plan.message().startswith("You've used")


def test_the_top_plan_offers_contact_not_a_bigger_plan():
    plan = _plan(tiers.TOP, period=tiers.TOP.ask_units_per_month)
    assert plan.upgrade_to is None and plan.offer == "contact"


def test_a_school_allowance_is_unchanged():
    school = Allowance(
        role=AskNevoRole.STUDENT,
        day=date(2026, 12, 16),
        spent_units=0,
        exchanges=0,
        resets_at=NOW,
    )
    assert school.daily_units == 20_000 and school.month_remaining_units is None
    assert school.remaining_units == 20_000 and not school.month_exhausted
