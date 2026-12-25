from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import create_async_engine

from nevo.api import media_ops
from nevo.api.dependencies import database_session

KEY = "test-ops-report-key-with-at-least-32-characters"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("OPS_REPORT_KEY", KEY)
    engine = create_async_engine("postgresql+asyncpg://test:test@127.0.0.1:1/not_used")
    session = SimpleNamespace(bind=engine, scalar=AsyncMock(return_value=0))

    async def db():
        yield session

    app = FastAPI()
    app.include_router(media_ops.router)
    app.dependency_overrides[database_session] = db
    now = datetime.now(UTC)
    report = {
        "from": (now - timedelta(days=1)).isoformat(),
        "until": now.isoformat(),
        "trackingStartedAt": now.isoformat(),
        "groups": [
            {
                "medium": "audio",
                "provider": "yarngpt",
                "model": "tts",
                "operation": "synthesis",
                "runs": 0,
                "cacheHits": 0,
                "assetWrites": 0,
                "calls": 3,
                "retries": 1,
                "failed": 0,
                "unfinished": 0,
                "unknownCostCalls": 3,
                "usageTotals": {"characters": 3000},
                "uniqueAcceptedCharacters": 2000,
                "estimatedCost": {},
            }
        ],
        "distinctAssetsWrittenInWindow": {"audio": 2},
        "currentAssetInventory": {"audio": {"references": 3, "distinctReferencedAssets": 2}},
        "inventoryBasis": "Current references",
        "costBasis": "Estimated, not invoice",
        "historicalCallsReconstructed": False,
    }
    monkeypatch.setattr(media_ops, "report", AsyncMock(return_value=report))
    with TestClient(app) as test_client:
        yield SimpleNamespace(
            http=test_client, session=session, data=report, report=media_ops.report
        )


def test_no_school_token_can_read_platform_costs(client):
    for headers in (
        {},
        {"Authorization": "Bearer school-admin-token"},
        {"X-Nevo-Ops-Key": "wrong"},
    ):
        response = client.http.get("/api/ops/media-usage", headers=headers)
        assert response.status_code == 401
    client.report.assert_not_awaited()


def test_report_requires_configuration(client, monkeypatch):
    monkeypatch.setenv("OPS_REPORT_KEY", "")
    response = client.http.get("/api/ops/media-usage", headers={"X-Nevo-Ops-Key": KEY})
    assert response.status_code == 503


def test_json_report_is_typed_and_available_to_ops(client):
    response = client.http.get("/api/ops/media-usage", headers={"X-Nevo-Ops-Key": KEY})
    assert response.status_code == 200, response.text
    assert response.json()["groups"][0]["calls"] == 3
    assert response.json()["groups"][0]["unknownCostCalls"] == 3
    assert response.json()["historicalCallsReconstructed"] is False
    schema = client.http.get("/openapi.json").json()["components"]["schemas"]
    assert (
        "UsageReport" in schema and "uniqueAcceptedCharacters" in schema["UsageGroup"]["properties"]
    )


def test_browser_view_escapes_data_and_never_embeds_key(client):
    client.data["groups"][0]["model"] = "<script>alert(1)</script>"
    response = client.http.get("/api/ops/media-usage/view", auth=("ops", KEY))
    assert response.status_code == 200, response.text
    assert "text/html" in response.headers["content-type"]
    assert "&lt;script&gt;" in response.text and "<script>" not in response.text
    assert "Unpriced calls" in response.text and "Failures by step" in response.text
    assert KEY not in response.text
    assert response.headers["cache-control"] == "no-store"
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]


def test_view_accepts_legacy_timestamps_and_calendar_dates(client):
    for start, end in (
        ("2026-10-20T12:30:00+00:00", "2026-10-22T15:30:00+00:00"),
        ("2026-10-20", "2026-10-22"),
    ):
        response = client.http.get(
            "/api/ops/media-usage/view",
            params={"from": start, "until": end},
            auth=("ops", KEY),
        )
        assert response.status_code == 200, response.text
        assert 'type="date"' in response.text


def cycle():
    now = datetime.now(UTC) - timedelta(seconds=1)
    return {
        "from": (now - timedelta(days=1)).isoformat(),
        "until": now.isoformat(),
        "paidAmount": "500",
        "refunds": "100",
        "currency": "NGN",
        "fullyConsumed": True,
        "zeroOpeningBalance": True,
        "exclusiveNarrationUse": True,
        "trackingCoveredWholeCycle": True,
    }


def test_effective_rate_uses_deduplicated_characters_and_is_not_official(client):
    response = client.http.post(
        "/api/ops/media-usage/effective-rate", json=cycle(), headers={"X-Nevo-Ops-Key": KEY}
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["observedCharacters"] == 2000
    assert Decimal(data["netPaidAmount"]) == 400
    assert Decimal(data["effectivePer1000Characters"]) == 200
    assert data["officialProviderRate"] is False and data["appliesAutomatically"] is False


@pytest.mark.parametrize(
    "field",
    ["fullyConsumed", "zeroOpeningBalance", "exclusiveNarrationUse", "trackingCoveredWholeCycle"],
)
def test_unreconciled_or_shared_cycle_cannot_be_claimed(client, field):
    payload = cycle()
    payload[field] = False
    response = client.http.post(
        "/api/ops/media-usage/effective-rate", json=payload, headers={"X-Nevo-Ops-Key": KEY}
    )
    assert response.status_code == 422


def test_uncertain_calls_and_empty_period_cannot_produce_a_rate(client):
    client.session.scalar.return_value = 1
    response = client.http.post(
        "/api/ops/media-usage/effective-rate", json=cycle(), headers={"X-Nevo-Ops-Key": KEY}
    )
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "usage_cycle_requires_reconciliation"
    client.session.scalar.return_value = 0
    client.data["groups"] = []
    response = client.http.post(
        "/api/ops/media-usage/effective-rate", json=cycle(), headers={"X-Nevo-Ops-Key": KEY}
    )
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "no_observed_characters"


def test_invalid_report_window_is_refused(client):
    response = client.http.get(
        "/api/ops/media-usage?from=2026-10-20T00:00:00", headers={"X-Nevo-Ops-Key": KEY}
    )
    assert response.status_code == 422


VIEWS = ("", "/images", "/audio", "/assets", "/lessons", "/reconcile", "/narration-rate", "/health")


@pytest.mark.parametrize("path", VIEWS)
def test_every_dashboard_page_needs_the_ops_key(client, path):
    response = client.http.get(f"/api/ops/media-usage/view{path}")
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == 'Basic realm="Nevo Ops"'
    response = client.http.get(f"/api/ops/media-usage/view{path}", auth=("ops", "wrong"))
    assert response.status_code == 401


@pytest.mark.parametrize("path", VIEWS)
def test_every_dashboard_page_is_branded_strict_and_links_the_rest(client, path):
    response = client.http.get(
        f"/api/ops/media-usage/view{path}",
        params={"from": "2026-12-01", "until": "2026-12-07"},
        auth=("ops", KEY),
    )
    assert response.status_code == 200, response.text
    page = response.text
    assert '<img src="/email-assets/nevo-logo.png" alt="Nevo"' in page
    assert page.count("<script") == 1
    assert '<script defer src="/api/ops/media-usage/view/assets/dashboard.js"></script>' in page
    assert KEY not in page
    for other in VIEWS:
        # The sidebar keeps the chosen period on every link.
        assert (
            f'href="/api/ops/media-usage/view{other}?from=2026-12-01&amp;until=2026-12-07"' in page
        )
    assert page.count('aria-current="page"') == 1
    policy = response.headers["content-security-policy"]
    assert "default-src 'none'" in policy and "script-src 'self'" in policy
    assert "unsafe-eval" not in policy
    assert "script-src 'unsafe-inline'" not in policy
    assert response.headers["cache-control"] == "no-store"


def test_overview_shows_spend_failures_and_unpriced_calls(client):
    group = client.data["groups"][0]
    group["failed"] = 1
    group["failureReasons"] = {"http_402": 1}
    group["unpricedAccepted"] = 2
    group["costAtCurrentRates"] = {"NGN": "500"}
    client.data["daily"] = [
        {
            "date": datetime.now(UTC).date().isoformat(),
            "medium": "audio",
            "provider": "yarngpt",
            "runs": 0,
            "cacheHits": 0,
            "assetWrites": 0,
            "calls": 3,
            "failed": 1,
            "characters": 2000,
            "estimatedCost": {},
            "costAtCurrentRates": {"NGN": "500"},
        }
    ]
    response = client.http.get("/api/ops/media-usage/view", auth=("ops", KEY))
    assert response.status_code == 200, response.text
    assert "₦500" in response.text
    assert "Out of credit (402)" in response.text
    assert "priced at today's rate" in response.text
    assert '<svg class="chart"' in response.text


def test_dashboard_sorts_the_record_table(client):
    client.data["groups"].append({**client.data["groups"][0], "operation": "job_read", "calls": 9})
    response = client.http.get(
        "/api/ops/media-usage/view", params={"sort": "calls", "dir": "asc"}, auth=("ops", KEY)
    )
    table = response.text.split("Every record")[1]
    assert table.index("Voice synthesis") < table.index("Job status checks")
    response = client.http.get("/api/ops/media-usage/view", auth=("ops", KEY))
    table = response.text.split("Every record")[1]
    assert table.index("Job status checks") < table.index("Voice synthesis")


def test_dashboard_refuses_a_backwards_period(client):
    response = client.http.get(
        "/api/ops/media-usage/view/audio",
        params={"from": "2026-12-07", "until": "2026-12-01"},
        auth=("ops", KEY),
    )
    assert response.status_code == 422


def test_narration_rate_page_works_out_the_rate(client):
    now = datetime.now(UTC).date()
    form = {
        "run": "1",
        "cycleFrom": (now - timedelta(days=5)).isoformat(),
        "cycleUntil": (now - timedelta(days=2)).isoformat(),
        "paidAmount": "500",
        "refunds": "100",
        "currency": "NGN",
        "fullyConsumed": "true",
        "zeroOpeningBalance": "true",
        "exclusiveNarrationUse": "true",
        "trackingCoveredWholeCycle": "true",
    }
    response = client.http.get(
        "/api/ops/media-usage/view/narration-rate", params=form, auth=("ops", KEY)
    )
    assert response.status_code == 200, response.text
    assert "₦200" in response.text and "2,000 characters recorded" in response.text
    form["zeroOpeningBalance"] = "false"
    response = client.http.get(
        "/api/ops/media-usage/view/narration-rate", params=form, auth=("ops", KEY)
    )
    assert "confirm all four statements" in response.text
    form["zeroOpeningBalance"] = "true"
    client.session.scalar.return_value = 1
    response = client.http.get(
        "/api/ops/media-usage/view/narration-rate", params=form, auth=("ops", KEY)
    )
    assert "uncertain outcome" in response.text


def test_dashboard_font_is_public_and_cached(client):
    response = client.http.get("/api/ops/media-usage/view/assets/inter-latin.woff2")
    assert response.status_code == 200
    assert response.headers["content-type"] == "font/woff2"
    assert response.content[:4] == b"wOF2"
    assert "immutable" in response.headers["cache-control"]


@pytest.mark.parametrize("dataset", ["records", "daily", "lessons"])
def test_csv_exports_are_private_and_preserve_empty_headers(client, dataset):
    path = f"/api/ops/media-usage/view/export/{dataset}"
    assert client.http.get(path).status_code == 401
    client.data["groups"][0]["model"] = '=HYPERLINK("https://evil.example")'
    response = client.http.get(path, auth=("ops", KEY))
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert "attachment" in response.headers["content-disposition"]
    assert len(response.text.splitlines()[0]) > 10
    if dataset == "records":
        import csv
        import io

        row = next(csv.DictReader(io.StringIO(response.text)))
        assert row["model"].startswith("'=")
    assert KEY not in response.text


def test_comparison_uses_adjacent_equal_length_periods(client):
    response = client.http.get(
        "/api/ops/media-usage/view?from=2026-12-01&until=2026-12-07", auth=("ops", KEY)
    )
    assert response.status_code == 200
    current, previous = client.report.await_args_list
    assert current.args[1:3] == (
        datetime(2026, 12, 1, tzinfo=UTC),
        datetime(2026, 12, 8, tzinfo=UTC),
    )
    assert previous.args[1:3] == (
        datetime(2026, 11, 24, tzinfo=UTC),
        datetime(2026, 12, 1, tzinfo=UTC),
    )
    assert "Compared with the previous period" in response.text
    assert "missing history is not zero usage" in response.text


def test_invoice_comparison_keeps_provider_and_currency_separate(client):
    client.data["groups"][0]["estimatedCost"] = {"NGN": "500", "USD": "2"}
    response = client.http.get(
        "/api/ops/media-usage/view/reconcile?provider=yarngpt&currency=NGN&paid=600",
        auth=("ops", KEY),
    )
    assert response.status_code == 200
    assert "₦100" in response.text and "Actual minus estimate" in response.text
    response = client.http.get(
        "/api/ops/media-usage/view/reconcile?provider=openai&currency=NGN&paid=600",
        auth=("ops", KEY),
    )
    assert "A variance cannot be calculated" in response.text
    for amount in ("-1", "NaN", "Infinity", "100000000000000000000"):
        assert (
            client.http.get(
                f"/api/ops/media-usage/view/reconcile?paid={amount}", auth=("ops", KEY)
            ).status_code
            == 422
        )


def test_dashboard_controls_are_public_static_and_do_not_access_report_data(client):
    response = client.http.get("/api/ops/media-usage/view/assets/dashboard.js")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/javascript")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "must-revalidate" in response.headers["cache-control"]
    assert KEY not in response.text
    for operation in ("fetch(", "XMLHttpRequest", "sendBeacon", "localStorage", "innerHTML"):
        assert operation not in response.text
    client.report.assert_not_awaited()
