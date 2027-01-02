"""Purchases are source records; test mode and current access stay explicit."""

import asyncio
import json
from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql

from nevo.ops import individual_finance_report as report
from tests.ops.test_learning_outcomes import postgres as postgres_fixture

postgres = postgres_fixture
SINCE = datetime(2026, 12, 1, tzinfo=UTC)
UNTIL = datetime(2026, 12, 20, tzinfo=UTC)
AS_OF = datetime(2026, 12, 24, tzinfo=UTC)


def purchase(person=None, **values):
    return {
        "id": uuid4(),
        "student": person or uuid4(),
        "status": "success",
        "tier_key": "monthly_12",
        "amount_minor": 249900,
        "currency": "NGN",
        "test_mode": False,
        "created_at": SINCE,
        "paid_at": SINCE + timedelta(days=1),
        "period_start": SINCE + timedelta(days=1),
        "period_end": datetime(2027, 1, 2, tzinfo=UTC),
        "double_paid_at": None,
        **values,
    }


def cohort(count=5, **values):
    return [purchase(**values) for _ in range(count)]


def assembled(rows=(), *, since=SINCE, until=UNTIL, as_of=AS_OF):
    return report.assemble_report(list(rows), since=since, until=until, as_of=as_of)


def test_empty_is_missing_not_zero_money_or_access():
    body = assembled()
    assert body["purchases"]["status"] == "no_evidence"
    assert body["purchases"]["paymentsInPeriod"]["paidMonths"] is None
    assert body["entitlements"]["activePaidLearners"] is None
    assert body["reconciliation"]["providerSettlement"] is None


def test_live_minor_units_and_current_period_are_source_backed_without_identifiers():
    rows = cohort()
    body = assembled(rows)
    paid = body["purchases"]["paymentsInPeriod"]
    assert paid["paidMonths"] == 5
    assert paid["byMode"] == [
        {"mode": "live", "paidMonths": 5, "amountMinorByCurrency": {"NGN": 1249500}}
    ]
    assert paid["amountMinorByCurrency"] is None
    assert body["entitlements"]["activePaidLearners"] == 5
    assert body["entitlements"]["effectiveTiers"] == [{"tier": "monthly_12", "learners": 5}]
    assert body["entitlements"]["currentAsOf"] == AS_OF.isoformat()
    text = json.dumps(body)
    assert str(rows[0]["student"]) not in text and str(rows[0]["id"]) not in text


def test_test_and_unknown_modes_are_not_added_into_live_revenue():
    rows = cohort() + cohort(test_mode=True) + cohort(test_mode=None)
    modes = assembled(rows)["purchases"]["paymentsInPeriod"]["byMode"]
    assert [row["mode"] for row in modes] == ["live", "test", "unknown"]
    assert all(row["amountMinorByCurrency"] == {"NGN": 1249500} for row in modes)


def test_one_person_with_many_purchases_does_not_clear_the_floor():
    body = assembled([purchase(uuid4())] * 20)
    assert body["purchases"]["suppressed"]
    assert body["purchases"]["paymentsInPeriod"]["byMode"] == []
    assert body["entitlements"]["activePaidLearners"] is None
    assert body["reconciliation"]["successfulPurchases"] is None


@pytest.mark.parametrize("small_cell", ["status", "mode", "currency", "period", "tier"])
def test_small_partition_hides_the_whole_cross_section_family(small_cell):
    rows = cohort(6)
    if small_cell == "status":
        rows[0].update(status="failed", period_start=None, period_end=None, paid_at=None)
    elif small_cell == "mode":
        rows[0]["test_mode"] = True
    elif small_cell == "currency":
        rows[0]["currency"] = "USD"
    elif small_cell == "period":
        rows[0].update(period_start=SINCE - timedelta(days=60), period_end=SINCE)
    else:
        rows[0]["tier_key"] = "monthly_25"
    body = assembled(rows)
    assert all(body[key]["suppressed"] for key in ("purchases", "entitlements", "reconciliation"))
    assert body["purchases"]["checkoutsCreatedInPeriod"]["started"] is None
    assert body["entitlements"]["effectiveTiers"] == []


def test_join_duplicates_are_removed_but_two_paid_replacement_months_are_kept():
    rows = cohort()
    repeated = assembled(rows + rows)
    assert repeated["purchases"]["paymentsInPeriod"]["paidMonths"] == 5
    assert repeated["reconciliation"]["duplicateRowsExcluded"] == 5
    replacements = [
        purchase(
            row["student"],
            double_paid_at=SINCE + timedelta(days=2),
            period_start=row["period_end"],
            period_end=datetime(2027, 2, 2, tzinfo=UTC),
        )
        for row in rows
    ]
    body = assembled(rows + replacements)
    assert body["purchases"]["paymentsInPeriod"]["paidMonths"] == 10
    assert body["entitlements"]["activePaidLearners"] == 5
    assert body["entitlements"]["periodsByMode"][0]["queuedPeriods"] == 5
    assert body["reconciliation"]["doublePaidFlags"] == 5
    assert body["purchases"]["refunds"] is None


def test_paid_in_window_includes_checkout_created_before_window():
    rows = cohort(created_at=SINCE - timedelta(days=10))
    body = assembled(rows)
    assert body["purchases"]["checkoutsCreatedInPeriod"]["started"] is None
    assert body["purchases"]["paymentsInPeriod"]["paidMonths"] == 5


def test_future_window_has_no_period_zeros_but_current_access_remains_available():
    body = assembled(cohort(), since=AS_OF + timedelta(days=1), until=AS_OF + timedelta(days=30))
    assert body["purchases"]["status"] == "awaiting_period"
    assert body["purchases"]["paymentsInPeriod"]["paidMonths"] is None
    assert body["purchases"]["checkoutsCreatedInPeriod"]["started"] is None
    assert body["entitlements"]["activePaidLearners"] == 5
    assert body["observedUntil"] == AS_OF.isoformat()


def test_lapsed_and_queued_only_are_distinct_from_active():
    ended = cohort(
        created_at=SINCE - timedelta(days=35),
        paid_at=SINCE - timedelta(days=34),
        period_start=SINCE - timedelta(days=34),
        period_end=SINCE - timedelta(days=4),
    )
    queued = cohort(period_start=AS_OF + timedelta(days=2), period_end=AS_OF + timedelta(days=33))
    access = assembled(ended + queued)["entitlements"]
    assert access["lapsedPaidLearners"] == access["queuedOnlyLearners"] == 5
    assert access["activePaidLearners"] == 0


def test_legacy_overlapping_plans_choose_one_highest_active_tier_like_runtime():
    rows = cohort()
    rows += [purchase(row["student"], tier_key="monthly_25") for row in rows]
    access = assembled(rows)["entitlements"]
    assert access["activePaidLearners"] == 5
    assert access["effectiveTiers"] == [{"tier": "monthly_25", "learners": 5}]
    assert access["periodsByMode"][0]["activePeriods"] == 10


def test_invalid_amount_and_period_are_unavailable_not_zero_value():
    rows = cohort(amount_minor=-1, period_start=AS_OF, period_end=SINCE)
    body = assembled(rows)
    assert body["purchases"]["paymentsInPeriod"]["invalidAmountRows"] == 5
    assert body["purchases"]["paymentsInPeriod"]["byMode"][0]["amountMinorByCurrency"] == {}
    assert body["entitlements"]["invalidPeriodLearners"] == 5


def test_missing_payment_time_cannot_be_assigned_to_a_reporting_period():
    body = assembled(cohort(paid_at=None))
    assert body["purchases"]["paymentsInPeriod"]["paidMonths"] is None
    assert body["purchases"]["paymentsInPeriod"]["successfulWithoutPaidAt"] is None
    assert body["reconciliation"]["successfulWithoutPaidAt"] == 5
    assert body["entitlements"]["activePaidLearners"] == 5


def test_currencies_keep_their_own_minor_unit_totals():
    body = assembled(cohort() + cohort(currency="USD", amount_minor=123))
    modes = body["purchases"]["paymentsInPeriod"]["byMode"]
    assert modes[0]["amountMinorByCurrency"] == {"NGN": 1249500, "USD": 615}


def test_calendar_endpoints_and_effective_snapshot_are_not_rebuilt_as_thirty_days():
    began = datetime(2026, 1, 31, tzinfo=UTC)
    ended = datetime(2026, 2, 28, tzinfo=UTC)
    rows = cohort(created_at=began, paid_at=began, period_start=began, period_end=ended)
    body = assembled(
        rows, since=began, until=began + timedelta(days=1), as_of=datetime(2026, 2, 14, tzinfo=UTC)
    )
    assert body["entitlements"]["activePaidLearners"] == 5
    assert body["purchases"]["paymentsInPeriod"]["paidMonths"] == 5


def test_public_boundaries_normalize_aware_offsets_to_utc():
    offset = timezone(timedelta(hours=1))
    body = assembled(
        cohort(),
        since=SINCE.astimezone(offset),
        until=UNTIL.astimezone(offset),
        as_of=AS_OF.astimezone(offset),
    )
    assert body["from"] == SINCE.isoformat()
    assert body["entitlements"]["currentAsOf"] == AS_OF.isoformat()


class Session:
    def __init__(self, rows=()):
        self.rows, self.statements = list(rows), []

    async def execute(self, query):
        self.statements.append(query)
        return SimpleNamespace(mappings=lambda: iter(self.rows))


@pytest.mark.parametrize(
    "options",
    [{"route": "school"}, {"route": "unknown"}, {"school_id": uuid4()}, {"class_id": uuid4()}],
)
async def test_school_scope_never_falls_back_to_platform_individual_data(options):
    session = Session(cohort())
    body = await report.build_individual_finance_report(
        session, since=SINCE, until=UNTIL, **options
    )
    assert body["purchases"]["status"] == "not_applicable_to_school_cohort"
    assert session.statements == []


@pytest.mark.parametrize(
    "since,until,route",
    [
        (SINCE.replace(tzinfo=None), UNTIL, "all"),
        (UNTIL, SINCE, "all"),
        (SINCE, SINCE + timedelta(days=367), "all"),
        (SINCE, UNTIL, "broken"),
    ],
)
async def test_invalid_period_and_route_are_rejected(since, until, route):
    with pytest.raises(ValueError):
        await report.build_individual_finance_report(
            Session(), since=since, until=until, route=route
        )


async def test_query_is_bounded_and_does_not_select_payment_secrets():
    session = Session()
    await report.build_individual_finance_report(session, since=SINCE, until=UNTIL)
    sql = str(
        session.statements[0].compile(
            dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
        )
    )
    assert "LIMIT 20001" in sql
    assert "users.synthetic IS false" in sql
    assert "users.retention_purged_at IS NULL" in sql
    for private in (
        "provider_reference",
        "failure_reason",
        "checkout_url",
        "replaces_reference",
        "email",
    ):
        assert private not in sql


async def test_source_cap_returns_error_instead_of_truncated_totals():
    with pytest.raises(ValueError, match="report_row_limit_exceeded"):
        await report.build_individual_finance_report(
            Session([{}] * (report.MAX_SOURCE_ROWS + 1)), since=SINCE, until=UNTIL
        )


@pytest.mark.integration
def test_real_sql_filters_synthetic_purged_school_and_staff_accounts(postgres):
    async def scenario():
        from nevo.db.models.account import School, User
        from nevo.db.models.me import MePurchase

        async with postgres() as session:
            token = uuid4().hex[:10]
            school = School(
                name="Individual finance fixture",
                school_code=token,
                school_url_slug="individual-money-" + token,
            )
            session.add(school)
            await session.flush()
            users = [
                User(
                    role="student",
                    account_type="individual",
                    auth_method="pin",
                    first_name="Private",
                    status="active",
                    synthetic=False,
                )
                for _ in range(5)
            ]
            users += [
                User(
                    role="student",
                    account_type="individual",
                    auth_method="pin",
                    first_name="Private",
                    status="active",
                    synthetic=True,
                ),
                User(
                    role="student",
                    account_type="individual",
                    auth_method="pin",
                    first_name="Private",
                    status="active",
                    synthetic=False,
                    retention_purged_at=AS_OF,
                ),
                User(
                    role="student",
                    account_type="school",
                    school_id=school.id,
                    auth_method="pin",
                    first_name="Private",
                    status="active",
                    synthetic=False,
                ),
                User(
                    role="teacher",
                    account_type="individual",
                    auth_method="pin",
                    first_name="Private",
                    status="active",
                    synthetic=False,
                ),
            ]
            session.add_all(users)
            await session.flush()
            for user in users:
                session.add(
                    MePurchase(
                        learner_id=user.id,
                        tier_key="monthly_12",
                        amount_minor=249900,
                        currency="NGN",
                        reference="individual-finance-" + uuid4().hex,
                        status="success",
                        test_mode=False,
                        created_at=SINCE,
                        paid_at=SINCE + timedelta(days=1),
                        period_start=SINCE + timedelta(days=1),
                        period_end=datetime.now(UTC) + timedelta(days=1),
                    )
                )
            await session.flush()
            body = await report.build_individual_finance_report(session, since=SINCE, until=UNTIL)
            assert body["purchases"]["paymentsInPeriod"]["paidMonths"] == 5
            assert body["purchases"]["paymentsInPeriod"]["byMode"][0]["amountMinorByCurrency"] == {
                "NGN": 1249500
            }
            assert body["entitlements"]["activePaidLearners"] == 5
            assert "Private" not in json.dumps(body)
            await session.rollback()

    asyncio.run(scenario())
