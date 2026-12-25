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
    body = filters(data, period, report_path="/api/ops/term-report") + coverage
    if data.get("validationDataset"):
        body += '<p class="sample-notice">Preview with generated sample data. Not production.</p>'
    body += (
        '<div class="operations-layout"><div class="operations-main">'
        '<section class="work-panel"><div class="section-heading"><div>'
        "<h2>Delivery and access</h2>"
        "<p>Start with waiting work, then inspect its age and cause.</p>"
        "</div></div>"
        + table(headings, waits, "No reportable delivery evidence.")
        + '<p class="panel-note">Current waits and selected-period failures '
        "have different windows. "
        "A count alone does not establish an incident.</p></section>"
        + ui.trend(
            "Preparation throughput",
            days,
            series,
            "Ready runs by recorded finish date. Gaps are unknown; products stay separate.",
        )
        + '<section class="work-panel"><div class="section-heading"><div>'
        "<h2>Learning activity</h2><p>Recorded in the selected period, by product.</p></div></div>"
        + table(headings, activity, "No reportable learning activity.")
        + '<p class="panel-note">Transitions can include re-attainment. Sessions, learners and '
        "preparation runs are different units.</p></section></div>"
        '<aside class="operations-aside" aria-label="Investigation routes">'
        '<section class="diagnosis-panel"><span class="diagnosis-mark" aria-hidden="true">'
        '<svg viewBox="0 0 24 24" width="24" height="24" fill="none" '
        'stroke="currentColor" stroke-width="1.7"><path d="M3 12h4l2.5-6 5 12 2.5-6h4"/>'
        "</svg></span><h2>Check the system</h2><p>Inspect service observations, worker queues "
        "and the "
        "responding build before deciding what is wrong.</p>"
        f'<a href="{link("/health")}" class="diagnosis-action">Open system health</a>'
        '<p class="diagnosis-note">Loaded reports are evidence availability, '
        "not measured uptime.</p>"
        '</section><section class="investigation-list"><h2>Follow an issue</h2>'
        f'<a href="{link("/product-operations", "preparation")}"><strong>Lesson is delayed</strong>'
        "<span>Preparation, safety review and current queues</span></a>"
        f'<a href="{link("/product-operations", "accounts")}"><strong>Learner cannot start</strong>'
        "<span>Account holds, consent and guardian waits</span></a>"
        f'<a href="{link("/product-operations", "costs")}"><strong>Costs look unusual</strong>'
        "<span>Provider estimates, unknown prices and credits</span></a>"
        f'<a href="{link("/money-obligations", "individual")}">'
        "<strong>Payment or access issue</strong>"
        "<span>Checkout records and current entitlement</span></a></section>"
        '<section class="reading-key"><h2>Read the '
        "evidence</h2><p><strong>0</strong> is an observed "
        "zero. <strong>—</strong> means unavailable or withheld.</p><p>Individual, school and "
        "unattributed populations are never added together.</p></section></aside></div>"
    )
    body += ui.disclosure(
        "Source cutoffs and interpretation",
        table(
            [
                ("Source", False),
                ("Coverage", False),
                ("Reported / captured at", False),
                ("Notes", False),
            ],
            source_rows,
            "No sources available.",
        )
        + '<p class="panel-note">This overview reuses the existing aggregate reports. '
        "Check each detailed report for its observed cutoff, privacy suppression and source caps. "
        "Current snapshots are not historical states at the end of the selected period.</p>"
        + f'<a href="{link("/term-report")}">Open the full term report and captured exports</a>',
    )
    return page(
        active="Operations overview",
        title="Operations overview",
        lede="Understand the workload. Find the evidence. Choose the next check.",
        body=body,
        period=period,
        show_period=False,
    )
