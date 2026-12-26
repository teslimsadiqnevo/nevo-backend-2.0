"""A task-oriented entrance over the existing suppressed report capture."""

from datetime import UTC, datetime
from html import escape
from typing import Any

from nevo.ops.dashboard import presentation as ui
from nevo.ops.dashboard.outcomes import filters
from nevo.ops.dashboard.pages import table
from nevo.ops.dashboard.shell import BASE, Period, page

PRODUCTS = ("individual", "school", "unknown")


def _route(report: dict[str, Any], route: str) -> dict[str, Any]:
    routes = report.get("routes") or []
    if isinstance(routes, dict):
        return routes.get(route) or {}
    return next((row for row in routes if row.get("route") == route), {})


def _timestamp(raw: Any) -> str:
    if not isinstance(raw, str):
        return "Unknown"
    try:
        value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if value.tzinfo is None:
            return "Unknown timezone"
        text = value.astimezone(UTC).strftime("%d %b %Y, %H:%M UTC")
    except ValueError:
        return "Unknown"
    return f'<time title="{escape(raw)}">{escape(text)}</time>'


def render(data: dict[str, Any], period: Period) -> str:
    sources = {row["key"]: row for row in data.get("sources", [])}

    def source(key: str) -> dict[str, Any]:
        row = sources.get(key) or {}
        return (row.get("data") or {}) if row.get("status") == "available" else {}

    operations = source("productOperations")
    pipeline = operations.get("pipelineAccounts") or {}
    engagement = source("learningExperience").get("engagement") or {}
    mastery = source("outcomes").get("mastery") or {}
    selection = data.get("filters") or {}
    selected = selection.get("route", "all")
    routes = PRODUCTS if selected == "all" else (selected,)
    cohort = {key: str(value) for key, value in selection.items() if value is not None}

    def link(path: str, section: str = "") -> str:
        return escape(BASE + path + period.query(**cohort) + ("#" + section if section else ""))

    def evidence_row(
        label: str, path: str, section: str, report: dict[str, Any], key: str
    ) -> list[str]:
        return [f'<a href="{link(path, section)}">{escape(label)}</a>'] + [
            ui.display(ui.get(_route(report, route), key)) for route in routes
        ]

    headings = [("Evidence", False)] + [(ui.ROUTES.get(route, route), True) for route in routes]
    waits = [
        evidence_row(
            "Uploads waiting now",
            "/product-operations",
            "queues",
            pipeline,
            "pipeline.queueNow.waitingUploads",
        ),
        evidence_row(
            "Uploads processing now",
            "/product-operations",
            "queues",
            pipeline,
            "pipeline.queueNow.processingUploads",
        ),
        evidence_row(
            "Age checks on hold now",
            "/product-operations",
            "accounts",
            pipeline,
            "accounts.current.ageMismatchHolds",
        ),
        evidence_row(
            "Consent invitations pending now",
            "/product-operations",
            "accounts",
            pipeline,
            "accounts.consentInvitationsNow.livePending",
        ),
        evidence_row(
            "Preparation failures in period",
            "/product-operations",
            "preparation",
            pipeline,
            "pipeline.period.failedRuns",
        ),
    ]
    activity = [
        evidence_row(
            "Sessions started", "/learning-experience", "engagement", engagement, "sessions.started"
        ),
        evidence_row(
            "Verified completed sessions",
            "/learning-experience",
            "engagement",
            engagement,
            "sessions.verifiedCompleted",
        ),
        evidence_row(
            "Preparation runs ready",
            "/product-operations",
            "preparation",
            pipeline,
            "pipeline.period.readyRuns",
        ),
        evidence_row(
            "Reached transitions", "/learning-outcomes", "mastery", mastery, "movement.newlyReached"
        ),
    ]
    days = sorted(
        {
            row["day"]
            for route in routes
            for row in (ui.get(_route(pipeline, route), "pipeline.period.dailyTotals") or [])
        }
    )
    series = []
    for route in routes:
        observed = {
            row["day"]: row.get("readyRuns")
            for row in (ui.get(_route(pipeline, route), "pipeline.period.dailyTotals") or [])
        }
        series.append((ui.ROUTES.get(route, route), [observed.get(day) for day in days]))
    available = sum(row.get("status") == "available" for row in sources.values())
    coverage = (
        '<div class="overview-source-bar"><span class="coverage-indicator">'
        f"{available} of 4 report sources loaded</span>"
        f"<span>Snapshot {_timestamp(data.get('generatedAt'))}</span></div>"
    )
    reasons = {
        "source_row_limit": "Report limit reached. Try a smaller period or cohort.",
        "source_timeout": "Read timed out. Open the detailed report to investigate.",
        "source_unavailable": "Source unavailable. Open the detailed report to investigate.",
    }
    source_rows = [
        [
            escape(str(row.get("label", "Source"))),
            "Loaded" if row.get("status") == "available" else "Unavailable",
            _timestamp(source(row["key"]).get("generatedAt") or row.get("captureFinishedAt")),
            escape(
                reasons.get(row.get("errorCode"), "See detailed report for observation windows.")
            ),
        ]
        for row in sources.values()
    ]
    views = []
    display_routes = routes
    if selected == "all" and (selection.get("schoolId") or selection.get("classId")):
        display_routes = ("school", "individual", "unknown")
    for route in display_routes:
        product = ui.ROUTES.get(route, route)
        current = _route(pipeline, route)
        sessions = _route(engagement, route)
        summary = ui.metrics(
            [
                ui.metric(
                    "Uploads waiting",
                    [(product, ui.get(current, "pipeline.queueNow.waitingUploads"))],
                    "Current snapshot",
                ),
                ui.metric(
                    "Age checks on hold",
                    [(product, ui.get(current, "accounts.current.ageMismatchHolds"))],
                    "Current snapshot",
                ),
                ui.metric(
                    "Sessions started",
                    [(product, ui.get(sessions, "sessions.started"))],
                    "Selected period",
                ),
            ]
        )
        index = routes.index(route) + 1
        focused_headings = [("Evidence", False), (product, True)]
        detail = ui.disclosure(
            "Delivery and access",
            table(
                focused_headings,
                [[row[0], row[index]] for row in waits],
                "No reportable delivery evidence.",
            )
            + '<p class="panel-note">Current waits and selected-period failures '
            "have different windows. "
            "Inspect age and cause before treating a count as an incident.</p>",
        )
        detail += ui.disclosure(
            "Learning activity",
            table(
                focused_headings,
                [[row[0], row[index]] for row in activity],
                "No reportable learning activity.",
            )
            + '<p class="panel-note">Sessions, preparation runs and transitions '
            "are different units. "
            "Transitions can include re-attainment.</p>",
        )
        content = (
            summary
            + ui.trend(
                "Preparation throughput",
                days,
                [series[routes.index(route)]],
                "Ready runs by recorded finish date. Missing or withheld evidence stays unknown.",
            )
            + '<div class="overview-evidence">'
            + detail
            + "</div>"
        )
        views.append(("product-" + route, product, "", content))
    body = filters(data, period, report_path="/api/ops/term-report")
    if selected == "all":
        body = body.replace('<span class="filter-chip">All products</span>', "")
    if available < 4:
        body += (
            '<p class="overview-coverage-warning">Some evidence is unavailable. '
            '<a href="#snapshot-source-status" data-open-dialog="snapshot-details">'
            "View source status</a>.</p>"
        )
    if data.get("validationDataset"):
        body += '<p class="sample-notice">Preview with generated sample data. Not production.</p>'
    workspace = ui.workspace(views).replace(
        'aria-label="Report sections"', 'aria-label="Product view"'
    )
    body += '<div class="overview-product-focus">' + workspace + "</div>"
    comparison = (
        (
            '<details class="product-comparison"><summary>Compare products</summary><div>'
            "<h3>Delivery and access</h3>"
            + table(headings, waits, "No reportable delivery evidence.")
            + "<h3>Learning activity</h3>"
            + table(headings, activity, "No reportable learning activity.")
            + '<p class="panel-note">Products remain separate. — means unavailable or withheld.</p>'
            "</div></details>"
        )
        if len(routes) > 1
        else ""
    )
    metadata = ui.disclosure(
        "About this snapshot",
        '<span id="snapshot-source-status"></span>'
        + coverage
        + table(
            [
                ("Source", False),
                ("Coverage", False),
                ("Reported / captured at", False),
                ("Notes", False),
            ],
            source_rows,
            "No sources available.",
        )
        + '<p class="panel-note">Loaded reports are evidence availability, not measured uptime. '
        "0 is an observed zero; — means unavailable or withheld. Current snapshots are not "
        "historical states at the selected period end. "
        "Product populations are never added together.</p>"
        + f'<a href="{link("/term-report")}">Open the full term report and captured exports</a>',
    ).replace(
        '<details class="detail-card">', '<details id="snapshot-details" class="detail-card">'
    )
    body += (
        '<div class="overview-footer"><div class="overview-tools">'
        + comparison
        + metadata
        + "</div>"
        + f'<a href="{link("/health")}" aria-label="Open system health" '
        'class="overview-health-link">'
        "System health</a></div>"
    )
    return page(
        navigation_scope=data.get("filters"),
        active="Operations overview",
        title="Overview",
        lede="Delivery, access and learning at a glance.",
        body=body,
        period=period,
        show_period=False,
    )
