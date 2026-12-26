"""An evidence-led operations view. Configuration is never a successful probe."""

from datetime import UTC, datetime
from html import escape
from typing import Any

from nevo.ops.dashboard import presentation as ui
from nevo.ops.dashboard.pages import (
    NONE,
    OPERATIONS,
    PROVIDERS,
    card,
    reason_label,
    table,
    tile,
    words,
)
from nevo.ops.dashboard.shell import BASE, Period, page

# One vocabulary and treatment across the entire page; text accompanies colour.
STATES = {
    "info": ("info", "Observed"),
    "warning": ("warning", "Review failures"),
    "ok": ("healthy", "Healthy"),
    "working": ("healthy", "Working"),
    "up_to_date": ("healthy", "Up to date"),
    "running": ("healthy", "Running locally"),
    "configured": ("info", "Configured"),
    "live": ("info", "Live mode"),
    "test": ("warning", "Test mode"),
    "unknown": ("unknown", "Unknown"),
    "not_configured": ("warning", "Not configured"),
    "fallback_only": ("warning", "Fallback only"),
    "disabled": ("warning", "Disabled"),
    "placeholder": ("warning", "Placeholder"),
    "behind": ("critical", "Migration needed"),
    "unreachable": ("critical", "Unreachable"),
    "failing": ("critical", "Failing"),
    "failed": ("critical", "Failed"),
    "error": ("critical", "Error"),
    "separate_process": ("info", "Separate worker"),
    "expected": ("info", "Expected limit"),
    "stale": ("unknown", "Stale evidence"),
    "unavailable": ("unknown", "Unavailable"),
}


def badge(state: str) -> str:
    tone, label = STATES.get(state, ("unknown", words(state.replace("_", " "))))
    return f'<span class="status {tone}"><i aria-hidden="true"></i>{escape(label)}</span>'


def timestamp(value: str | datetime | None, now: datetime) -> str:
    if not value:
        return '<span class="muted">No observation</span>'
    try:
        at = (
            value
            if isinstance(value, datetime)
            else datetime.fromisoformat(value.replace("Z", "+00:00"))
        )
        at = at.astimezone(UTC)
        seconds = max(0, int((now - at).total_seconds()))
        age = (
            f"{seconds // 86400}d"
            if seconds >= 86400
            else (f"{seconds // 3600}h" if seconds >= 3600 else f"{seconds // 60}m")
        )
        return (
            f'<time datetime="{at.isoformat()}">{at:%d %b %Y, %H:%M UTC}</time>'
            f'<small class="cell-note">{age} ago</small>'
        )
    except (ValueError, TypeError):
        return escape(str(value))


def render(details: dict[str, str], period: Period, evidence: dict[str, Any]) -> str:
    now = datetime.now(UTC)
    alerts: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    checks: list[tuple[str, str, str, str, str, str]] = []

    def check(key: str, label: str, section: str, meaning: str, action: str) -> None:
        if key not in details:
            return
        seen.add(key)
        raw = details[key] or "unknown"
        checks.append((section, label, raw, "Snapshot", meaning, action))
        if STATES.get(raw, ("unknown", ""))[0] in {"critical", "warning"}:
            alerts.append((raw, label, action))

    check(
        "status",
        "API process",
        "Core services",
        "This process answered the request.",
        "Check request errors and dyno logs if individual endpoints fail.",
    )
    check(
        "schema",
        "Database schema",
        "Core services",
        "A fresh database revision read.",
        "If unreachable, check database connectivity first. If behind, compare "
        "revisions and run migrations.",
    )
    check(
        "ai",
        "AI gateway",
        "Service configuration",
        "Configuration check; no provider request sent.",
        "Check gateway configuration and provider responses in application logs.",
    )
    check(
        "media",
        "Media storage",
        "Service configuration",
        "Configuration check; files were not probed.",
        "Check storage credentials, project and bucket policies; inspect a failing asset request.",
    )
    check(
        "email",
        "Email delivery",
        "Service configuration",
        "Configuration check; no email sent.",
        "Check email credentials, sender verification and delivery logs.",
    )
    check(
        "payments",
        "Paystack",
        "Payments",
        "Configuration check; no payment attempted.",
        "Check Paystack configuration and webhook delivery logs.",
    )
    check(
        "paymentsMode",
        "Payment environment",
        "Payments",
        "Live mode accepts real payments; test mode does not.",
        "Verify the intended environment and Paystack key mode before collecting payments.",
    )
    check(
        "bankDetails",
        "Bank transfer details",
        "Payments",
        "Checks whether the receiving account is a placeholder.",
        "Verify the receiving account configuration against the approved bank details.",
    )
    check(
        "deferredMediaWorker",
        "Media worker placement",
        "Workers",
        "Local process placement, not remote worker liveness.",
        "Check worker dyno status and logs, then open Work queue for age and expired leases.",
    )
    for prefix, label in (("lessonImages", "Lesson images"), ("lessonAudio", "Lesson audio")):
        check(
            prefix,
            label,
            "Service configuration",
            "Generator configuration on this process.",
            "Check generator credentials and feature configuration.",
        )

    # Persisted generation outcomes include work performed by a different dyno.
    latest = {r["medium"]: r for r in evidence.get("latest", [])}
    media_rows = []
    media_gaps = 0
    for medium, prefix, label, path in (
        ("image", "lessonImages", "Images", "/images"),
        ("audio", "lessonAudio", "Narration", "/audio"),
    ):
        local_keys = [k for k in details if k.startswith(prefix)]
        seen.update(local_keys)
        observation = latest.get(medium)
        at: str | datetime | None = details.get(prefix + "LastCallAt")
        state = details.get(prefix + "LastCall", "unknown")
        reason = details.get(prefix + "LastFailure", "")
        source = "This process; last provider call"
        if observation:
            at = observation["completed_at"]
            state = "working" if observation["status"] in {"succeeded", "cache_hit"} else "failing"
            reason = observation.get("error_type") or ""
            source = "Shared ledger; last completed generation run"
            if (
                medium == "audio"
                and state == "failing"
                and (observation.get("provider_http_status") == 402 or reason == "_OutOfCredit")
            ):
                state = "expected"
                reason = "Expected free-tier credit exhaustion (402)"
        if at:
            try:
                observed_at = (
                    at
                    if isinstance(at, datetime)
                    else datetime.fromisoformat(at.replace("Z", "+00:00"))
                )
                if (now - observed_at.astimezone(UTC)).total_seconds() > 86400:
                    state = "stale"
            except ValueError:
                state = "unknown"
        else:
            state = "unknown"
        if state in {"unknown", "stale"}:
            media_gaps += 1
        action = (
            "Open Providers for the last 24 hours of provider responses, "
            "then open the media detail page."
        )
        # A generation error alone cannot identify quota exhaustion. Never infer billing from it.
        if state == "failing":
            alerts.append((state, label + " last run failed", action))
        description = escape(source)
        if reason:
            description += '<small class="cell-note">' + escape(reason) + "</small>"
        media_rows.append(
            [
                label,
                badge(state),
                timestamp(at, now),
                description,
                f'<a href="{escape(BASE + path + period.query())}">View {label.lower()}</a>',
            ]
        )

    recent: dict[tuple[str, str, str], dict[str, Any]] = {}
    for row in evidence.get("recent", []):
        step_key = (row["medium"], row["provider"], row["operation"])
        group = recent.setdefault(step_key, {"calls": 0, "failed": 0, "expected": 0, "reasons": {}})
        group["calls"] += row["count"]
        if row["status"] in {"http_error", "transport_error", "cancelled"}:
            expected = row["provider"] == "yarngpt" and row["http_status"] == 402
            group["expected" if expected else "failed"] += row["count"]
            reason = (
                reason_label(f"http_{row['http_status']}")
                if row["http_status"]
                else words(row["status"])
            )
            group["reasons"][reason] = group["reasons"].get(reason, 0) + row["count"]
    recent_rows = []
    for (medium, provider, operation), g in sorted(recent.items()):
        breached = g["calls"] >= 10 and g["failed"] / g["calls"] >= 0.25
        if breached:
            alerts.append(
                (
                    "failing",
                    f"{PROVIDERS.get(provider, provider)} / {OPERATIONS.get(operation, operation)}",
                    f"{g['failed']} unexpected failures in {g['calls']} calls. "
                    "Check the response reasons and provider logs.",
                )
            )
        reasons = ", ".join(f"{reason}: {n:,}" for reason, n in sorted(g["reasons"].items()))
        recent_rows.append(
            [
                escape(f"{PROVIDERS.get(provider, provider)} / {medium}"),
                escape(OPERATIONS.get(operation, operation.replace("_", " "))),
                badge(
                    "failing"
                    if breached
                    else "warning"
                    if g["failed"]
                    else "expected"
                    if g["expected"]
                    else "info"
                ),
                f"{g['calls']:,}",
                f"{g['failed']:,}",
                f"{g['expected']:,}",
                escape(reasons) or NONE,
            ]
        )

    queue_rows = []
    for row in evidence.get("queue", []):
        waiting = row["status"] == "queued" and (now - row["oldest"]).total_seconds() > 900
        expired = row["expired"]
        if waiting or expired:
            alerts.append(
                (
                    "failed",
                    f"{row['kind'].title()} queue needs inspection",
                    "Check worker dyno logs and lease recovery; queued work is older than "
                    "15 minutes "
                    "or processing leases have expired.",
                )
            )
        queue_rows.append(
            [
                escape(row["kind"].title()),
                escape(row["status"].replace("_", " ").capitalize()),
                f"{row['count']:,}",
                timestamp(row["oldest"], now),
                f"{expired:,}",
            ]
        )

    sections = []
    for section in ("Core services", "Payments", "Service configuration", "Workers"):
        rows = [
            [label, badge(state), meaning, action]
            for group, label, state, _, meaning, action in checks
            if group == section
        ]
        if rows:
            sections.append(
                ui.disclosure(
                    section,
                    table(
                        [
                            ("Component", False),
                            ("Status", False),
                            ("What this tells you", False),
                            ("Where to investigate", False),
                        ],
                        rows,
                        "No checks reported.",
                    ),
                )
            )
            flagged = any(
                group == section and STATES.get(state, ("unknown",))[0] == "critical"
                for group, _label, state, _kind, _meaning, _action in checks
            )
            if len(sections) == 1 or flagged:
                sections[-1] = sections[-1].replace(
                    '<details class="detail-card">', '<details class="detail-card" open>'
                )

    identity_labels = {
        "commit": "Build commit",
        "branch": "Build branch",
        "deployedAt": "Process started",
        "processRole": "Process role",
        "schemaExpected": "Expected schema revision",
        "schemaApplied": "Applied schema revision",
        "schemaError": "Schema read error",
        "databaseHost": "Database host",
        "databaseProvider": "Database provider",
        "databaseRegion": "Database region",
        "databasePort": "Database port",
        "databaseIsPinnedProductionProject": "Database matches pinned production destination",
        "databaseProjectRef": "Database project",
        "storageHost": "Storage host",
        "storageProjectRef": "Storage project",
        "storageProject": "Storage project",
        "storageExpected": "Expected storage project",
        "storageConfigured": "Storage destination configured",
        "storageIsExpectedProject": "Storage project matches expected",
        "storageMatchesDatabase": "Storage and database share project",
    }
    identity_rows = []
    for key, raw in details.items():
        if key in seen:
            continue
        label = identity_labels.get(key, words(key))
        value = timestamp(raw, now) if key == "deployedAt" else escape(raw) if raw else NONE
        if raw in {"true", "false"}:
            value = "Yes" if raw == "true" else "No"
        note = ""
        if key == "storageMatchesDatabase":
            note = "Separate database and storage providers can intentionally differ."
        if key == "storageIsExpectedProject" and raw == "false":
            alerts.append(
                (
                    "failed",
                    "Storage project mismatch",
                    "Verify SUPABASE_URL against the expected storage project.",
                )
            )
            note = "Check the expected storage project before changing configuration."
        identity_rows.append([escape(label), value, escape(note)])

    unknown = media_gaps + sum(
        state in {"unknown", "stale", "unavailable"} for _, _, state, _, _, _ in checks
    )
    if evidence.get("state") != "available":
        alerts.append(
            (
                "unknown",
                "Shared worker evidence unavailable",
                "Check database connectivity and migrations. Local provider state "
                "cannot describe the worker.",
            )
        )
        unknown += 1
    critical = sum(STATES.get(state, ("unknown", ""))[0] == "critical" for state, _, _ in alerts)
    headline = "Action required" if critical else "Review needed" if alerts else "No flagged checks"
    alert_body = "".join(
        f"<li>{badge(state)}<div><strong>{escape(label)}</strong><p>{escape(action)}</p></div></li>"
        for state, label, action in sorted(
            alerts, key=lambda a: STATES.get(a[0], ("unknown",))[0] != "critical"
        )
    )
    attention = (
        '<ul class="attention-list">' + alert_body + "</ul>"
        if alerts
        else "<p>No configured checks are flagging a problem. Review unknown and "
        "stale observations before concluding the system is healthy.</p>"
    )
    if evidence.get("error"):
        attention += f'<p class="sub">Shared evidence: {escape(evidence["error"])}</p>'
    ordered = sorted(alerts, key=lambda item: STATES.get(item[0], ("unknown",))[0] != "critical")
    priority_rows = "".join(
        f"<li>{badge(state)}<div><strong>{escape(label)}</strong><p>{escape(action)}</p></div></li>"
        for state, label, action in ordered[:3]
    )
    priority = '<ul class="attention-list">' + priority_rows + "</ul>" if ordered else attention
    if ordered and evidence.get("error"):
        priority += ui.observation_note("Shared evidence: " + str(evidence["error"]))
    if len(ordered) > 3:
        priority += ui.observation_note(f"Showing 3 of {len(ordered)} flagged checks.")
        priority += ui.dialog(f"All {len(ordered)} flagged checks", attention)
    tone = "critical" if critical else "warning" if alerts else "neutral"
    assessment = (
        f'<section class="health-assessment {tone}"><h2>{escape(headline)}</h2>'
        "<p>Based on available observations. Unobserved checks remain unknown.</p></section>"
    )
    summary = ui.metrics(
        [
            ui.metric("Flagged checks", [("Current snapshot", len(alerts))]),
            ui.metric("Critical checks", [("Current snapshot", critical)]),
            ui.metric("Evidence gaps", [("Unknown or unavailable checks", unknown)]),
        ]
    )
    latest_media = ui.disclosure(
        "Lesson media · latest observed outcome",
        ui.observation_note(
            "Shared ledger observations include worker activity. After 24 hours "
            "they become stale. A successful run can be a cache hit; it does not "
            "prove a fresh provider call works."
        )
        + table(
            [
                ("Feature", False),
                ("State", False),
                ("Last observation", False),
                ("Evidence source", False),
                ("Investigate", False),
            ],
            media_rows,
            "No observations.",
        ),
    )
    provider_details = ui.disclosure(
        "Provider failures · last 24 hours",
        ui.observation_note(
            "Alerts start at 10 calls with at least 25% unexpected failures per "
            "step. YarnGPT 402 responses are expected free-tier limits and are "
            "excluded from unexpected failures. Authentication (401) and rejected "
            "requests (422) remain actionable."
        )
        + table(
            [
                ("Provider / media", False),
                ("Step", False),
                ("Assessment", False),
                ("Calls", True),
                ("Failed calls", True),
                ("Expected 402", True),
                ("Response reasons", False),
            ],
            recent_rows,
            "No calls observed in the last 24 hours.",
        ),
    )
    if any(
        group["calls"] >= 10 and group["failed"] / group["calls"] >= 0.25
        for group in recent.values()
    ):
        provider_details = provider_details.replace(
            '<details class="detail-card">', '<details class="detail-card" open>'
        )
    provider_chart = ui.bars(
        "Unexpected provider failures",
        [
            (f"{provider} · {medium} · {operation}", group["failed"])
            for (medium, provider, operation), group in sorted(
                recent.items(), key=lambda item: item[1]["failed"], reverse=True
            )[:8]
        ],
        note="Last 24 hours. Top eight observed steps; expected YarnGPT 402 limits are excluded.",
    )
    queue_content = card(
        "Deferred media queue",
        "Shared database state, not a worker heartbeat. Queued work older than "
        "15 minutes and expired processing leases need inspection. Awaiting "
        "review means a person must approve the output.",
        table(
            [
                ("Media", False),
                ("Stage", False),
                ("Jobs", True),
                ("Oldest job created", False),
                ("Expired leases", True),
            ],
            queue_rows,
            "No queue rows available.",
        ),
    )
    build_summary = (
        '<div class="tiles">'
        + "".join(
            [
                tile(
                    "Build commit", escape(details.get("commit") or "Unknown"), "Responding process"
                ),
                tile(
                    "Applied schema",
                    escape(details.get("schemaApplied") or "Unknown"),
                    "Current database",
                ),
                tile(
                    "Process role",
                    escape(details.get("processRole") or "Unknown"),
                    "Not a heartbeat",
                ),
            ]
        )
        + "</div>"
    )
    build_content = build_summary + ui.disclosure(
        "Build & infrastructure",
        ui.observation_note(
            "Confirm the build and destinations before changing settings. Process "
            "start is not the release deployment time. Identity fields are not "
            "connectivity probes."
        )
        + table(
            [("Property", False), ("Value", False), ("Context", False)],
            identity_rows,
            "No identity reported.",
        ),
    )
    guide_rows = [
        [
            "API errors or writes fail",
            "Read schema state and revision error. Check database host, "
            "connectivity and migrations; correlate endpoint errors with the build "
            "commit.",
            "Retry the affected endpoint and confirm its writes succeed.",
        ],
        [
            "Images or narration missing",
            "Read shared run timestamps, then response reasons. 429: rate limits; "
            "401: credentials; 422: request payload. YarnGPT 402: expected credit "
            "limit. Inspect worker queue age and logs.",
            "Observe a new successful run and open its saved asset.",
        ],
        [
            "Jobs stop progressing",
            "Check worker dyno state and logs, old queued jobs and expired leases. "
            "A separate worker badge does not prove it is running.",
            "Watch queue age decrease and completed media timestamps advance.",
        ],
        [
            "Payments fail",
            "Verify payment mode, bank details and Paystack webhook logs. "
            "Configuration alone cannot confirm payment delivery.",
            "Verify an intended payment and its webhook result.",
        ],
        [
            "Unexpected spend",
            "Compare the previous period, open Lesson costs, export daily totals, "
            "and match invoice currency and dates. Unknown costs and missing "
            "history make estimates incomplete.",
            "Reconcile with provider invoices or consumed credit cycles.",
        ],
    ]
    guide = "".join(
        ui.disclosure(
            title,
            '<dl class="diagnostic-steps"><dt>First checks</dt><dd>'
            + escape(first)
            + "</dd><dt>Confirm recovery</dt><dd>"
            + escape(recovery)
            + "</dd></dl>",
        )
        for title, first, recovery in guide_rows
    )
    guide += (
        f'<a href="{escape(BASE + "/product-operations" + period.query())}">'
        "Open lesson delivery evidence</a>"
    )
    body = (
        '<div class="health-view"><div class="report-filter-bar health-toolbar">'
        f'<span>Snapshot <time title="{now.isoformat()}">'
        f"{now:%d %b %Y, %H:%M UTC}</time></span>"
        '<a class="panel-button" '
        f'href="{escape(BASE + "/health" + period.query())}">Refresh checks</a>'
        "</div>"
        + ui.workspace(
            [
                (
                    "attention",
                    f"Overview ({len(alerts)})",
                    "",
                    assessment
                    + summary
                    + card(
                        "Needs attention",
                        "Prioritise critical checks, then visibility gaps.",
                        priority,
                    ),
                ),
                (
                    "services",
                    "Services",
                    "Configuration is not a successful provider probe.",
                    "".join(sections),
                ),
                (
                    "media",
                    "Providers",
                    "Recorded provider calls and latest media observations.",
                    provider_chart + latest_media + provider_details,
                ),
                (
                    "queue",
                    "Work queue",
                    "Current jobs and lease evidence, separately from worker liveness.",
                    queue_content,
                ),
                (
                    "identity",
                    "Build",
                    "Confirm the responding build and destinations.",
                    build_content,
                ),
                ("guide", "Diagnose", "Choose a symptom, then follow the evidence.", guide),
            ]
        )
        + ui.dialog(
            "About these checks",
            "<p>Configured means credentials or settings are present. It does not "
            "prove a service works. "
            "Unknown and stale evidence need investigation. This page does not run "
            "paid provider probes.</p>"
            "<p>Provider thresholds use a 24-hour observation window. Timestamps are in UTC. "
            "Queued work older than 15 minutes or processing with expired leases needs inspection. "
            "A recorded outcome or configured worker is not a heartbeat or an end-"
            "to-end availability guarantee.</p>",
        )
        + "</div>"
    )
    return page(
        active="System health",
        title="System health",
        lede="Assess the system, find the evidence, and choose the next diagnostic step.",
        show_period=False,
        body=body,
        period=period,
    )
