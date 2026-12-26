"""A report-shaped view of observed learning evidence, with honest coverage gaps."""

from html import escape
from typing import Any

from nevo.ops.dashboard import presentation as ui
from nevo.ops.dashboard.pages import card, table
from nevo.ops.dashboard.shell import Period, page

ROUTE_NAMES = {
    "all": "All products",
    "individual": "Individual",
    "school": "School",
    "unknown": "Unattributed",
}
LEVEL_NAMES = {
    "knowing_and_understanding": "Knowing and understanding",
    "application": "Application",
    "analysis_and_evaluation": "Analysis and evaluation",
}


def value(item: Any) -> str:
    if item is None:
        return "—"
    if isinstance(item, int):
        return f"{item:,}"
    if isinstance(item, float):
        return f"{item:,.1f}"
    return escape(str(item))


def status(item: dict[str, Any]) -> str:
    if item.get("suppressed") or item.get("status") == "suppressed":
        return "Too few to report"
    return escape(str(item.get("status", "unavailable")).replace("_", " ").capitalize())


def filters(
    data: dict[str, Any], period: Period, *, report_path: str = "/api/ops/learning-outcomes"
) -> str:
    selected = data["filters"]
    options = "".join(
        f'<option value="{route}"{" selected" if selected["route"] == route else ""}>'
        f"{name}</option>"
        for route, name in ROUTE_NAMES.items()
        if route != "unknown"
    )
    params = {"route": selected["route"]}
    for key in ("schoolId", "classId"):
        if selected.get(key):
            params[key] = selected[key]
    query = period.query(**params)
    scope = ROUTE_NAMES.get(selected["route"], "All products")
    scope_chip = (
        f'<span class="filter-chip">{escape(scope)}</span>' if selected["route"] != "all" else ""
    )
    cohort = "".join(
        f'<span class="filter-chip">{label}: {escape(str(selected[key])[:8])}</span>'
        for key, label in (("schoolId", "School"), ("classId", "Class"))
        if selected.get(key)
    )
    return (
        '<section class="report-filter-bar" aria-label="Report filters">'
        f'<div class="filter-context"><strong>{escape(period.label())} · UTC</strong>'
        f"{scope_chip}{cohort}</div>"
        '<div class="filter-actions"><details class="filter-'
        'drawer"><summary>Change filters</summary>'
        '<form method="get">'
        '<label>From<input type="date" name="from" '
        f'value="{period.first.isoformat()}" required></label>'
        '<label>Until<input type="date" name="until" '
        f'value="{period.last.isoformat()}" required></label>'
        f'<label>Product<select name="route">{options}</select></label>'
        '<label>School<input name="schoolId" '
        f'value="{escape(selected.get("schoolId") or "")}" '
        'placeholder="Optional school reference"></label>'
        '<label>Class<input name="classId" '
        f'value="{escape(selected.get("classId") or "")}" '
        'placeholder="Optional class reference"></label>'
        '<button type="submit">Apply filters</button></form></details>'
        '<details class="export-menu"><summary>Export</summary><div class="export-links">'
        f'<a href="{escape(report_path)}/report.md{escape(query)}">Download term report</a>'
        f'<a href="{escape(report_path)}{escape(query)}">View aggregate JSON</a>'
        "</div></details></div></section>"
    )


def mastery_sections(data: dict[str, Any]) -> str:
    report = data["mastery"]
    current_rows, movement_rows = [], []
    for route, summary in report.get("routes", {}).items():
        name = ROUTE_NAMES.get(route, route)
        current = summary.get("current") or {}
        for level, label in LEVEL_NAMES.items():
            distribution = (current.get("levels") or {}).get(level) or {}
            current_rows.append(
                [escape(name), label, status(current or summary)]
                + [
                    value(distribution.get(key))
                    for key in ("reached", "working", "not_yet", "no_evidence")
                ]
            )
        movement = summary.get("movement") or {}
        duration = movement.get("timeToReachSeconds") or {}
        movement_rows.append(
            [escape(name), status(movement or summary)]
            + [
                value(movement.get(key))
                for key in ("newlyReached", "regressions", "stateChanges", "updates")
            ]
            + [value(duration.get("median"))]
        )
    current = card(
        "Mastery now",
        "Current snapshot across observed concepts, rather than the selected end date. "
        "Concepts without any recorded exposure are outside this population.",
        table(
            [
                ("Product", False),
                ("Level", False),
                ("Coverage", False),
                ("Reached", True),
                ("Working", True),
                ("Not yet", True),
                ("No level evidence", True),
            ],
            current_rows,
            "No current mastery evidence is available.",
        ),
    )
    changes = card(
        "Observed movement in the selected period",
        "Reached transitions may include re-attainment at the same learner/concept/level. "
        "Durations use fully observed histories only; the median is in seconds. "
        "A dash means withheld or unavailable.",
        table(
            [
                ("Product", False),
                ("Coverage", False),
                ("Reached transitions", True),
                ("Regressions", True),
                ("State changes", True),
                ("Recorded updates", True),
                ("Median time to reach", True),
            ],
            movement_rows,
            "No observed transitions in this period.",
        ),
    )
    steps = []
    for row in report.get("steps", []):
        outcomes = row.get("firstAttemptOutcomes") or {}
        steps.append(
            [
                value(row.get("questionId") or row.get("stepId")),
                value(row.get("route")),
                value(row.get("attempts")),
                value(row.get("learnerCount")),
                value(outcomes.get("wrongFirstThenCorrect")),
                value(outcomes.get("wrongFirstNotCorrectWithinWindow")),
            ]
        )
    return (
        current
        + changes
        + card(
            "Steps needing attention",
            "Rankings concern comparable recorded step versions. Small samples are withheld. "
            "Common failures are a reason to investigate the material and explanation.",
            table(
                [
                    ("Step reference", False),
                    ("Product", False),
                    ("Attempts", True),
                    ("Learners", True),
                    ("Missed then passed", True),
                    ("Missed, no pass observed", True),
                ],
                steps,
                "No reportable step groups in this period.",
            ),
        )
    )


def follow_up_sections(data: dict[str, Any]) -> str:
    intervention_rows, return_rows, window_rows, schedule_rows = [], [], [], []
    for route in data["followUp"].get("routes", []):
        name = ROUTE_NAMES.get(route["route"], route["route"])
        interventions = route.get("interventions", {})
        for mechanic in interventions.get("mechanics", []):
            intervention_rows.append(
                [escape(name), value(mechanic.get("label")), status(mechanic)]
                + [
                    value(mechanic.get(key))
                    for key in (
                        "observedSignals",
                        "offeredSignals",
                        "takenSignals",
                        "completedSignals",
                        "subsequentEvidenceAssociations",
                        "newlyReachedAfter",
                        "followUpPending",
                    )
                ]
            )
        retention = route.get("retention", {})
        return_rows.append(
            [escape(name), status(retention)]
            + [
                value(retention.get(key))
                for key in (
                    "returnsObserved",
                    "independentRecall",
                    "supportedRecall",
                    "notRecalled",
                    "historyUnavailable",
                )
            ]
        )
        for key, label in (
            ("weekReturns", "6 to under 9 days"),
            ("monthReturns", "27 to under 34 days"),
        ):
            window = retention.get(key) or {}
            window_rows.append(
                [escape(name), label]
                + [
                    value(window.get(metric))
                    for metric in (
                        "returnsObserved",
                        "independentRecall",
                        "supportedRecall",
                        "notRecalled",
                    )
                ]
            )
        schedule = retention.get("currentSchedule") or {}
        schedule_rows.append(
            [escape(name), status(schedule)]
            + [value(schedule.get(metric)) for metric in ("scheduled", "due", "notDue")]
        )
    return (
        card(
            "Interventions and what followed",
            "Offers, uptake and subsequent evidence are separate observations. "
            "Temporal associations do not establish causation; overlapping exposures "
            "and incomplete capture prevent a success rate.",
            table(
                [
                    ("Product", False),
                    ("Mechanic", False),
                    ("Coverage", False),
                    ("Recorded signals", True),
                    ("Offered", True),
                    ("Taken", True),
                    ("Completed", True),
                    ("Follow-up observed", True),
                    ("Reached afterwards", True),
                    ("Follow-up pending", True),
                ],
                intervention_rows,
                "No reportable intervention evidence in this period.",
            ),
        )
        + card(
            "Spaced return and retention",
            "Initial learning is separate from a later return. "
            "Missing returns are not failed recall. "
            "Historical missed opportunities need a complete lifecycle record.",
            table(
                [
                    ("Product", False),
                    ("Coverage", False),
                    ("Returns observed", True),
                    ("Independent recall", True),
                    ("Supported recall", True),
                    ("Not recalled", True),
                    ("Prior history unavailable", True),
                ],
                return_rows,
                "No reportable return evidence.",
            ),
        )
        + card(
            "Recall at later returns",
            "Descriptive delay windows since the prior recorded review. Missing return evidence "
            "is separate from a learner returning and not recalling.",
            table(
                [
                    ("Product", False),
                    ("Delay", False),
                    ("Observed returns", True),
                    ("Independent recall", True),
                    ("Supported recall", True),
                    ("Not recalled", True),
                ],
                window_rows,
                "No reportable return windows.",
            ),
        )
        + card(
            "Review schedule now",
            "Current learner/concept schedules. Historical scheduled and missed opportunities "
            "need a complete lifecycle record.",
            table(
                [
                    ("Product", False),
                    ("Coverage", False),
                    ("Scheduled", True),
                    ("Due", True),
                    ("Not yet due", True),
                ],
                schedule_rows,
                "No current schedule evidence.",
            ),
        )
    )


def school_sections(data: dict[str, Any]) -> str:
    report = data["schoolResults"]
    rows, comparisons = [], []
    for assessment in report.get("assessments", []):
        rows.append(
            [
                value(assessment.get("title")),
                value(assessment.get("subject")),
                value(assessment.get("academicPeriod")),
                "Too few to report" if assessment.get("suppressed") else "Available",
                value((assessment.get("statusCounts") or {}).get("scored")),
                value(assessment.get("scoredMeanPercent")),
            ]
        )
        comparison = assessment.get("comparison") or {}
        for concept in comparison.get("concepts", []):
            for key, label in LEVEL_NAMES.items():
                counts = (concept.get("levels") or {}).get(key) or {}
                comparisons.append(
                    [value(assessment.get("title")), value(concept.get("conceptId")), label]
                    + [
                        value(counts.get(state))
                        for state in ("reached", "working", "not", "no_evidence")
                    ]
                )
    return card(
        "The school's own assessment results",
        "External marks retain their scale and provenance. Comparison uses current Nevo mastery, "
        "rather than mastery reconstructed at the exam date. "
        "Authorized school staff enter results through the school assessment API.",
        table(
            [
                ("Assessment", False),
                ("Subject", False),
                ("Academic period", False),
                ("Coverage", False),
                ("Scored results", True),
                ("Mean percent", True),
            ],
            rows,
            "Not applicable to individual learners."
            if report.get("status") == "not_applicable"
            else escape(
                str(report.get("reason") or "No reportable external results in this period.")
            ),
        ),
    ) + card(
        "Mastery alongside external marks",
        "Only explicitly mapped school concepts and the assessment cohort are compared. "
        "These states describe current mastery; marks retain their own assessment date and scale.",
        table(
            [
                ("Assessment", False),
                ("Concept reference", False),
                ("Level", False),
                ("Reached", True),
                ("Working", True),
                ("Not yet", True),
                ("No evidence", True),
            ],
            comparisons,
            "No reportable, explicitly mapped concept comparison.",
        ),
    )


def render(data: dict[str, Any], period: Period) -> str:
    limitations = list(data.get("interpretation", []))
    limitations += data.get("followUp", {}).get("limitations", [])
    limitations += data.get("schoolResults", {}).get("limitations", [])
    if data.get("schoolResults", {}).get("reason"):
        limitations.append(str(data["schoolResults"]["reason"]))
    coverage = data.get("mastery", {}).get("coverage", {})
    for key, item in coverage.items():
        if isinstance(item, str):
            limitations.append(f"{key}: {item}")
    body = filters(data, period)
    mastery = data.get("mastery") or {}
    summary = ui.metrics(
        [
            ui.metric("Learners with retained evidence", ui.route_values(mastery, "learnerCount")),
            ui.metric(
                "Reached transitions",
                ui.route_values(mastery, "movement.newlyReached"),
                "Recorded in the selected period",
            ),
            ui.metric("Regressions", ui.route_values(mastery, "movement.regressions")),
            ui.metric("Recorded level updates", ui.route_values(mastery, "movement.updates")),
        ]
    )
    movement = (
        '<div class="chart-grid">'
        + ui.bars(
            "Reached transitions by product",
            ui.route_values(mastery, "movement.newlyReached"),
            note="Recorded transitions, including re-attainment.",
        )
        + ui.bars("Regressions by product", ui.route_values(mastery, "movement.regressions"))
        + "</div>"
    )
    collection_rows = [
        [ROUTE_NAMES.get(route, escape(route)), "Enabled" if enabled else "Disabled"]
        for route, enabled in (coverage.get("levelCollection") or {}).items()
    ]
    collection = table(
        [("Product", False), ("Per-level collection", False)], collection_rows, "Unknown"
    )
    product_views = []
    for route in ui.product_routes(data):
        product_views.append(
            (
                route,
                ui.metrics(
                    [
                        ui.product_metric(
                            mastery,
                            route,
                            "learnerCount",
                            "Learners with evidence",
                            "Retained source population",
                        ),
                        ui.product_metric(
                            mastery,
                            route,
                            "movement.newlyReached",
                            "Reached transitions",
                            "Selected period",
                        ),
                        ui.product_metric(
                            mastery, route, "movement.regressions", "Regressions", "Selected period"
                        ),
                    ]
                )
                + ui.bars(
                    "Recorded mastery movement",
                    [
                        ("Reached", ui.product_value(mastery, "movement.newlyReached", route)),
                        ("Regressions", ui.product_value(mastery, "movement.regressions", route)),
                        ("Level updates", ui.product_value(mastery, "movement.updates", route)),
                    ],
                    note=(
                        "Observed counts can overlap. Re-attainment can count again; "
                        "this is not a partition."
                    ),
                ),
            )
        )
    overview = ui.product_focus(product_views, key="outcome-summary")
    overview += ui.dialog("Compare products", summary + movement)
    body += ui.workspace(
        [
            ("overview", "Overview", "A quick read of recorded learning evidence.", overview),
            (
                "mastery",
                "Mastery & steps",
                "Current mastery, period movement and steps needing investigation.",
                mastery_sections(data),
            ),
            (
                "reviews",
                "Support & reviews",
                "Recorded responses and subsequent evidence, without causal claims.",
                follow_up_sections(data),
            ),
            (
                "school-results",
                "School results",
                "External assessments and aligned comparisons where evidence is available.",
                school_sections(data),
            ),
        ]
    )
    body += ui.disclosure(
        "Definitions, collection settings & evidence limits",
        collection
        + "<p>Disabled collection does not mean learners made no progress.</p>"
        + "<ul>"
        + "".join(f"<li>{escape(str(item))}</li>" for item in limitations)
        + "</ul>",
    )
    return page(
        navigation_scope=data.get("filters"),
        active="Learning outcomes",
        title="Learning outcomes",
        lede="What moved, what preceded it, and whether it held. Missing evidence stays visible.",
        body=body,
        period=period,
        show_period=False,
    )


def term_report(data: dict[str, Any]) -> str:
    """A reproducible, de-identified narrative from already-suppressed aggregates."""
    lines = [
        "# Nevo learning outcomes",
        "",
        f"Period: {data['period']['from']} to {data['period']['untilExclusive']} (exclusive), UTC.",
        "",
        f"Product: {ROUTE_NAMES[data['filters']['route']]}",
        "",
        "Current mastery is a current snapshot; movement uses the selected period.",
        "",
    ]
    for route, summary in data["mastery"].get("routes", {}).items():
        lines += [f"## {ROUTE_NAMES.get(route, route)}", ""]
        if summary.get("suppressed"):
            lines += ["Too few to report; counts are withheld.", ""]
            continue
        movement = summary.get("movement") or {}
        for key, label in (
            ("newlyReached", "Observed transitions to reached, including re-attainment"),
            ("regressions", "Observed regressions"),
            ("updates", "Recorded mastery updates"),
        ):
            item = movement.get(key)
            lines.append(f"- {label}: {item if item is not None else 'withheld or unavailable'}")
        lines.append("")
    lines += ["## Interventions and subsequent evidence", ""]
    for route in data["followUp"].get("routes", []):
        name = ROUTE_NAMES.get(route["route"], route["route"])
        section = route.get("interventions") or {}
        if section.get("suppressed"):
            lines += [f"{name}: intervention figures withheld for small groups.", ""]
            continue
        for mechanic in section.get("mechanics", []):
            label = str(mechanic.get("label", "Intervention")).replace("\n", " ")
            parts = []
            for key, text in (
                ("observedSignals", "recorded signals"),
                ("subsequentEvidenceAssociations", "subsequent evidence associations"),
                ("newlyReachedAfter", "newly reached afterwards"),
                ("followUpPending", "pending follow-up"),
            ):
                observed = mechanic.get(key)
                parts.append(
                    f"{text}: {observed if observed is not None else 'unavailable/withheld'}"
                )
            lines.append(f"- {name}, {label}: " + "; ".join(parts) + ".")
        lines.append("")
    lines += ["## Spaced return and retention", ""]
    for route in data["followUp"].get("routes", []):
        name = ROUTE_NAMES.get(route["route"], route["route"])
        section = route.get("retention") or {}
        if section.get("suppressed"):
            lines += [f"{name}: return evidence withheld for small groups.", ""]
            continue
        parts = []
        for key, text in (
            ("returnsObserved", "returns observed"),
            ("independentRecall", "independent recall"),
            ("supportedRecall", "supported recall"),
            ("notRecalled", "not recalled"),
            ("historyUnavailable", "prior history unavailable"),
        ):
            observed = section.get(key)
            parts.append(f"{text}: {observed if observed is not None else 'unavailable/withheld'}")
        lines += [f"{name}: " + "; ".join(parts) + ".", ""]
    lines += ["## External school assessments", ""]
    assessments = data["schoolResults"].get("assessments", [])
    if not assessments:
        note = (
            "Not applicable to individual learners."
            if data["schoolResults"].get("status") == "not_applicable"
            else str(
                data["schoolResults"].get("reason")
                or "No reportable external results in the selected school cohort/period."
            )
        )
        lines += [note, ""]
    for index, assessment in enumerate(assessments, start=1):
        if assessment.get("suppressed"):
            lines += [f"Assessment {index}: withheld for small groups.", ""]
            continue
        scored = (assessment.get("statusCounts") or {}).get("scored")
        mean = assessment.get("scoredMeanPercent")
        lines += [
            f"Assessment {index}: scored results {scored if scored is not None else 'withheld'}; "
            f"mean percent {mean if mean is not None else 'withheld'}. "
            "Mapped mastery comparisons describe current state, not state at the exam date.",
            "",
        ]
    lines += ["## Interpretation and limitations", ""]
    for item in data.get("interpretation", []) + data.get("followUp", {}).get("limitations", []):
        lines.append(f"- {item}")
    lines += [
        "",
        "Intervention success rates and causal claims are not inferred from temporal proximity.",
        "External school results remain a separate measure from Nevo mastery.",
        "",
    ]
    return "\n".join(lines)
