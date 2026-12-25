"""One captured report, with matching privacy-safe HTML and archive downloads."""

import base64
import json
from datetime import UTC, datetime
from html import escape
from typing import Any

from nevo.ops.dashboard import learning_experience, money_obligations, outcomes, product_operations
from nevo.ops.dashboard.pages import card, table
from nevo.ops.dashboard.shell import BASE, Period, page

SOURCE_PATHS = {
    "outcomes": "/learning-outcomes",
    "learningExperience": "/learning-experience",
    "productOperations": "/product-operations",
    "moneyObligations": "/money-obligations",
}
STATE_LABELS = {
    "sources_loaded": "All source reports loaded",
    "partial": "Some source reports are unavailable",
    "unavailable": "Source reports are unavailable",
}


def _items(value: Any) -> list[Any]:
    return value if isinstance(value, list) else [] if value is None else [value]


def _list(items: Any) -> str:
    return "<ul>" + "".join(f"<li>{escape(str(item))}</li>" for item in _items(items)) + "</ul>"


def _timestamp(item: Any) -> str:
    if not isinstance(item, str):
        return outcomes.value(item)
    try:
        observed = datetime.fromisoformat(item.replace("Z", "+00:00"))
    except ValueError:
        return outcomes.value(item)
    if observed.tzinfo is None:
        return outcomes.value(item)
    observed = observed.astimezone(UTC)
    return (
        f'<time datetime="{escape(item)}" title="{escape(item)}">'
        f"{observed:%d %b %Y, %H:%M:%S} UTC</time>"
    )


def _download(content: str, media_type: str, filename: str, label: str) -> str:
    encoded = base64.b64encode(content.encode()).decode("ascii")
    return (
        f'<a download="{escape(filename)}" href="data:{media_type};base64,{encoded}">'
        f"{escape(label)}</a>"
    )


def _source_html(key: str, data: dict[str, Any]) -> str:
    if key == "outcomes":
        return (
            outcomes.mastery_sections(data)
            + outcomes.follow_up_sections(data)
            + outcomes.school_sections(data)
        )
    if key == "learningExperience":
        return (
            learning_experience.affect_sections(data)
            + learning_experience.scaffold_sections(data)
            + learning_experience.calibration_sections(data)
            + learning_experience.reading_sections(data)
            + learning_experience.engagement_sections(data)
        )
    if key == "productOperations":
        return (
            product_operations.pipeline_sections(data)
            + product_operations.account_sections(data)
            + product_operations.economics_sections(data)
            + product_operations.health_sections(data)
        )
    if key == "moneyObligations":
        configuration = data.get("currentPaymentConfiguration") or {}
        return (
            card(
                "Current payment configuration",
                "Configuration is separate from historical transaction mode and settlement.",
                table(
                    [("Mode", False), ("Coverage", False), ("Observed UTC", False)],
                    [
                        [
                            outcomes.value(configuration.get("mode")),
                            outcomes.status(configuration),
                            outcomes.value(configuration.get("asOf")),
                        ]
                    ],
                    "No configuration observation.",
                ),
            )
            + money_obligations.school_sections(data)
            + money_obligations.individual_sections(data)
            + money_obligations.obligation_sections(data)
        )
    return "<p>No supported presentation for this source.</p>"


def _source_markdown(key: str, data: dict[str, Any]) -> str:
    renderers = {
        "outcomes": outcomes.term_report,
        "learningExperience": learning_experience.term_report,
        "productOperations": product_operations.term_report,
        "moneyObligations": money_obligations.term_report,
    }
    renderer = renderers.get(key)
    return renderer(data) if renderer else "Source presentation unavailable.\n"


def markdown_report(data: dict[str, Any]) -> str:
    period = data["period"]
    manifest = data.get("manifest") or {}
    lines = [
        "# Nevo integrated term evidence",
        "",
        f"Capture: {data.get('captureId')}",
        f"Generated UTC: {data.get('generatedAt')}",
        f"Report version: {data.get('reportVersion')}",
        f"Period: {period.get('from')} to {period.get('untilExclusive')} (exclusive), UTC.",
        f"Filters: {json.dumps(data.get('filters') or {}, sort_keys=True)}",
        f"Source loading: {STATE_LABELS.get(str(data.get('status')), 'Unavailable')}",
        f"Code commit: {manifest.get('codeCommit') or 'unavailable'}",
        f"Expected schema: {manifest.get('expectedSchemaRevision') or 'unavailable'}",
        "",
        "Save the JSON artifact to preserve this capture's complete suppressed aggregates and "
        "source observation windows. A later request can observe changed current state. "
        "Source loading does not mean all measurement requirements are complete.",
        "",
        "## Definitions",
        "",
    ]
    if data.get("validationDataset"):
        lines.append("VALIDATION SAMPLE: generated local data, not production.")
    for item in data.get("definitions", []):
        lines.append(f"- {item.get('label')}: {item.get('definition')}")
    lines.extend(["", "## Coverage and unresolved dependencies", ""])
    for item in data.get("coverage", []):
        lines.append(f"### {item.get('section')}. {item.get('title')} — {item.get('status')}")
        lines.extend(f"- Available: {text}" for text in _items(item.get("availableEvidence")))
        lines.extend(f"- Dependency: {text}" for text in _items(item.get("dependencies")))
    for source in data.get("sources", []):
        lines.extend(["", f"## {source.get('label')}", ""])
        lines.append(f"Capture started UTC: {source.get('captureStartedAt')}")
        lines.append(f"Capture finished UTC: {source.get('captureFinishedAt')}")
        if source.get("status") != "available" or not isinstance(source.get("data"), dict):
            lines.append(f"Unavailable: {source.get('errorCode') or 'source_unavailable'}.")
            continue
        text = _source_markdown(source["key"], source["data"])
        lines.extend("##" + line if line.startswith("#") else line for line in text.splitlines())
    lines.extend(["", "## Interpretation and archive limits", ""])
    lines.extend(f"- {text}" for text in data.get("limitations", []))
    return "\n".join(lines) + "\n"


def render(data: dict[str, Any], period: Period) -> str:
    capture_id = str(data.get("captureId") or "unavailable")
    assessment = escape(STATE_LABELS.get(str(data.get("status")), "Unavailable"))
    body = outcomes.filters(data, period, report_path="/api/ops/term-report")
    body = body.replace("Download term report", "Capture fresh Markdown").replace(
        "View aggregate JSON", "Capture fresh JSON"
    )
    if data.get("validationDataset"):
        body = (
            card(
                "Validation sample",
                "Generated local benchmark data, not production.",
                "",
            )
            + body
        )
    source_rows = []
    for source in data.get("sources", []):
        source_rows.append(
            [
                outcomes.value(source.get("label")),
                "Loaded" if source.get("status") == "available" else "Unavailable",
                _timestamp(source.get("captureStartedAt")),
                _timestamp(source.get("captureFinishedAt")),
                outcomes.value(source.get("errorCode")),
            ]
        )
    body += card(
        "Capture and source availability",
        "These are sequential observations, not one atomic historical snapshot. "
        "Current state can change. Saving this capture preserves the values shown; "
        "loading every source does not complete missing measurement requirements.",
        f"<p><strong>{assessment}</strong></p>"
        f'<p>Capture <span style="overflow-wrap:anywhere">{escape(capture_id)}</span>'
        f" · {_timestamp(data.get('generatedAt'))}</p>"
        + table(
            [
                ("Source", False),
                ("Availability", False),
                ("Started UTC", False),
                ("Finished UTC", False),
                ("Reason", False),
            ],
            source_rows,
            "No sources loaded.",
        ),
    )
    artifact = json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2)
    body += card(
        "Save this exact capture",
        "These downloads use the values already captured on this page. Fresh report links "
        "above create a new capture. JSON includes the complete aggregate artifact and manifest.",
        "<p>"
        + _download(
            artifact, "application/json", f"nevo-term-{capture_id}.json", "Save captured JSON"
        )
        + " · "
        + _download(
            markdown_report(data),
            "text/markdown",
            f"nevo-term-{capture_id}.md",
            "Save captured Markdown",
        )
        + "</p>",
    )
    coverage_rows = []
    for item in data.get("coverage", []):
        coverage_rows.append(
            [
                outcomes.value(item.get("section")),
                outcomes.value(item.get("title")),
                outcomes.value(str(item.get("status", "unavailable")).replace("_", " ")),
                '<div class="w">' + _list(item.get("availableEvidence", [])) + "</div>",
                '<div class="w">' + _list(item.get("dependencies", [])) + "</div>",
            ]
        )
    body += card(
        "All 18 specification sections",
        "Partial and missing requirements remain visible. "
        "Unavailable evidence is not zero activity.",
        table(
            [
                (label, False)
                for label in (
                    "Section",
                    "Area",
                    "Coverage",
                    "Available evidence",
                    "Open dependencies",
                )
            ],
            coverage_rows,
            "No coverage inventory.",
        ),
    )
    for source in data.get("sources", []):
        label = escape(str(source.get("label", "Source")))
        link = SOURCE_PATHS.get(source.get("key"))
        source_data = source.get("data")
        if source.get("status") == "available" and isinstance(source_data, dict):
            content = _source_html(source["key"], source_data)
            if link:
                cohort = {
                    key: str(item)
                    for key, item in (data.get("filters") or {}).items()
                    if item is not None
                }
                target = escape(BASE + link + period.query(**cohort))
                content = f'<p><a href="{target}">Open a fresh {label} view</a></p>' + content
        else:
            content = (
                "<p>Evidence unavailable: "
                + outcomes.value(source.get("errorCode"))
                + ". Counts are not filled with zero.</p>"
            )
        body += f'<details class="table term-source"><summary>{label}</summary>{content}</details>'
    definitions = [
        [outcomes.value(item.get("label")), outcomes.value(item.get("definition"))]
        for item in data.get("definitions", [])
    ]
    body += card(
        "Measurement definitions",
        "",
        table([("Measure", False), ("Definition", False)], definitions, "No definitions."),
    )
    body += card("Interpretation and archive limits", "", _list(data.get("limitations", [])))
    return page(
        active="Term report",
        title="Integrated term report",
        lede="Learning, teaching, operations, money and obligations "
        "from one captured set of aggregate reports.",
        body=body,
        period=period,
        show_period=False,
    )
