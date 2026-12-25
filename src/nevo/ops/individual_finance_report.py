"""Individual purchases and current access, without reconstructing payment history.

The purchase row is a checkout record, not a webhook-attempt ledger. Its stored
paid period is authoritative; a second genuinely paid checkout keeps its month.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.db.models.account import User
from nevo.db.models.me import MePurchase
from nevo.me import tiers
from nevo.transformation_metrics.service import REPORTING_FLOOR

MAX_SOURCE_ROWS = 20_000
ROUTES = {"all", "individual", "school", "unknown"}
STATUSES = ("pending", "success", "failed", "abandoned")
MODES = ("live", "test", "unknown")


def _time(value: Any) -> datetime | None:
    return value.astimezone(UTC) if isinstance(value, datetime) and value.tzinfo else None


def _mode(row: dict[str, Any]) -> str:
    return (
        "test"
        if row.get("test_mode") is True
        else "live"
        if row.get("test_mode") is False
        else "unknown"
    )


def _amount(row: dict[str, Any]) -> tuple[str, int] | None:
    amount, currency = row.get("amount_minor"), row.get("currency")
    if (
        type(amount) is not int
        or amount < 0
        or not isinstance(currency, str)
        or len(currency) != 3
        or not currency.isascii()
        or not currency.isalpha()
        or not currency.isupper()
    ):
        return None
    return currency, amount


def _amounts(rows: list[dict[str, Any]]) -> dict[str, int]:
    result: dict[str, int] = defaultdict(int)
    for row in rows:
        amount = _amount(row)
        if amount is not None:
            currency, quantity = amount
            result[currency] += quantity
    return dict(sorted(result.items()))


def _valid_period(row: dict[str, Any]) -> bool:
    began, ended = _time(row.get("period_start")), _time(row.get("period_end"))
    return began is not None and ended is not None and began < ended


def assemble_report(
    rows: list[dict[str, Any]],
    *,
    since: datetime,
    until: datetime,
    as_of: datetime,
    unavailable: str | None = None,
) -> dict[str, Any]:
    since, until, as_of = (moment.astimezone(UTC) for moment in (since, until, as_of))
    cutoff = min(until, as_of)
    awaiting = since >= cutoff
    # A SELECT of this table has one row per checkout. Guard accidental join
    # repetition without conflating separately paid replacement checkouts.
    deduped: dict[Any, dict[str, Any]] = {}
    duplicates: list[dict[str, Any]] = []
    for row in rows:
        if row["id"] in deduped:
            duplicates.append(row)
        else:
            deduped[row["id"]] = row
    current = [
        row
        for row in deduped.values()
        if (created := _time(row.get("created_at"))) is not None and created <= as_of
    ]
    created_in_period = [row for row in current if since <= row["created_at"] < cutoff]
    successes = [row for row in current if row.get("status") == "success"]
    paid_in_period = [
        row
        for row in successes
        if (paid := _time(row.get("paid_at"))) is not None and since <= paid < cutoff
    ]
    missing_paid = [row for row in successes if _time(row.get("paid_at")) is None]
    double_paid = [
        row
        for row in successes
        if (flagged := _time(row.get("double_paid_at"))) is not None and flagged <= as_of
    ]
    invalid_amount = [row for row in paid_in_period if _amount(row) is None]
    statuses = {
        f"{state}Now": [row for row in created_in_period if row.get("status") == state]
        for state in STATUSES
    }
    modes = {mode: [row for row in paid_in_period if _mode(row) == mode] for mode in MODES}
    people: dict[Any, list[dict[str, Any]]] = defaultdict(list)
    for row in successes:
        people[row["student"]].append(row)
    states: dict[str, set[Any]] = defaultdict(set)
    effective: dict[str, set[Any]] = defaultdict(set)
    period_modes: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for person, purchases in people.items():
        valid = [row for row in purchases if _valid_period(row)]
        active = [row for row in valid if row["period_start"] <= as_of < row["period_end"]]
        queued = [row for row in valid if row["period_start"] > as_of]
        ended = [row for row in valid if row["period_end"] <= as_of]
        states["learnersWithSuccessfulPeriods"].add(person)
        if len(valid) != len(purchases):
            states["invalidPeriodLearners"].add(person)
        if active:
            states["activePaidLearners"].add(person)
            best = max(
                (tiers.by_key(str(row.get("tier_key"))) or tiers.FREE for row in active),
                key=lambda tier: tier.lessons_per_month,
            )
            effective[best.key].add(person)
        elif ended:
            states["lapsedPaidLearners"].add(person)
        elif queued:
            states["queuedOnlyLearners"].add(person)
        for label, selected in (
            ("activePeriods", active),
            ("queuedPeriods", queued),
            ("endedPeriods", ended),
        ):
            for row in selected:
                period_modes[(_mode(row), label)].append(row)
    groups = [
        {row["student"] for row in selected}
        for selected in (
            created_in_period,
            paid_in_period,
            missing_paid,
            invalid_amount,
            duplicates,
            *statuses.values(),
            *modes.values(),
            *period_modes.values(),
            double_paid,
        )
    ]
    currencies: dict[tuple[str, str], set[Any]] = defaultdict(set)
    for row in paid_in_period:
        if (amount := _amount(row)) is not None:
            currencies[(_mode(row), amount[0])].add(row["student"])
    groups.extend([*states.values(), *effective.values(), *currencies.values()])
    hidden = any(0 < len(group) < REPORTING_FLOOR for group in groups)
    usable = not hidden and unavailable is None
    period_status = unavailable or (
        "awaiting_period"
        if awaiting
        else "suppressed"
        if hidden
        else "observed"
        if created_in_period or paid_in_period
        else "no_evidence"
    )
    snapshot_status = unavailable or (
        "suppressed" if hidden else "current_snapshot" if current else "no_evidence"
    )
    period_usable = usable and not awaiting
    count_names = (
        "learnersWithSuccessfulPeriods",
        "activePaidLearners",
        "lapsedPaidLearners",
        "queuedOnlyLearners",
        "invalidPeriodLearners",
    )
    return {
        "from": since.isoformat(),
        "until": until.isoformat(),
        "asOf": as_of.isoformat(),
        "observedUntil": cutoff.isoformat(),
        "purchases": {
            "status": period_status,
            "suppressed": hidden,
            "checkoutsCreatedInPeriod": {
                "started": len(created_in_period) if period_usable and created_in_period else None,
                **{
                    name: len(selected) if period_usable and created_in_period else None
                    for name, selected in statuses.items()
                },
            },
            "paymentsInPeriod": {
                "paidMonths": len(paid_in_period) if period_usable and paid_in_period else None,
                "amountMinorByCurrency": None,
                "byMode": [
                    {
                        "mode": mode,
                        "paidMonths": len(selected),
                        "amountMinorByCurrency": _amounts(selected),
                    }
                    for mode, selected in modes.items()
                    if selected
                ]
                if period_usable
                else [],
                "successfulWithoutPaidAt": None,
                "invalidAmountRows": len(invalid_amount)
                if period_usable and paid_in_period
                else None,
            },
            "refunds": None,
            "reversals": None,
        },
        "entitlements": {
            "status": snapshot_status,
            "suppressed": hidden,
            "currentAsOf": as_of.isoformat(),
            **{name: len(states[name]) if usable and successes else None for name in count_names},
            "effectiveTiers": [
                {"tier": tier, "learners": len(persons)}
                for tier, persons in sorted(effective.items())
            ]
            if usable
            else [],
            "periodsByMode": [
                {
                    "mode": mode,
                    **{
                        label: len(period_modes[(mode, label)])
                        for label in ("activePeriods", "queuedPeriods", "endedPeriods")
                    },
                }
                for mode in MODES
                if any(
                    period_modes[(mode, label)]
                    for label in ("activePeriods", "queuedPeriods", "endedPeriods")
                )
            ]
            if usable
            else [],
        },
        "reconciliation": {
            "status": snapshot_status,
            "suppressed": hidden,
            "successfulPurchases": len(successes) if usable and current else None,
            "distinctPaymentRecords": len(successes) if usable and current else None,
            "doublePaidFlags": len(double_paid) if usable and current else None,
            "successfulWithoutPaidAt": len(missing_paid) if usable and successes else None,
            "duplicateRowsExcluded": len(duplicates) if usable and current else None,
            "providerSettlement": None,
            "refundCoverage": "not_captured",
        },
        "coverage": {
            "reportingFloor": REPORTING_FLOOR,
            "sourceRowLimit": MAX_SOURCE_ROWS,
            "periodStatus": "awaiting_period" if awaiting else "observed_window",
            "route": "individual",
            "historicalMode": "stored purchase test_mode only",
            "amountBasis": (
                "integer minor units by currency and stored mode; no currency conversion"
            ),
            "entitlementBasis": (
                "highest current active tier using retained successful periods across modes"
            ),
            "checkoutStatusBasis": (
                "current mutable status of period-created checkouts; not event-time "
                "transition history"
            ),
        },
        "limitations": [
            "Only currently individual, non-synthetic, non-purged students without a "
            "school are included; earlier account transfers are not reconstructed.",
            "Payment periods use stored calendar-month endpoints, not a fixed thirty- "
            "day assumption.",
            "Test payments are separate from live amounts and are never revenue; "
            "unknown mode is not assigned from current configuration.",
            "Entitlement follows the existing runtime across successful modes; mode "
            "period counts are not additive learner counts.",
            "Paid month counts are retained successful checkout records, not webhook "
            "deliveries or unique learners.",
            "Separately paid replacement checkouts retain both months; the double-paid "
            "flag is not an automatic refund or a duplicated webhook charge.",
            "No provider settlement, individual refund or reversal lifecycle is "
            "captured by this source; school reversals do not establish individual "
            "refunds.",
            "Current checkout state and current access do not reconstruct historical "
            "account entitlement or failed-status transition dates.",
        ],
    }


async def build_individual_finance_report(
    session: AsyncSession,
    *,
    since: datetime,
    until: datetime,
    route: str = "all",
    school_id: UUID | None = None,
    class_id: UUID | None = None,
) -> dict[str, Any]:
    if (
        route not in ROUTES
        or since.tzinfo is None
        or until.tzinfo is None
        or not since < until
        or until - since > timedelta(days=366)
    ):
        raise ValueError("invalid_report_period_or_route")
    since, until = since.astimezone(UTC), until.astimezone(UTC)
    as_of = datetime.now(UTC)
    if route not in {"all", "individual"} or school_id is not None or class_id is not None:
        return assemble_report(
            [], since=since, until=until, as_of=as_of, unavailable="not_applicable_to_school_cohort"
        )
    purchase = MePurchase
    query = (
        select(
            purchase.id,
            purchase.learner_id.label("student"),
            purchase.status,
            purchase.tier_key,
            purchase.amount_minor,
            purchase.currency,
            purchase.test_mode,
            purchase.created_at,
            purchase.paid_at,
            purchase.period_start,
            purchase.period_end,
            purchase.double_paid_at,
        )
        .join(User, User.id == purchase.learner_id)
        .where(
            User.role == "student",
            User.account_type == "individual",
            User.school_id.is_(None),
            User.synthetic.is_(False),
            User.retention_purged_at.is_(None),
            purchase.created_at <= as_of,
        )
        .limit(MAX_SOURCE_ROWS + 1)
    )
    rows = [dict(row) for row in (await session.execute(query)).mappings()]
    if len(rows) > MAX_SOURCE_ROWS:
        raise ValueError("report_row_limit_exceeded")
    return assemble_report(rows, since=since, until=until, as_of=as_of)
