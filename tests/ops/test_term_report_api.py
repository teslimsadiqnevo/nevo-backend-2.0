"""Captured downloads preserve the displayed values and source failures remain explicit."""

import base64
import json
from datetime import date
from html.parser import HTMLParser
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from nevo.api import ops_term_report as api
from nevo.api.dependencies import database_session
from nevo.ops.dashboard.shell import Period
from nevo.ops.dashboard.term_report import markdown_report, render
from tests.ops.test_learning_experience_api import example as learning_example
from tests.ops.test_money_obligations_api import example as money_example
from tests.ops.test_outcomes_api import example as outcomes_example
from tests.ops.test_product_operations_api import TableWidths
from tests.ops.test_product_operations_api import example as operations_example

KEY = "term-report-functional-test-key-more-than-thirty-two-characters"
PATHS = [
    "/api/ops/term-report",
    "/api/ops/media-usage/view/term-report",
    "/api/ops/term-report/report.md",
]


def example():
    stamp = "2026-12-25T10:00:00+00:00"
    return {
        "reportVersion": 1,
        "captureId": "capture-functional-test",
        "generatedAt": stamp,
        "period": {
            "from": "2026-12-01T00:00:00+00:00",
            "untilExclusive": "2026-12-26T00:00:00+00:00",
            "timezone": "UTC",
        },
        "filters": {"route": "all", "schoolId": None, "classId": None},
        "status": "sources_loaded",
        "sources": [
            {
                "key": key,
                "label": label,
                "status": "available",
                "data": data,
                "errorCode": None,
                "captureStartedAt": stamp,
                "captureFinishedAt": stamp,
            }
            for key, label, data in (
                ("outcomes", "Learning outcomes", outcomes_example()),
                ("learningExperience", "Learning and engagement", learning_example()),
                ("productOperations", "Product operations", operations_example()),
                ("moneyObligations", "Money and obligations", money_example()),
            )
        ],
        "definitions": [
            {
                "key": "current",
                "label": "Current snapshot",
                "definition": "Not a historical period-end state.",
            }
        ],
        "coverage": [
            {
                "section": i,
                "title": f"Area {i}",
                "status": "partial",
                "availableEvidence": ["Recorded aggregate evidence"],
                "dependencies": ["Missing capture remains missing"],
            }
            for i in range(1, 19)
        ],
        "limitations": ["Sequential reads are not an atomic snapshot."],
        "manifest": {"expectedSchemaRevision": "20261224_0202", "codeCommit": None},
    }


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("OPS_REPORT_KEY", KEY)
    data = example()
    reporter = AsyncMock(return_value=data)
    monkeypatch.setattr(api, "build_term_report", reporter)

    async def db():
        yield SimpleNamespace()

    app = FastAPI()
    app.include_router(api.router)
    app.dependency_overrides[database_session] = db
    with TestClient(app) as http:
        yield SimpleNamespace(http=http, data=data, reporter=reporter)


@pytest.mark.parametrize("path", PATHS)
def test_all_formats_require_ops_access_before_capture(client, path):
    assert client.http.get(path).status_code == 401
    assert client.http.get(path, headers={"X-Nevo-Ops-Key": "wrong"}).status_code == 401
    client.reporter.assert_not_awaited()


@pytest.mark.parametrize("path", PATHS)
def test_formats_use_no_store_and_keep_withheld_values(client, path):
    response = client.http.get(path, headers={"X-Nevo-Ops-Key": KEY})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert KEY not in response.text
    if path != PATHS[0]:
        assert "Too few to report" in response.text


@pytest.mark.parametrize("path", PATHS)
def test_all_source_failure_is_503_with_an_unavailable_artifact(client, path):
    client.data["status"] = "unavailable"
    for source in client.data["sources"]:
        source.update(status="unavailable", data=None, errorCode="source_unavailable")
    response = client.http.get(path, headers={"X-Nevo-Ops-Key": KEY})
    assert response.status_code == 503
    assert response.headers["cache-control"] == "no-store"
    assert "source_unavailable" in response.text


def test_partial_capture_preserves_available_sources_and_fixed_failure_reason(client):
    client.data["status"] = "partial"
    client.data["sources"][0].update(status="unavailable", data=None, errorCode="source_row_limit")
    response = client.http.get(PATHS[0], headers={"X-Nevo-Ops-Key": KEY})
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "partial"
    assert body["sources"][0]["data"] is None
    assert body["sources"][1]["data"] == client.data["sources"][1]["data"]


@pytest.mark.parametrize(
    "query",
    [
        "?route=unknown",
        "?schoolId=bad",
        "?from=2026-12-25&until=2026-12-01",
        "?from=2020-01-01&until=2026-12-25",
    ],
)
def test_bad_filters_fail_before_capture(client, query):
    assert client.http.get(PATHS[0] + query, headers={"X-Nevo-Ops-Key": KEY}).status_code == 422
    client.reporter.assert_not_awaited()


def test_individual_cannot_select_a_school_cohort(client):
    response = client.http.get(
        PATHS[0],
        params={"route": "individual", "classId": str(uuid4())},
        headers={"X-Nevo-Ops-Key": KEY},
    )
    assert response.status_code == 422
    client.reporter.assert_not_awaited()


class Downloads(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = {}

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "a" and values.get("download"):
            self.links[values["download"]] = values["href"]


def test_html_downloads_are_the_exact_displayed_capture_and_tables_align():
    data = example()
    body = render(data, Period(date(2026, 12, 1), date(2026, 12, 25)))
    parser = Downloads()
    parser.feed(body)
    json_link = parser.links["nevo-term-capture-functional-test.json"]
    md_link = parser.links["nevo-term-capture-functional-test.md"]
    saved = json.loads(base64.b64decode(json_link.split(";base64,", 1)[1]))
    assert saved == data
    assert base64.b64decode(md_link.split(";base64,", 1)[1]).decode() == markdown_report(data)
    widths = TableWidths()
    widths.feed(body)
    assert widths.mismatches == []
    assert "Capture fresh JSON" in body and "Save captured JSON" in body


def test_untrusted_labels_are_escaped_in_html():
    data = example()
    data["coverage"][0]["title"] = "<script>private label</script>"
    assert "<script>private label</script>" not in render(
        data, Period(date(2026, 12, 1), date(2026, 12, 25))
    )


def test_scalar_coverage_description_is_one_observation_not_character_rows():
    data = example()
    data["coverage"][0]["availableEvidence"] = "Recorded cohort evidence"
    body = render(data, Period(date(2026, 12, 1), date(2026, 12, 25)))
    assert "<li>Recorded cohort evidence</li>" in body
    assert "- Available: Recorded cohort evidence" in markdown_report(data)


OVERVIEW_PATH = "/api/ops/media-usage/view/operations-overview"


def test_operations_overview_requires_ops_access_before_any_capture(client):
    response = client.http.get(OVERVIEW_PATH)
    assert response.status_code == 401
    client.reporter.assert_not_awaited()


def test_operations_overview_reuses_the_capture_and_private_response_policy(client):
    response = client.http.get(OVERVIEW_PATH, headers={"X-Nevo-Ops-Key": KEY})
    assert response.status_code == 200
    assert "Operations overview" in response.text
    assert KEY not in response.text
    assert response.headers["cache-control"] == "no-store"
    assert "script-src 'self'" in response.headers["content-security-policy"]
    client.reporter.assert_awaited_once()


def test_operations_overview_marks_total_source_failure_as_unavailable(client):
    client.data["status"] = "unavailable"
    for source in client.data["sources"]:
        source.update(status="unavailable", data=None)
    response = client.http.get(OVERVIEW_PATH, headers={"X-Nevo-Ops-Key": KEY})
    assert response.status_code == 503
    assert "0 of 4 report sources loaded" in response.text


def test_operations_overview_rejects_an_invalid_individual_cohort(client):
    response = client.http.get(
        OVERVIEW_PATH,
        params={"route": "individual", "schoolId": str(uuid4())},
        headers={"X-Nevo-Ops-Key": KEY},
    )
    assert response.status_code == 422
    client.reporter.assert_not_awaited()
