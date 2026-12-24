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

from nevo.api import ops_learning_experience as api
from nevo.api.dependencies import database_session
from nevo.ops.dashboard.learning_experience import render, term_report
from nevo.ops.dashboard.shell import Period

KEY = "phase-three-functional-test-ops-key-more-than-thirty-two-characters"
PATHS = [
    "/api/ops/learning-experience",
    "/api/ops/learning-experience/report.md",
    "/api/ops/media-usage/view/learning-experience",
]


def example():
    affect = {
        "routes": [
            {
                "route": "individual",
                "affect": {
                    "states": [
                        {
                            "state": "boredom",
                            "label": "Boredom",
                            "status": "suppressed",
                            "suppressed": True,
                            "decisions": None,
                            "actions": {},
                            "boredomResponse": {},
                        }
                    ]
                },
                "scaffolds": {"status": "suppressed", "suppressed": True},
                "accommodations": {
                    "changes": [
                        {"accommodation": "reading", "status": "suppressed", "suppressed": True}
                    ]
                },
                "slowProfileHistory": {},
            }
        ],
        "limitations": ["Exact supporting session links are unavailable."],
    }
    calibration = {
        "routes": [
            {
                "route": "individual",
                "calibration": {
                    "status": "available",
                    "predictions": 5,
                    "answeredPredictions": 5,
                    "unansweredPredictions": 0,
                    "pendingPredictions": 0,
                    "ambiguousPredictions": 0,
                    "meanAbsoluteGap": 1,
                    "pairedTrend": {},
                    "trends": [
                        {
                            "from": "2026-12-01",
                            "status": "available",
                            "predictions": 5,
                            "answeredPredictions": 5,
                            "unansweredPredictions": 0,
                            "pendingPredictions": 0,
                            "meanAbsoluteGap": 1,
                        }
                    ],
                },
                "reading": {
                    "current": {"status": "suppressed", "suppressed": True, "states": {}},
                    "changes": {"status": "no_evidence"},
                },
            }
        ],
        "limitations": [],
    }
    engagement = {
        "routes": [
            {
                "route": "individual",
                "sessions": {
                    "status": "available",
                    "started": 5,
                    "declaredCompleted": 5,
                    "verifiedCompleted": 5,
                    "explicitExits": 0,
                    "missingEnd": 0,
                    "openAtObservedCutoff": 0,
                    "wallClockSeconds": {"median": 60},
                    "returnIntervalsSeconds": {"median": 3600},
                    "repeatLessonVisits": 5,
                    "lessonBreakdown": {
                        "groups": [
                            {
                                "lessonId": "11111111-1111-1111-1111-111111111111",
                                "status": "observed",
                                "sessions": 5,
                                "wallClockSeconds": {"median": 60},
                            }
                        ]
                    },
                },
                "timing": {
                    "status": "observed",
                    "sections": [
                        {
                            "lessonId": "11111111-1111-1111-1111-111111111111",
                            "position": 2,
                            "status": "observed",
                            "samples": 5,
                            "medianSeconds": 12,
                        }
                    ],
                },
                "dropOff": {
                    "currentExitPositions": [{"position": 2, "count": 5}],
                    "historicalSessionExitPositions": [{"position": 1, "count": 5}],
                },
            }
        ],
        "limitations": ["Verified active study time is unavailable."],
    }
    return {
        "period": {
            "from": "2026-12-01T00:00:00+00:00",
            "untilExclusive": "2027-01-01T00:00:00+00:00",
            "timezone": "UTC",
        },
        "filters": {"route": "all", "schoolId": None, "classId": None},
        "affectScaffolds": affect,
        "calibrationReading": calibration,
        "engagement": engagement,
        "interpretation": ["Unavailable is not zero."],
    }


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("OPS_REPORT_KEY", KEY)
    data = example()
    reporters = []
    for name, key in (
        ("build_affect_scaffold_report", "affectScaffolds"),
        ("build_calibration_reading_report", "calibrationReading"),
        ("build_engagement_report", "engagement"),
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
    assert "Active study time" in body
    assert "question appearing" in body
    assert 'href="/api/ops/learning-experience/report.md?' in body
    exported = client.http.get(PATHS[1], headers=headers).text
    assert "Too few to report" in exported
    assert "## Reading separately from concept mastery" in exported
    assert "## Recorded affect and responses" in exported
    assert "Recorded support reductions: 0" not in exported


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
    assert response.json()["detail"]["code"] == "learning_experience_report_too_large"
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


def test_populated_tables_have_matching_headers_and_no_duplicate_pending_column():
    data = example()
    body = render(data, Period(date(2026, 12, 1), date(2026, 12, 31)))
    parser = TableWidths()
    parser.feed(body)
    assert parser.mismatches == []
    assert body.count(">Pending marking</th>") == 2
    assert "anxiety" not in body.lower()
    data["affectScaffolds"]["routes"][0]["affect"]["states"][0]["label"] = "<b>untrusted label</b>"
    assert "<b>untrusted label</b>" not in render(
        data, Period(date(2026, 12, 1), date(2026, 12, 31))
    )
    assert "<b>untrusted label</b>" not in term_report(data)
