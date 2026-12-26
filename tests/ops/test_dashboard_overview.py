"""The overview is a suppressed cross-product read, not a fabricated health score."""

from datetime import date

from nevo.ops.dashboard.overview import render
from nevo.ops.dashboard.shell import Period
from tests.ops.test_term_report_api import example

PERIOD = Period(date(2026, 12, 1), date(2026, 12, 25))


def test_overview_has_investigation_routes_without_claiming_uptime():
    body = render(example(), PERIOD)
    assert "Delivery and access" in body and "Learning activity" in body
    assert "4 of 4 report sources loaded" in body
    assert "not measured uptime" in body
    for target in ("/health", "/product-operations", "/learning-outcomes", "/term-report"):
        assert target + "?from=2026-12-01&amp;until=2026-12-25" in body
    assert 'title="2026-12-25T10:00:00+00:00"' in body
    assert "25 Dec 2026, 10:00 UTC" in body


def test_unavailable_source_cannot_leak_stale_counts_or_become_zero():
    data = example()
    operations = next(row for row in data["sources"] if row["key"] == "productOperations")
    operations["data"]["pipelineAccounts"]["routes"][0]["pipeline"]["queueNow"] = {
        "waitingUploads": 123456789,
    }
    operations["status"] = "unavailable"
    operations["errorCode"] = "source_row_limit"
    body = render(data, PERIOD)
    assert "3 of 4 report sources loaded" in body
    assert "123456789" not in body and "123,456,789" not in body
    assert "metric-unknown" in body
    assert "Try a smaller period or cohort" in body


def test_product_and_cohort_filters_are_kept_on_investigation_links():
    data = example()
    data["filters"] = {"route": "school", "schoolId": "school-reference", "classId": None}
    body = render(data, PERIOD)
    assert "route=school&amp;schoolId=school-reference#accounts" in body
    evidence = body.split("Delivery and access", 1)[1].split("</table>", 1)[0]
    assert ">School</th>" in evidence
    assert ">Individual</th>" not in evidence


def test_all_sources_missing_still_offers_a_diagnostic_path_and_unknowns():
    data = example()
    for source in data["sources"]:
        source.update(status="unavailable", data=None)
    body = render(data, PERIOD)
    assert "0 of 4 report sources loaded" in body
    assert "Open system health" in body and "No reportable evidence yet" in body
    assert "metric-unknown" in body


def test_unsafe_labels_and_unparseable_timestamps_are_not_html():
    data = example()
    data["sources"][0]["label"] = "<script>source</script>"
    data["generatedAt"] = "<img src=x onerror=alert(1)>"
    body = render(data, PERIOD)
    assert "&lt;script&gt;source&lt;/script&gt;" in body
    assert "<img src=x" not in body and "Snapshot Unknown" in body


def test_product_views_keep_their_evidence_without_combining_populations():
    body = render(example(), PERIOD)
    for route in ("individual", "school", "unknown"):
        assert f'href="#product-{route}"' in body
        assert f'data-view="product-{route}"' in body
    assert 'data-view="product-individual" open' in body
    assert 'data-view="product-school" open' not in body
    assert "Compare products" in body and "About this snapshot" in body
    assert "overview-coverage-warning" not in body.split("</style>", 1)[1]


def test_missing_sources_have_a_visible_route_to_the_source_status_drawer():
    data = example()
    data["sources"][0].update(status="unavailable", data=None)
    body = render(data, PERIOD)
    assert '<p class="overview-coverage-warning">' in body
    assert 'data-open-dialog="snapshot-details"' in body
    assert 'id="snapshot-source-status"' in body


def test_school_cohort_focuses_school_evidence_when_all_products_are_loaded():
    data = example()
    data["filters"] = {"route": "all", "schoolId": "school-reference", "classId": None}
    body = render(data, PERIOD)
    assert 'data-view="product-school" open' in body
    assert 'data-view="product-individual" open' not in body
