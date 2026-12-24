"""Aggregate reports share auth, suppression and period rules across every format."""

from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from nevo.api import ops_outcomes
from nevo.api.dependencies import database_session
from nevo.ops.dashboard.outcomes import render, term_report
from nevo.ops.dashboard.shell import Period

KEY = "outcomes-test-key-with-more-than-thirty-two-characters"


def example():
    summary = {
        "status": "suppressed",
        "suppressed": True,
        "learnerCount": None,
        "current": None,
        "movement": None,
        "eligibility": None,
    }
    return {
        "period": {
            "from": "2026-12-01T00:00:00+00:00",
            "untilExclusive": "2027-01-01T00:00:00+00:00",
            "timezone": "UTC",
        },
        "filters": {"route": "all", "schoolId": None, "classId": None},
        "mastery": {"routes": {"individual": summary}, "steps": [], "coverage": {}},
        "followUp": {
            "routes": [
                {
                    "route": "individual",
                    "interventions": {"status": "suppressed", "suppressed": True, "mechanics": []},
                    "retention": {"status": "suppressed", "suppressed": True},
                }
            ],
            "limitations": [],
        },
        "schoolResults": {"assessments": []},
        "interpretation": ["Pending evidence is not failure."],
    }


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("OPS_REPORT_KEY", KEY)
    data = example()
    session = SimpleNamespace()

    async def db():
        yield session

    mastery = AsyncMock(return_value=data["mastery"])
    follow = AsyncMock(return_value=data["followUp"])
    school = AsyncMock(return_value=data["schoolResults"])
    monkeypatch.setattr(ops_outcomes, "build_mastery_report", mastery)
    monkeypatch.setattr(ops_outcomes, "build_intervention_retention_report", follow)
    monkeypatch.setattr("nevo.school_results.service.build_school_results_report", school)
    app = FastAPI()
    app.include_router(ops_outcomes.router)
    app.dependency_overrides[database_session] = db
    with TestClient(app) as http:
        yield SimpleNamespace(http=http, data=data, mastery=mastery, follow=follow, school=school)


@pytest.mark.parametrize(
    "path",
    [
        "/api/ops/learning-outcomes",
        "/api/ops/learning-outcomes/report.md",
        "/api/ops/media-usage/view/learning-outcomes",
    ],
)
def test_all_formats_require_ops_access(client, path):
    for headers in (
        {},
        {"Authorization": "Bearer school-staff-token"},
        {"X-Nevo-Ops-Key": "wrong"},
    ):
        assert client.http.get(path, headers=headers).status_code == 401
    client.mastery.assert_not_awaited()


def test_json_and_html_keep_small_counts_withheld_and_no_store(client):
    headers = {"X-Nevo-Ops-Key": KEY}
    response = client.http.get("/api/ops/learning-outcomes", headers=headers)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["mastery"]["routes"]["individual"]["movement"] is None
    response = client.http.get("/api/ops/media-usage/view/learning-outcomes", headers=headers)
    assert response.status_code == 200
    assert "Too few to report" in response.text
    assert "Spaced return and retention" in response.text
    assert "Steps needing attention" in response.text
    assert "Current snapshot" in response.text
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert "Overview" in response.text and "Narration rate" in response.text


def test_report_download_uses_same_suppressed_data(client):
    response = client.http.get(
        "/api/ops/learning-outcomes/report.md", headers={"X-Nevo-Ops-Key": KEY}
    )
    assert response.status_code == 200
    assert response.headers["content-disposition"].startswith("attachment;")
    assert "Too few to report" in response.text
    assert "## Spaced return and retention" in response.text
    assert "## External school assessments" in response.text
    assert "newly reached: 0" not in response.text


@pytest.mark.parametrize(
    "query",
    [
        "?from=2027-01-01&until=2026-01-01",
        "?from=2020-01-01&until=2026-12-01",
        "?route=unknown",
        "?schoolId=invalid",
    ],
)
def test_invalid_filters_are_rejected_before_querying(client, query):
    response = client.http.get(
        "/api/ops/learning-outcomes" + query, headers={"X-Nevo-Ops-Key": KEY}
    )
    assert response.status_code == 422
    client.mastery.assert_not_awaited()


def test_individual_does_not_query_school_results_or_accept_school_filter(client):
    headers = {"X-Nevo-Ops-Key": KEY}
    response = client.http.get("/api/ops/learning-outcomes?route=individual", headers=headers)
    assert response.status_code == 200
    assert response.json()["schoolResults"]["status"] == "not_applicable"
    client.school.assert_not_awaited()
    assert (
        client.http.get(
            f"/api/ops/learning-outcomes?route=individual&schoolId={uuid4()}", headers=headers
        ).status_code
        == 422
    )


def test_source_limit_does_not_become_partial_success(client):
    client.follow.side_effect = ValueError("report_row_limit_exceeded")
    response = client.http.get("/api/ops/learning-outcomes", headers={"X-Nevo-Ops-Key": KEY})
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "outcomes_report_too_large"


def test_dynamic_text_is_escaped_and_unknowns_remain_unknown():
    data = example()
    data["schoolResults"] = {
        "assessments": [
            {
                "title": '<script>alert("x")</script>',
                "subject": "Maths",
                "academicPeriod": "Term 1",
                "statusCounts": {"scored": None},
                "scoredMeanPercent": None,
            }
        ]
    }
    body = render(data, Period(date(2026, 12, 1), date(2026, 12, 31)))
    assert '<script>alert("x")</script>' not in body
    assert "&lt;script&gt;" in body
    exported = term_report(data)
    assert "scored results withheld; mean percent withheld" in exported
    assert "alert" not in exported


def test_subsection_suppression_is_labelled_even_when_other_route_evidence_is_available():
    data = example()
    data["mastery"]["routes"]["individual"] = {
        "status": "available",
        "suppressed": False,
        "current": {"status": "suppressed", "levels": None},
        "movement": {"status": "no_level_evidence"},
    }
    data["mastery"]["coverage"] = {"levelCollection": {"individual": True, "school": False}}
    body = render(data, Period(date(2026, 12, 1), date(2026, 12, 31)))
    current = body.split("Mastery now", 1)[1].split("Observed movement", 1)[0]
    assert "Too few to report" in current
    assert ">Available</td>" not in current
    assert "Disabled collection does not mean learners made no progress" in body
