"""All three formats preserve permissions, suppressed cells and measurement meaning."""

from datetime import date
from html.parser import HTMLParser
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.exc import SQLAlchemyError

from nevo.api import ops_money_obligations as api
from nevo.api.dependencies import database_session
from nevo.ops.dashboard.money_obligations import render, term_report
from nevo.ops.dashboard.shell import Period

KEY = "phase-three-functional-test-ops-key-more-than-thirty-two-characters"
PATHS = [
    "/api/ops/money-obligations",
    "/api/ops/money-obligations/report.md",
    "/api/ops/media-usage/view/money-obligations",
]


def example():
    stamp = "2026-12-25T07:00:00+00:00"
    school = {
        "asOf": stamp,
        "observedUntil": stamp,
        "invoices": {
            "period": {"status": "observed", "raisedInvoices": 5},
            "current": {
                "status": "current_snapshot",
                "invoices": 5,
                "outstandingByCurrency": {"NGN": "10000.00"},
            },
        },
        "payments": {
            "period": {"status": "observed", "netFlowByCurrency": {"NGN": "-200.00"}},
            "current": {},
            "historicalMode": {"status": "not_recorded"},
        },
        "reconciliation": {"current": {}, "billingLedger": {}},
        "limitations": ["Historical school payment mode is unknown."],
    }
    individual = {
        "asOf": stamp,
        "observedUntil": stamp,
        "purchases": {
            "status": "suppressed",
            "suppressed": True,
            "checkoutsCreatedInPeriod": {"started": None},
            "paymentsInPeriod": {"byMode": []},
        },
        "entitlements": {
            "status": "suppressed",
            "suppressed": True,
            "activePaidLearners": None,
            "effectiveTiers": [],
            "periodsByMode": [],
        },
        "reconciliation": {"status": "suppressed", "suppressed": True},
        "limitations": ["Test purchases are not revenue."],
    }
    obligations = {
        "asOf": stamp,
        "observedUntil": stamp,
        "retention": {
            "latestJob": {"status": "succeeded", "staleAfterHours": 26},
            "routes": [{"route": "individual", "current": {}, "receipts": {}}],
        },
        "rights": {"routes": [{"route": "individual", "period": {}, "current": {}}]},
        "consent": {
            "automaticCrossBorderRequestEnabled": False,
            "routes": [
                {
                    "route": "individual",
                    "current": {
                        "states": [
                            {
                                "consentType": "data_processing",
                                "consentStatus": "confirmed",
                                "records": 5,
                            }
                        ]
                    },
                    "period": {},
                }
            ],
        },
        "incidentRegister": {"status": "not_implemented", "records": None, "history": None},
        "limitations": ["A resolved request does not prove delivery."],
    }
    return {
        "period": {
            "from": "2026-12-01T00:00:00+00:00",
            "untilExclusive": "2026-12-26T00:00:00+00:00",
            "timezone": "UTC",
        },
        "filters": {"route": "all", "schoolId": None, "classId": None},
        "schoolFinance": school,
        "individualFinance": individual,
        "obligations": obligations,
        "currentPaymentConfiguration": {"status": "configured", "mode": "test", "asOf": stamp},
        "interpretation": ["Unavailable is not zero."],
    }


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("OPS_REPORT_KEY", KEY)
    data = example()
    monkeypatch.setattr(
        api, "PaystackSettings", lambda: SimpleNamespace(mode="test", secret_key=object())
    )
    reporters = []
    for name, key in (
        ("build_individual_finance_report", "individualFinance"),
        ("build_school_finance_report", "schoolFinance"),
        ("build_obligations_report", "obligations"),
    ):
        reporter = AsyncMock(return_value=data[key])
        monkeypatch.setattr(api, name, reporter)
        reporters.append(reporter)

    async def db():
        yield SimpleNamespace()

    app = FastAPI()
    app.include_router(api.router)
    app.dependency_overrides[database_session] = db
    with TestClient(app) as http:
        yield SimpleNamespace(http=http, reporters=reporters, data=data)


@pytest.mark.parametrize("path", PATHS)
def test_every_format_requires_ops_access_before_data_reads(client, path):
    for headers in ({}, {"X-Nevo-Ops-Key": "wrong"}, {"Authorization": "Bearer teacher-token"}):
        assert client.http.get(path, headers=headers).status_code == 401
    for reporter in client.reporters:
        reporter.assert_not_awaited()


def test_html_json_and_export_preserve_the_same_suppression(client):
    headers = {"X-Nevo-Ops-Key": KEY}
    for path in PATHS:
        response = client.http.get(path, headers=headers)
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        assert KEY not in response.text
    body = client.http.get(PATHS[2], headers=headers).text
    assert "Too few to report" in body
    assert "Learning outcomes" in body and "Narration rate" in body
    assert "System health" in body and "Learning and engagement" in body
    assert "major currency units" in body and "minor units" in body
    assert "-200.00" in body
    assert "Incident register readiness" in body
    assert 'href="/api/ops/money-obligations/report.md?' in body
    exported = client.http.get(PATHS[1], headers=headers).text
    assert "Too few to report" in exported
    assert "Active paid-period learners: 0" not in exported
    assert "Authoritative records: 0" not in exported
    assert "current snapshot as of: 2026-12-25T07:00:00+00:00" in exported


@pytest.mark.parametrize(
    "query",
    [
        "?route=unknown",
        "?classId=invalid",
        "?from=2026-01-02&until=2026-01-01",
        "?from=2020-01-01&until=2026-12-24",
    ],
)
def test_bad_filters_are_rejected_without_reading(client, query):
    assert client.http.get(PATHS[0] + query, headers={"X-Nevo-Ops-Key": KEY}).status_code == 422
    client.reporters[0].assert_not_awaited()


def test_individual_route_cannot_select_a_school_cohort(client):
    response = client.http.get(
        f"{PATHS[0]}?route=individual&schoolId={uuid4()}", headers={"X-Nevo-Ops-Key": KEY}
    )
    assert response.status_code == 422
    client.reporters[0].assert_not_awaited()


def test_source_overflow_is_not_partial_success(client):
    client.reporters[1].side_effect = ValueError("report_row_limit_exceeded")
    response = client.http.get(PATHS[0], headers={"X-Nevo-Ops-Key": KEY})
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "money_obligations_report_too_large"
    client.reporters[2].assert_not_awaited()


def test_source_errors_do_not_leak_private_diagnostics(client):
    client.reporters[0].side_effect = SQLAlchemyError("private test connection diagnostic")
    response = client.http.get(PATHS[0], headers={"X-Nevo-Ops-Key": KEY})
    assert response.status_code == 503
    assert "private test connection" not in response.text


class TableWidths(HTMLParser):
    def __init__(self):
        super().__init__()
        self.headers, self.cells, self.spanning = 0, 0, False
        self.mismatches = []

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.headers = 0
        elif tag == "tr":
            self.cells, self.spanning = 0, False
        elif tag == "th":
            self.headers += 1
        elif tag == "td":
            self.cells += 1
            self.spanning |= any(name == "colspan" for name, _ in attrs)

    def handle_endtag(self, tag):
        if tag == "tr" and self.cells and not self.spanning and self.cells != self.headers:
            self.mismatches.append((self.headers, self.cells))


def test_populated_tables_match_headers_and_untrusted_labels_are_escaped():
    data = example()
    period = Period(date(2026, 12, 1), date(2026, 12, 31))
    body = render(data, period)
    parser = TableWidths()
    parser.feed(body)
    assert parser.mismatches == []
    data["obligations"]["consent"]["routes"][0]["current"]["states"][0]["consentType"] = (
        "<script>private</script>"
    )
    assert "<script>private</script>" not in render(data, period)
    assert "<script>private</script>" not in term_report(data)


def test_current_mode_is_labelled_separately_from_historical_mode(client):
    body = client.http.get(PATHS[0], headers={"X-Nevo-Ops-Key": KEY}).json()
    assert body["currentPaymentConfiguration"]["mode"] == "test"
    assert body["schoolFinance"]["payments"]["historicalMode"]["status"] == "not_recorded"
