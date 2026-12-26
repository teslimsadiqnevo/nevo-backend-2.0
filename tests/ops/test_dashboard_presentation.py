"""Presentation keeps unknown evidence and accounting boundaries explicit."""

from decimal import Decimal

from nevo.ops.dashboard import presentation as ui


def test_chart_does_not_invent_zero_for_unknown_withheld_or_nonfinite_values():
    chart = ui.bars("Counts", [("Known zero", 0), ("Withheld", None), ("Invalid", float("nan"))])
    assert chart.count('class="bar-row"') == 1
    assert "Known zero" in chart and "2 unavailable/withheld groups omitted" in chart
    assert "No reportable evidence yet" in ui.bars("Unknown", [("School", None)])
    assert "metric-unknown" in ui.metric("Learners", [])


def test_route_cards_never_compute_a_combined_complementary_population():
    chart = ui.metrics(
        [ui.metric("Learners", [("Individual", 19), ("School", None), ("Unattributed", 7)])]
    )
    assert ">19<" in chart and ">7<" in chart
    assert ">26<" not in chart and "metric-unknown" in chart


def test_money_preserves_separate_currencies_and_negative_flows():
    chart = ui.amounts("Net flow", [("School", {"NGN": Decimal("-1200.50"), "USD": "2.25"})])
    assert "School · NGN" in chart and "-1,200.5" in chart
    assert "School · USD" in chart and "2.25" in chart
    assert "—" in ui.amounts("Unknown", [("Individual", None)])


def test_line_chart_breaks_the_line_at_missing_evidence():
    chart = ui.trend("Runs", ["Day 1", "Day 2", "Day 3"], [("School", [5, None, 8])], "")
    assert chart.count("<polyline") == 2
    assert chart.count("<circle") == 2
    assert "Day 2 · School:" not in chart


def test_labels_are_escaped_and_all_panels_remain_available_without_javascript():
    assert "&lt;script&gt;" in ui.bars("<script>", [("<img>", 3)])
    body = ui.workspace([("one", "First <tab>", "Summary", "A"), ("two", "Next", "", "B")])
    assert 'href="#two"' in body
    assert 'data-view="one" open' in body
    assert 'data-view="two" open' not in body
    assert "hidden" not in body and "&lt;tab&gt;" in body


def test_a_single_observed_day_uses_a_comparison_instead_of_a_line():
    chart = ui.trend("Ready", ["2026-12-25"], [("Individual", [12])], "Recorded dates only")
    assert "<svg" not in chart and "25 Dec 2026" in chart
    assert 'class="bar-row"' in chart and "Recorded dates only" in chart


def test_product_summary_preserves_missing_values_and_cohort_scope():
    report = {"routes": [{"route": "individual", "count": 0}]}
    assert ui.product_value(report, "count", "individual") == 0
    assert ui.product_value(report, "count", "school") is None
    assert ui.product_routes({"filters": {"route": "individual"}}) == ["individual"]
    assert ui.product_routes({"filters": {"schoolId": "s"}})[0] == "school"
    assert ui.product_routes({"filters": {"route": "unknown"}}, ("individual", "school")) == []


def test_product_switches_are_separate_from_sections_with_native_fallback():
    body = ui.product_focus([("individual", "A"), ("school", "B")], key="prep")
    assert 'data-product-panel="prep-individual" data-product-route="individual" open' in body
    assert 'data-product-panel="prep-school" data-product-route="school">' in body
    assert "data-view=" not in body and "hidden" not in body
    assert 'aria-label="Product view"' in body
    currency = ui.product_focus([('USD"<>', "C")], key="cost", label="Currency view")
    assert 'aria-label="Currency view"' in currency
    assert "USD&quot;&lt;&gt;" in currency
