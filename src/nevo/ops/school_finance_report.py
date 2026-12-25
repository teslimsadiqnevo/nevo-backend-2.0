"""School money from retained invoice and transaction records, never provider bills.

Mutable invoice state is a current snapshot. Paid/reversed timestamps support
period flows, but processor mode and a history of every prior state do not exist.
"""

from collections import Counter, defaultdict
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.db.models.account import School
from nevo.db.models.billing import BillingLedger, Contract, Invoice, PaymentTransaction

MAX_SOURCE_ROWS = 20_000
CURRENCIES = {"NGN", "USD", "GBP"}


def _time(value: Any) -> datetime | None:
    return value.astimezone(UTC) if isinstance(value, datetime) and value.tzinfo else None


def _amount(value: Any) -> Decimal | None:
    if isinstance(value, bool):
        return None
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return result if result.is_finite() and result >= 0 else None


def _currency(row: dict[str, Any]) -> str | None:
    text = str(row.get("currency"))
    return text if text in CURRENCIES else None


def _totals(rows: list[dict[str, Any]]) -> dict[str, str]:
    totals: dict[str, Decimal] = defaultdict(Decimal)
    for row in rows:
        amount, currency = _amount(row.get("amount")), _currency(row)
        if amount is not None and currency is not None:
            totals[currency] += amount
    return {key: str(value) for key, value in sorted(totals.items())}


def _in_period(value: Any, since: datetime, cutoff: datetime) -> bool:
    at = _time(value)
    return at is not None and since <= at < cutoff


def _success(row: dict[str, Any], as_of: datetime) -> bool:
    paid = _time(row.get("paid_at"))
    return str(row.get("status")) == "success" and paid is not None and paid <= as_of


def _reversed(row: dict[str, Any], as_of: datetime) -> bool:
    at = _time(row.get("reversed_at"))
    paid = _time(row.get("paid_at"))
    return _success(row, as_of) and at is not None and paid is not None and paid <= at <= as_of


def _provider(row: dict[str, Any]) -> str:
    provider = str(row.get("provider"))
    return provider if provider in {"paystack", "manual_transfer"} else "other"


def _reconciliation(
    invoices: list[dict[str, Any]], payments: list[dict[str, Any]], as_of: datetime
) -> dict[str, Any]:
    successful = [row for row in payments if _success(row, as_of) and not _reversed(row, as_of)]
    by_invoice: dict[Any, list[dict[str, Any]]] = defaultdict(list)
    invoice_ids = {row["id"] for row in invoices}
    for row in successful:
        by_invoice[row.get("invoice_id")].append(row)
    counts = Counter(
        dict.fromkeys(
            (
                "paidWithoutMatchingPayment",
                "unpaidWithUnreversedPayment",
                "partialPaymentInvoices",
                "overpaidInvoices",
                "unallocatedSuccessfulPayments",
                "currencyMismatchInvoices",
                "amountMinorMismatchTransactions",
                "duplicateProviderReferenceGroups",
                "crossSchoolInvoiceLinks",
                "unverifiableInvoiceAmounts",
            ),
            0,
        )
    )
    for invoice in invoices:
        linked = by_invoice.get(invoice["id"], [])
        school_matched = [row for row in linked if row.get("school") == invoice.get("school")]
        counts["crossSchoolInvoiceLinks"] += len(linked) - len(school_matched)
        currency, amount = _currency(invoice), _amount(invoice.get("amount"))
        matching = [row for row in school_matched if _currency(row) == currency and currency]
        mismatch = [row for row in school_matched if row not in matching]
        counts["currencyMismatchInvoices"] += bool(mismatch)
        numeric = [_amount(row.get("amount")) for row in matching]
        complete = (
            amount is not None and currency is not None and all(v is not None for v in numeric)
        )
        if not complete or amount is None:
            counts["unverifiableInvoiceAmounts"] += 1
            continue
        total = sum((v for v in numeric if v is not None), Decimal(0))
        paid = str(invoice.get("status")) == "paid"
        counts["paidWithoutMatchingPayment"] += paid and (not matching or total < amount)
        counts["unpaidWithUnreversedPayment"] += not paid and bool(matching)
        counts["partialPaymentInvoices"] += bool(matching) and Decimal(0) < total < amount
        counts["overpaidInvoices"] += total > amount
    counts["unallocatedSuccessfulPayments"] = sum(
        row.get("invoice_id") not in invoice_ids for row in successful
    )
    references: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in payments:
        amount = _amount(row.get("amount"))
        minor = row.get("amount_minor")
        if amount is not None and _currency(row) is not None:
            counts["amountMinorMismatchTransactions"] += (
                not isinstance(minor, int)
                or isinstance(minor, bool)
                or Decimal(minor) != amount * 100
            )
        reference = row.get("provider_reference")
        if reference and _success(row, as_of):
            references[(str(row.get("provider")), str(reference))].append(row)
    counts["duplicateProviderReferenceGroups"] = sum(len(rows) > 1 for rows in references.values())
    return {
        "status": "current_snapshot" if invoices or payments else "no_evidence",
        **{key: value if invoices or payments else None for key, value in counts.items()},
        "basis": "current retained successful unreversed transactions matched to "
        "invoice/school/currency",
        "authoritativeAmountDue": None,
    }


def assemble_report(
    invoices: list[dict[str, Any]],
    payments: list[dict[str, Any]],
    ledger: list[dict[str, Any]],
    *,
    since: datetime,
    until: datetime,
    as_of: datetime,
    route: str = "all",
    class_id: UUID | None = None,
) -> dict[str, Any]:
    cutoff = min(until, as_of)
    available = route in {"all", "school"} and class_id is None
    awaiting = cutoff <= since
    if not available:
        invoices, payments, ledger = [], [], []
    raised = [
        row
        for row in invoices
        if isinstance(row.get("issued_at"), date)
        and _in_period(datetime.combine(row["issued_at"], time.min, tzinfo=UTC), since, cutoff)
    ]
    paid_invoices = [row for row in invoices if str(row.get("status")) == "paid"]
    outstanding = [row for row in invoices if str(row.get("status")) in {"pending", "overdue"}]
    grace = [
        row
        for row in outstanding
        if isinstance(row.get("access_until"), date)
        and row["access_until"] >= as_of.date()
        and (reopened := _time(row.get("reopened_at"))) is not None
        and reopened <= as_of
    ]
    overdue = [
        row
        for row in outstanding
        if isinstance(row.get("due_at"), date)
        and max(row["due_at"], row.get("access_until") or row["due_at"]) < as_of.date()
    ]
    success = [row for row in payments if _success(row, as_of)]
    reversed_rows = [row for row in success if _reversed(row, as_of)]
    paid_period = [row for row in success if _in_period(row.get("paid_at"), since, cutoff)]
    reversal_period = [
        row for row in reversed_rows if _in_period(row.get("reversed_at"), since, cutoff)
    ]
    created = [row for row in payments if _in_period(row.get("created_at"), since, cutoff)]
    gross, returned = _totals(paid_period), _totals(reversal_period)
    net = {
        currency: str(Decimal(gross.get(currency, "0")) - Decimal(returned.get(currency, "0")))
        for currency in sorted(set(gross) | set(returned))
    }
    invoice_available = available and bool(invoices)
    payment_available = available and bool(payments)
    providers = []
    for provider in ("paystack", "manual_transfer", "other"):
        group = [row for row in created if _provider(row) == provider]
        received = [row for row in paid_period if _provider(row) == provider]
        reversed_group = [row for row in reversal_period if _provider(row) == provider]
        if group or received or reversed_group:
            providers.append(
                {
                    "provider": provider,
                    "createdAttempts": len(group),
                    "successfulPayments": len(received),
                    "grossReceivedByCurrency": _totals(received),
                    "reversedPayments": len(reversed_group),
                    "reversedByCurrency": _totals(reversed_group),
                }
            )
    status = (
        "class_allocation_unavailable"
        if class_id is not None
        else "not_school_route"
        if not available
        else "observed_sources"
    )
    return {
        "from": since.isoformat(),
        "until": until.isoformat(),
        "asOf": as_of.isoformat(),
        "observedUntil": cutoff.isoformat(),
        "route": "school",
        "status": status,
        "invoices": {
            "period": {
                "status": "awaiting_period"
                if awaiting
                else status
                if not available
                else "observed_window",
                "raisedInvoices": len(raised) if invoice_available and not awaiting else None,
                "raisedByCurrency": _totals(raised) if available and not awaiting else {},
            },
            "current": {
                "status": status
                if not available
                else "current_snapshot"
                if invoices
                else "no_evidence",
                "invoices": len(invoices) if invoice_available else None,
                "paidInvoices": len(paid_invoices) if invoice_available else None,
                "outstandingInvoices": len(outstanding) if invoice_available else None,
                "overdueByDateInvoices": len(overdue) if invoice_available else None,
                "inReversalGraceInvoices": len(grace) if invoice_available else None,
                "paidByCurrency": _totals(paid_invoices),
                "outstandingByCurrency": _totals(outstanding),
            },
        },
        "payments": {
            "period": {
                "status": "awaiting_period"
                if awaiting
                else status
                if not available
                else "observed_window",
                "createdAttempts": len(created) if payment_available and not awaiting else None,
                "successfulPayments": len(paid_period)
                if payment_available and not awaiting
                else None,
                "grossReceivedByCurrency": gross if available and not awaiting else {},
                "reversedPayments": len(reversal_period)
                if payment_available and not awaiting
                else None,
                "reversedByCurrency": returned if available and not awaiting else {},
                "netFlowByCurrency": net if available and not awaiting else {},
            },
            "current": {
                "status": status
                if not available
                else "current_snapshot"
                if payments
                else "no_evidence",
                **{
                    key: sum(str(row.get("status")) == key for row in payments)
                    if payment_available
                    else None
                    for key in ("pending", "failed", "abandoned")
                },
                "successUnreversed": len(success) - len(reversed_rows)
                if payment_available
                else None,
                "successReversed": len(reversed_rows) if payment_available else None,
            },
            "byProvider": providers if not awaiting and available else [],
            "historicalMode": {
                "status": "not_recorded",
                "test": None,
                "live": None,
                "unknown": len(payments) if payment_available else None,
            },
        },
        "reconciliation": {
            "current": _reconciliation(invoices, payments, as_of),
            "billingLedger": {
                "status": "separate_unreconciled_ledger",
                "rows": len(ledger) if available else None,
                "combinedTotal": None,
            },
        },
        "coverage": {
            "periodStatus": "awaiting_period" if awaiting else "observed_window",
            "invoiceIssuePrecision": "UTC calendar date; no issue time retained",
            "invoiceStateBasis": "current mutable invoice status, not period-end receivables",
            "paymentFlowBasis": "retained transaction paid_at/reversed_at; one "
            "row per unique reference",
            "historicalProcessorMode": "not recorded on school transactions; "
            "current config cannot label history",
            "invalidMoneyRows": sum(
                _amount(row.get("amount")) is None or _currency(row) is None
                for row in invoices + payments
            )
            if available
            else None,
            "invalidReversalTiming": sum(
                _time(row.get("reversed_at")) is not None and not _reversed(row, as_of)
                for row in payments
            )
            if available
            else None,
            "invalidSuccessTiming": sum(
                str(row.get("status")) == "success" and not _success(row, as_of) for row in payments
            )
            if available
            else None,
            "sourceRowLimit": MAX_SOURCE_ROWS,
        },
        "limitations": [
            "Invoice statuses and transaction attempts are current mutable "
            "records, not a full state-transition history.",
            "School transaction test/live mode is not retained; Paystack naming "
            "does not establish live money.",
            "Gross and net flow are recorded major-currency transaction amounts, "
            "not independently verified bank receipts.",
            "Reversed transactions remain successful in the product ledger; "
            "reversed_at removes them from current unreversed matching.",
            "Recorded duplicate provider references are anomalies, not assumed "
            "duplicate bank charges; webhook rows are never counted as payments.",
            "Outstanding totals follow invoice status and do not subtract "
            "unmatched partial payments or invent an authoritative remaining balance.",
            "Overdue clocks reuse max(due_at, access_until) and the current UTC "
            "day; they do not change access or create a new grace policy.",
            "BillingLedger and product invoices have no reconciled identity "
            "link; their totals are never added together.",
            "School/class financial allocation is unavailable below the retained "
            "school; no invoice, school, payer identity or reference is exported.",
        ],
    }


async def _rows(session: AsyncSession, statement: Any) -> list[dict[str, Any]]:
    records = [
        dict(row)
        for row in (await session.execute(statement.limit(MAX_SOURCE_ROWS + 1))).mappings()
    ]
    if len(records) > MAX_SOURCE_ROWS:
        raise ValueError("report_row_limit_exceeded")
    return records


async def build_school_finance_report(
    session: AsyncSession,
    *,
    since: datetime,
    until: datetime,
    route: str = "all",
    school_id: UUID | None = None,
    class_id: UUID | None = None,
) -> dict[str, Any]:
    if (
        route not in {"all", "school", "individual", "unknown"}
        or since.tzinfo is None
        or until.tzinfo is None
        or not since < until
        or until - since > timedelta(days=366)
    ):
        raise ValueError("invalid_report_period_or_route")
    since, until = since.astimezone(UTC), until.astimezone(UTC)
    as_of = datetime.now(UTC)
    if route not in {"all", "school"} or class_id is not None:
        return assemble_report(
            [], [], [], since=since, until=until, as_of=as_of, route=route, class_id=class_id
        )
    invoice_conditions = [School.synthetic.is_(False), Invoice.created_at <= as_of]
    payment_conditions = [School.synthetic.is_(False), PaymentTransaction.created_at <= as_of]
    ledger_conditions = [School.synthetic.is_(False), BillingLedger.issued_at <= as_of]
    if school_id is not None:
        invoice_conditions.append(Invoice.school_id == school_id)
        payment_conditions.append(PaymentTransaction.school_id == school_id)
        ledger_conditions.append(Contract.school_id == school_id)
    invoices = await _rows(
        session,
        select(
            Invoice.id,
            Invoice.school_id.label("school"),
            Invoice.issued_at,
            Invoice.amount,
            Invoice.currency,
            Invoice.status,
            Invoice.due_at,
            Invoice.paid_at,
            Invoice.reopened_at,
            Invoice.access_until,
        )
        .join(School, School.id == Invoice.school_id)
        .where(*invoice_conditions),
    )
    payments = await _rows(
        session,
        select(
            PaymentTransaction.invoice_id,
            PaymentTransaction.school_id.label("school"),
            PaymentTransaction.provider,
            PaymentTransaction.provider_reference,
            PaymentTransaction.status,
            PaymentTransaction.amount,
            PaymentTransaction.amount_minor,
            PaymentTransaction.currency,
            PaymentTransaction.created_at,
            PaymentTransaction.paid_at,
            PaymentTransaction.reversed_at,
        )
        .join(School, School.id == PaymentTransaction.school_id)
        .where(*payment_conditions),
    )
    ledger = await _rows(
        session,
        select(BillingLedger.invoice_id)
        .join(Contract, Contract.contract_id == BillingLedger.contract_id)
        .join(School, School.id == Contract.school_id)
        .where(*ledger_conditions),
    )
    return assemble_report(
        invoices,
        payments,
        ledger,
        since=since,
        until=until,
        as_of=as_of,
        route=route,
        class_id=class_id,
    )
