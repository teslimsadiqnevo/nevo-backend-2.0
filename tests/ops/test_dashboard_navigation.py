"""The grouped console keeps old reports reachable and one active destination."""

from datetime import date
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit

import pytest

from nevo.ops.dashboard.shell import BASE, PAGES, Period, page

PERIOD = Period(date(2026, 12, 1), date(2026, 12, 25))
EXISTING_DESTINATIONS = {
    "Operations overview": "/operations-overview",
    "Learning outcomes": "/learning-outcomes",
    "Overview": "",
    "Learning and engagement": "/learning-experience",
    "Product operations": "/product-operations",
    "Money and obligations": "/money-obligations",
    "Images": "/images",
    "Audio": "/audio",
    "Assets": "/assets",
    "Lesson costs": "/lessons",
    "Invoice comparison": "/reconcile",
    "Narration rate": "/narration-rate",
    "System health": "/health",
}


class Console(HTMLParser):
    def __init__(self, body):
        super().__init__()
        self.in_navigation = False
        self.links = []
        self.groups = []
        self.headings = {}
        self.heading = None
        self.skip = None
        self.main = None
        self.forms = []
        self.inputs = []
        self.scripts = 0
        self.feed(body)

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "nav" and attributes.get("aria-label") == "Report navigation":
            self.in_navigation = True
        elif tag == "section" and self.in_navigation:
            self.groups.append(attributes["aria-labelledby"])
        elif tag == "h2" and self.in_navigation:
            self.heading = attributes["id"]
        elif tag == "a" and self.in_navigation:
            self.links.append(attributes)
        elif tag == "a" and attributes.get("class") == "skip-link":
            self.skip = attributes
        elif tag == "main":
            self.main = attributes
        elif tag == "form":
            self.forms.append(attributes)
        elif tag == "input":
            self.inputs.append(attributes)
        elif tag == "script":
            self.scripts += 1

    def handle_endtag(self, tag):
        if tag == "nav" and self.in_navigation:
            self.in_navigation = False
        elif tag == "h2":
            self.heading = None

    def handle_data(self, data):
        if self.heading:
            self.headings[self.heading] = self.headings.get(self.heading, "") + data


def rendered(active="Term report", period=PERIOD, show_period=True):
    return page(
        active=active,
        title="Evidence",
        lede="Recorded observations",
        body="<p>Report body</p>",
        period=period,
        show_period=show_period,
    )


def test_every_existing_report_and_new_term_report_has_one_navigation_destination():
    console = Console(rendered())
    expected = {BASE + path for path in EXISTING_DESTINATIONS.values()} | {
        BASE + "/term-report",
        BASE + "/lesson-repairs",
    }
    paths = [urlsplit(link["href"]).path for link in console.links]
    assert set(paths) == expected
    assert len(paths) == len(expected)
    for link in console.links:
        assert parse_qs(urlsplit(link["href"]).query) == {
            "from": ["2026-12-01"],
            "until": ["2026-12-25"],
        }


def test_navigation_groups_have_unique_accessible_subject_headings():
    console = Console(rendered())
    assert len(console.groups) == len(set(console.groups)) == 5
    assert [console.headings[group] for group in console.groups] == [
        "Workspace",
        "Learning",
        "Lesson media",
        "Finance tools",
        "Reporting",
    ]


@pytest.mark.parametrize("label,path,_icon", PAGES)
def test_each_page_has_exactly_one_active_link_on_its_original_path(label, path, _icon):
    console = Console(rendered(active=label))
    selected = [link for link in console.links if link.get("aria-current") == "page"]
    assert len(selected) == 1
    assert urlsplit(selected[0]["href"]).path == BASE + path
    assert console.forms[0]["action"] == BASE + path


def test_skip_navigation_reaches_the_report_without_javascript():
    console = Console(rendered())
    assert console.skip["href"] == "#" + console.main["id"]
    assert console.main["tabindex"] == "-1"
    assert console.scripts == 1


def test_snapshots_keep_navigation_dates_without_adding_an_unwanted_period_form():
    console = Console(rendered(active="System health", show_period=False))
    assert console.forms == []
    assert all("from=2026-12-01" in link["href"] for link in console.links)


def test_no_period_navigation_preserves_old_unfiltered_links():
    console = Console(rendered(active="Overview", period=None))
    assert console.forms == []
    assert all(urlsplit(link["href"]).query == "" for link in console.links)


def test_period_presets_and_date_inputs_still_target_the_active_report():
    body = rendered(active="Term report")
    for first in ("2026-12-19", "2026-11-26", "2026-09-27"):
        assert f"{BASE}/term-report?from={first}&amp;until=2026-12-25" in body
    console = Console(body)
    dates = {row["name"]: row["value"] for row in console.inputs}
    assert dates == {"from": "2026-12-01", "until": "2026-12-25"}


def test_secondary_reports_keep_their_current_page_and_primary_family_context():
    body = rendered(active="Audio")
    assert 'class="report-library" data-current-report="Audio"' in body
    selected = [link for link in Console(body).links if link.get("aria-current") == "page"]
    assert len(selected) == 1 and urlsplit(selected[0]["href"]).path == BASE + "/audio"
    assert 'data-active-section="true"' in body


def test_cohort_navigation_only_passes_supported_filters_to_product_reports():
    console = Console(
        page(
            active="Learning outcomes",
            title="Evidence",
            lede="",
            body="",
            period=PERIOD,
            navigation_scope={
                "route": "school",
                "schoolId": "school-1",
                "classId": "class-2",
                "secret": "omit",
            },
        )
    )
    for link in console.links:
        query = parse_qs(urlsplit(link["href"]).query)
        assert "secret" not in query
        if urlsplit(link["href"]).path.endswith(
            ("/learning-outcomes", "/product-operations", "/term-report")
        ):
            assert query["route"] == ["school"]
            assert query["classId"] == ["class-2"]
        if urlsplit(link["href"]).path.endswith(("/health", "/images", "/audio")):
            assert "route" not in query and "schoolId" not in query
