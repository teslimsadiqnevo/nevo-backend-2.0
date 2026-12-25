"""Invoice state, recorded cash flows and reconciliation are different evidence."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql

from nevo.ops import school_finance_report as report
from tests.ops.test_learning_outcomes import postgres as postgres_fixture

postgres = postgres_fixture
SINCE = datetime(2026, 12, 1, tzinfo=UTC)
UNTIL = datetime(2026, 12, 20, tzinfo=UTC)
AS_OF = datetime(2026, 12, 24, tzinfo=UTC)
SCHOOL = uuid4()


def invoice(**values):
    return {
        "id": uuid4(),
        "school": SCHOOL,
        "amount": Decimal("100"),
        "currency": "NGN",
        "issued_at": SINCE.date(),
        "due_at": (SINCE + timedelta(days=7)).date(),
        "status": "pending",
        "paid_at": None,
        "reopened_at": None,
        "access_until": None,
        **values,
    }


def payment(**values):
    return {
        "school": SCHOOL,
        "invoice_id": None,
        "amount": Decimal("100"),
        "amount_minor": 10000,
        "currency": "NGN",
        "provider": "paystack",
        "provider_reference": uuid4().hex,
        "status": "success",
        "created_at": SINCE,
        "paid_at": SINCE + timedelta(days=1),
        "reversed_at": None,
        **values,
    }


def assembled(invoices=(), payments=(), ledger=(), **values):
    return report.assemble_report(
        list(invoices),
        list(payments),
        list(ledger),
        **{"since": SINCE, "until": UNTIL, "as_of": AS_OF, **values},
    )


def test_empty_sources_do_not_invent_money_or_exact_remaining_due():
    body = assembled()
    assert body["invoices"]["current"]["status"] == "no_evidence"
    assert body["payments"]["period"]["grossReceivedByCurrency"] == {}
    assert body["reconciliation"]["current"]["authoritativeAmountDue"] is None
    assert body["payments"]["historicalMode"]["live"] is None


def test_period_issue_counts_and_current_invoice_state_are_separate():
    body = assembled([invoice(status="paid", paid_at=AS_OF - timedelta(hours=1))])
    assert body["invoices"]["period"]["raisedInvoices"] == 1
    assert body["invoices"]["current"]["paidInvoices"] == 1
    assert body["invoices"]["current"]["paidByCurrency"] == {"NGN": "100"}
    assert body["reconciliation"]["current"]["paidWithoutMatchingPayment"] == 1


def test_flow_dates_use_paid_and_reversed_times_not_attempt_creation():
    body = assembled(payments=[payment(created_at=SINCE - timedelta(days=20))])
    assert body["payments"]["period"]["createdAttempts"] == 0
    assert body["payments"]["period"]["successfulPayments"] == 1
    assert body["payments"]["period"]["grossReceivedByCurrency"] == {"NGN": "100"}


def test_reversal_of_an_older_payment_is_negative_flow_without_new_receipt():
    row = payment(
        paid_at=SINCE - timedelta(days=1),
        created_at=SINCE - timedelta(days=3),
        reversed_at=SINCE + timedelta(days=2),
    )
    body = assembled(payments=[row])
    assert body["payments"]["period"]["successfulPayments"] == 0
    assert body["payments"]["period"]["reversedPayments"] == 1
    assert body["payments"]["period"]["netFlowByCurrency"] == {"NGN": "-100"}
    assert body["payments"]["current"]["successReversed"] == 1
    assert body["payments"]["current"]["successUnreversed"] == 0


def test_reversal_does_not_count_as_a_second_payment_or_unreversed_match():
    inv = invoice()
    row = payment(invoice_id=inv["id"], reversed_at=SINCE + timedelta(days=3))
    body = assembled([inv], [row])
    assert body["payments"]["period"]["grossReceivedByCurrency"] == {"NGN": "100"}
    assert body["payments"]["period"]["netFlowByCurrency"] == {"NGN": "0"}
    assert body["reconciliation"]["current"]["unpaidWithUnreversedPayment"] == 0


def test_future_and_invalid_reversal_dates_do_not_remove_observed_payment():
    rows = [
        payment(reversed_at=AS_OF + timedelta(days=1)),
        payment(reversed_at=SINCE - timedelta(days=1)),
    ]
    body = assembled(payments=rows)
    assert body["payments"]["current"]["successUnreversed"] == 2
    assert body["coverage"]["invalidReversalTiming"] == 2


def test_future_success_is_not_received_money():
    body = assembled(payments=[payment(paid_at=AS_OF + timedelta(days=1))])
    assert body["payments"]["period"]["grossReceivedByCurrency"] == {}
    assert body["coverage"]["invalidSuccessTiming"] == 1


def test_currency_totals_never_convert_or_add_billing_ledger():
    body = assembled(
        [invoice(), invoice(amount="10.25", currency="USD")],
        [payment(currency="GBP", amount="2.5", amount_minor=250)],
        [{"invoice_id": uuid4()}],
    )
    assert body["invoices"]["period"]["raisedByCurrency"] == {"NGN": "100", "USD": "10.25"}
    assert body["payments"]["period"]["grossReceivedByCurrency"] == {"GBP": "2.5"}
    assert body["reconciliation"]["billingLedger"]["rows"] == 1
    assert body["reconciliation"]["billingLedger"]["combinedTotal"] is None


def test_partial_payments_do_not_rewrite_invoice_balance():
    inv = invoice()
    body = assembled([inv], [payment(invoice_id=inv["id"], amount="40", amount_minor=4000)])
    assert body["reconciliation"]["current"]["partialPaymentInvoices"] == 1
    assert body["reconciliation"]["current"]["unpaidWithUnreversedPayment"] == 1
    assert body["invoices"]["current"]["outstandingByCurrency"] == {"NGN": "100"}
    assert body["reconciliation"]["current"]["authoritativeAmountDue"] is None


def test_overpayments_currency_mismatch_and_minor_mismatch_remain_anomalies():
    inv, second = invoice(), invoice()
    rows = [
        payment(invoice_id=inv["id"], amount="110", amount_minor=10000),
        payment(invoice_id=second["id"], currency="USD"),
    ]
    checks = assembled([inv, second], rows)["reconciliation"]["current"]
    assert checks["overpaidInvoices"] == 1
    assert checks["currencyMismatchInvoices"] == 1
    assert checks["amountMinorMismatchTransactions"] == 1


def test_cross_school_links_are_not_matched_and_unallocated_payments_stay_visible():
    inv = invoice(status="paid", paid_at=SINCE)
    rows = [payment(invoice_id=inv["id"], school=uuid4()), payment()]
    checks = assembled([inv], rows)["reconciliation"]["current"]
    assert checks["crossSchoolInvoiceLinks"] == 1
    assert checks["paidWithoutMatchingPayment"] == 1
    assert checks["unallocatedSuccessfulPayments"] == 1


def test_duplicate_provider_references_are_flagged_without_assuming_duplicate_banks():
    rows = [payment(provider_reference="private-ref"), payment(provider_reference="private-ref")]
    body = assembled(payments=rows)
    assert body["reconciliation"]["current"]["duplicateProviderReferenceGroups"] == 1
    assert body["payments"]["period"]["successfulPayments"] == 2
    assert "private-ref" not in json.dumps(body)


def test_unknown_providers_are_normalized_but_not_merged_for_duplicate_detection():
    rows = [
        payment(provider="private-one", provider_reference="same"),
        payment(provider="private-two", provider_reference="same"),
    ]
    body = assembled(payments=rows)
    assert body["payments"]["byProvider"][0]["provider"] == "other"
    assert body["reconciliation"]["current"]["duplicateProviderReferenceGroups"] == 0
    assert "private-one" not in json.dumps(body)


def test_grace_clock_uses_retained_access_date_and_current_utc_day():
    in_grace = invoice(reopened_at=AS_OF - timedelta(days=1), access_until=AS_OF.date())
    elapsed = invoice(access_until=(AS_OF - timedelta(days=1)).date(), reopened_at=SINCE)
    body = assembled([in_grace, elapsed])
    assert body["invoices"]["current"]["inReversalGraceInvoices"] == 1
    assert body["invoices"]["current"]["overdueByDateInvoices"] == 1


def test_future_window_awaits_period_but_retains_express_current_state():
    body = assembled(
        [invoice()], [payment()], since=AS_OF + timedelta(days=1), until=AS_OF + timedelta(days=7)
    )
    assert body["invoices"]["period"]["status"] == "awaiting_period"
    assert body["invoices"]["period"]["raisedInvoices"] is None
    assert body["payments"]["period"]["successfulPayments"] is None
    assert body["payments"]["period"]["netFlowByCurrency"] == {}
    assert body["invoices"]["current"]["invoices"] == 1
    assert body["observedUntil"] == AS_OF.isoformat()


def test_private_identifiers_and_unknown_currency_are_never_exported():
    inv = invoice(currency="private-currency")
    body = assembled([inv], [payment(invoice_id=inv["id"])])
    encoded = json.dumps(body)
    assert str(inv["id"]) not in encoded and str(SCHOOL) not in encoded
    assert "private-currency" not in encoded
    assert body["coverage"]["invalidMoneyRows"] == 1


class Session:
    def __init__(self, sources=None):
        self.sources = iter(sources if sources is not None else [[], [], []])
        self.statements = []

    async def execute(self, statement):
        self.statements.append(statement)
        return SimpleNamespace(mappings=lambda: iter(next(self.sources)))


@pytest.mark.parametrize(
    "options,status",
    [
        ({"class_id": uuid4()}, "class_allocation_unavailable"),
        ({"route": "individual"}, "not_school_route"),
        ({"route": "unknown"}, "not_school_route"),
    ],
)
async def test_no_unscoped_reads_when_school_money_cannot_be_attributed(options, status):
    session = Session()
    body = await report.build_school_finance_report(session, since=SINCE, until=UNTIL, **options)
    assert body["status"] == status
    assert session.statements == []
    assert body["invoices"]["current"]["invoices"] is None


@pytest.mark.parametrize(
    "since,until,route",
    [
        (SINCE.replace(tzinfo=None), UNTIL, "all"),
        (UNTIL, SINCE, "all"),
        (SINCE, SINCE + timedelta(days=367), "all"),
        (SINCE, UNTIL, "bad"),
    ],
)
async def test_invalid_scope_refused(since, until, route):
    with pytest.raises(ValueError):
        await report.build_school_finance_report(Session(), since=since, until=until, route=route)


async def test_source_overflow_is_not_partial_success():
    with pytest.raises(ValueError, match="report_row_limit_exceeded"):
        await report.build_school_finance_report(
            Session([[{}] * (report.MAX_SOURCE_ROWS + 1)]), since=SINCE, until=UNTIL
        )


async def test_queries_are_bounded_and_never_select_private_payment_payloads():
    session = Session()
    await report.build_school_finance_report(session, since=SINCE, until=UNTIL, school_id=uuid4())
    assert len(session.statements) == 3
    for statement in session.statements:
        text = str(statement.compile(dialect=postgresql.dialect())).lower()
        assert "limit" in text and "synthetic is false" in text
        for token in (
            "pdf_url",
            "school_name_at_issue",
            "billing_address",
            "authorization_url",
            "last_error",
            "webhook",
        ):
            assert token not in text


@pytest.mark.integration
def test_real_sql_scopes_synthetic_exclusion_mode_and_reversal(postgres):
    async def scenario():
        from nevo.db.models.account import School
        from nevo.db.models.billing import Invoice, PaymentTransaction

        async with postgres() as session:
            schools = [
                School(
                    name="Private",
                    school_code=uuid4().hex,
                    school_url_slug=uuid4().hex,
                    synthetic=index == 2,
                )
                for index in range(3)
            ]
            session.add_all(schools)
            await session.flush()
            for index, school in enumerate(schools):
                inv = Invoice(
                    school_id=school.id,
                    invoice_number=uuid4().hex,
                    issued_at=SINCE.date(),
                    due_at=SINCE.date(),
                    amount=100,
                    currency="NGN",
                    status="pending",
                    pdf_url="private://invoice",
                    created_at=SINCE,
                )
                session.add(inv)
                await session.flush()
                session.add(
                    PaymentTransaction(
                        school_id=school.id,
                        invoice_id=inv.id,
                        reference=uuid4().hex,
                        provider_reference="private-ref",
                        amount=100,
                        amount_minor=10000,
                        currency="NGN",
                        status="success",
                        paid_at=SINCE + timedelta(days=1),
                        reversed_at=SINCE + timedelta(days=2) if index == 0 else None,
                        created_at=SINCE,
                    )
                )
            await session.commit()
            all_report = await report.build_school_finance_report(session, since=SINCE, until=UNTIL)
            assert all_report["invoices"]["period"]["raisedInvoices"] == 2
            assert all_report["payments"]["period"]["successfulPayments"] == 2
            assert all_report["payments"]["period"]["reversedPayments"] == 1
            assert all_report["payments"]["period"]["netFlowByCurrency"] == {"NGN": "100.00"}
            filtered = await report.build_school_finance_report(
                session, since=SINCE, until=UNTIL, school_id=schools[0].id
            )
            assert filtered["invoices"]["current"]["invoices"] == 1
            assert filtered["payments"]["current"]["successReversed"] == 1
            assert filtered["payments"]["historicalMode"] == {
                "status": "not_recorded",
                "test": None,
                "live": None,
                "unknown": 1,
            }
            encoded = json.dumps(filtered)
            assert "private-ref" not in encoded and "private://" not in encoded
            assert str(schools[0].id) not in encoded

    asyncio.run(scenario())
