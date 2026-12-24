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

from nevo.api import ops_product_operations as api
from nevo.api.dependencies import database_session
from nevo.ops.dashboard.product_operations import render, term_report
from nevo.ops.dashboard.shell import Period

KEY = "phase-three-functional-test-ops-key-more-than-thirty-two-characters"
PATHS = [
    "/api/ops/product-operations",
    "/api/ops/product-operations/report.md",
    "/api/ops/media-usage/view/product-operations",
]


def example():
    stamp = "2026-12-24T12:00:00+00:00"
    pipeline = {
        "asOf": stamp,
        "observedUntil": stamp,
        "routes": [
            {
                "route": "individual",
                "pipeline": {
                    "period": {
                        "status": "observed",
                        "readyRuns": 5,
                        "dailyTotals": [{"day": "2026-12-23", "readyRuns": 5}],
                    },
                    "queueNow": {"status": "current_snapshot", "waitingUploads": 5},
                    "safety": {
                        "status": "observed",
                        "dispositions": [{"disposition": "approved", "count": 5}],
                    },
                    "paperWork": {"status": "no_evidence", "photoSubmitted": None},
                },
                "accounts": {
                    "signupFunnel": {"status": "suppressed", "suppressed": True, "signedUp": None},
                    "current": {
                        "status": "observed",
                        "holdReasons": [{"reason": "age_mismatch", "count": 5}],
                    },
                    "consentInvitationsNow": {},
                    "consentOutboxNow": {},
                    "guardiansNow": {},
                },
            }
        ],
        "limitations": ["No retained photo workflow."],
    }
    economics = {
        "asOf": stamp,
        "observedUntil": stamp,
        "routes": [
            {
                "route": "individual",
                "costs": {
                    "status": "observed",
                    "mediaEstimatedByCurrency": {"USD": "1.25"},
                    "gatewayEstimatedUsd": "0.15",
                    "combinedEstimatedCost": None,
                    "denominators": {"preparedLessons": 5},
                    "unitCosts": {"mediaPerPreparedLesson": {"USD": "0.25"}},
                    "cacheReuse": [
                        {"assetType": "image", "runs": 5, "cacheHits": 5, "hitRate": 1.0}
                    ],
                },
                "providers": {
                    "status": "observed",
                    "media": [
                        {
                            "provider": "openai",
                            "operation": "image",
                            "calls": 5,
                            "failureReasons": {"rate_limit": 5},
                        }
                    ],
                    "gateway": [{"provider": "openai", "logicalRequests": 5}],
                },
                "credits": {"status": "opening_balance_required", "currentBalance": None},
            }
        ],
        "limitations": ["Exact balance requires verified opening balance."],
    }
    health = {
        "asOf": stamp,
        "observedUntil": stamp,
        "health": {
            "databaseKeepalive": {
                "status": "observed_window",
                "daysWithRecordedWrite": 5,
                "current": {"status": "observed", "ageSeconds": 12},
            },
            "scheduledJobs": {"jobs": [{"job": "retention.anonymise", "state": "succeeded"}]},
            "deferredMedia": {
                "status": "current_snapshot",
                "routes": [
                    {
                        "route": "individual",
                        "groups": [{"kind": "audio", "state": "queued", "jobs": 5}],
                    }
                ],
            },
            "endpointServiceLevels": {"status": "not_collected"},
        },
        "navigation": {"status": "not_collected", "screenViews": None},
        "limitations": ["API requests are not screen views."],
    }
    return {
        "period": {
            "from": "2026-12-01T00:00:00+00:00",
            "untilExclusive": "2027-01-01T00:00:00+00:00",
            "timezone": "UTC",
        },
        "filters": {"route": "all", "schoolId": None, "classId": None},
        "pipelineAccounts": pipeline,
        "economics": economics,
        "operationalHealth": health,
        "interpretation": ["Unavailable is not zero."],
    }


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("OPS_REPORT_KEY", KEY)
    data = example()
    reporters = []
    for name, key in (
        ("build_pipeline_accounts_report", "pipelineAccounts"),
        ("build_economics_report", "economics"),
        ("build_operational_health_report", "operationalHealth"),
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
    assert "Current balance" in body and "Combined total" in body
    assert "API requests and client errors" in body
    assert 'href="/api/ops/product-operations/report.md?' in body
    exported = client.http.get(PATHS[1], headers=headers).text
    assert "Too few to report" in exported
    assert "Signed up: 0" not in exported
    assert "Current balance: 0" not in exported
    assert "current snapshot as of: 2026-12-24T12:00:00+00:00" in exported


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
    assert response.json()["detail"]["code"] == "product_operations_report_too_large"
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
    data["pipelineAccounts"]["routes"][0]["pipeline"]["safety"]["dispositions"][0][
        "disposition"
    ] = "<script>private</script>"
    assert "<script>private</script>" not in render(data, period)
    assert "<script>private</script>" not in term_report(data)
