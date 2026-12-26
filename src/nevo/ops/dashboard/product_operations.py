"""Operational evidence, with current state separate from period observations."""

from html import escape
from typing import Any

from nevo.ops.dashboard import presentation as ui
from nevo.ops.dashboard.outcomes import ROUTE_NAMES, filters, status, value
from nevo.ops.dashboard.pages import card, table
from nevo.ops.dashboard.shell import BASE, Period, page

SOURCES = (
    ("pipelineAccounts", "Preparation and accounts"),
    ("economics", "Costs and providers"),
    ("operationalHealth", "Health and navigation"),
)


def _get(item: dict[str, Any], path: str) -> Any:
    result: Any = item
    for key in path.split("."):
        result = result.get(key) if isinstance(result, dict) else None
    return result


def _routes(data: dict[str, Any], source: str, path: str) -> list[tuple[str, dict[str, Any]]]:
    return [
        (ROUTE_NAMES.get(row.get("route"), "Unattributed"), _get(row, path) or {})
        for row in data.get(source, {}).get("routes", [])
    ]


def _table(headers: list[str], rows: list[list[str]]) -> str:
    return table(
        [(label, index > 1) for index, label in enumerate(headers)], rows, "No reportable evidence."
    )


def _matrix(data: dict[str, Any], source: str, path: str, fields: list[tuple[str, str]]) -> str:
    return _table(
        ["Product", "Coverage", *[label for _, label in fields]],
        [
            [name, status(item), *[value(_get(item, key)) for key, _ in fields]]
            for name, item in _routes(data, source, path)
        ],
    )


def _money(amounts: Any) -> str:
    if not isinstance(amounts, dict) or not amounts:
        return value(None)
    return "; ".join(
        f"{escape(str(currency))} {value(amount)}" for currency, amount in sorted(amounts.items())
    )


def pipeline_sections(data: dict[str, Any]) -> str:
    source = "pipelineAccounts"
    daily, reasons = [], []
    for name, pipeline in _routes(data, source, "pipeline"):
        for row in pipeline.get("period", {}).get("dailyTotals", []):
            daily.append(
                [name, value(row.get("day"))]
                + [
                    value(row.get(key))
                    for key in ("finishedRuns", "readyRuns", "failedRuns", "cancelledRuns")
                ]
            )
        for row in pipeline.get("safety", {}).get("dispositions", []):
            reasons.append([name, value(row.get("disposition")), value(row.get("count"))])
    return (
        card(
            "Preparation: finished runs and readiness",
            "These are recorded preparation runs. Ready means ready to assign under the recorded "
            "pipeline boundary; it does not prove all media and later practice are ready. "
            "Repeat runs remain separate from first preparation.",
            _matrix(
                data,
                source,
                "pipeline.period",
                [
                    ("finishedRuns", "Finished runs"),
                    ("readyRuns", "Ready"),
                    ("failedRuns", "Failed"),
                    ("cancelledRuns", "Cancelled"),
                    ("repeatRuns", "Repeat runs"),
                    ("readySeconds.p50", "Ready p50 seconds"),
                    ("readySeconds.p90", "Ready p90 seconds"),
                    ("readySeconds.p95", "Ready p95 seconds"),
                    ("readyWithin90Seconds", "Ready within 90 seconds"),
                    ("readyAbove90Seconds", "Ready above 90 seconds"),
                ],
            )
            + "<details><summary>Daily finished runs</summary>"
            + _table(["Product", "UTC day", "Finished", "Ready", "Failed", "Cancelled"], daily)
            + "</details>",
        )
        + card(
            "Upload queue now",
            "Current queue state and oldest wait are snapshots, separate "
            "from selected-period run history.",
            _matrix(
                data,
                source,
                "pipeline.queueNow",
                [
                    ("waitingUploads", "Waiting uploads"),
                    ("processingUploads", "Processing uploads"),
                    ("oldestWaitingSeconds", "Oldest wait seconds"),
                ],
            ),
        )
        + card(
            "Safety disposition and paper work",
            "Recorded safety events are distinct from uploads. Typed paper work and photo handling "
            "have different coverage; unavailable photo states are not zero submissions.",
            _matrix(
                data,
                source,
                "pipeline.safety",
                [
                    ("recordedEvents", "Recorded events"),
                    ("heldEvents", "Recorded blocks"),
                    ("reviewedEvents", "Reviewed"),
                    ("pendingReview", "Pending review"),
                ],
            )
            + _table(["Product", "Disposition", "Events"], reasons)
            + _matrix(
                data,
                source,
                "pipeline.paperWork",
                [
                    ("typedSubmissions", "Typed submissions"),
                    ("photoSubmitted", "Photos submitted"),
                    ("photoRead", "Photos read"),
                    ("photoRefused", "Photos refused"),
                    ("photoSkipped", "Photos skipped"),
                ],
            ),
        )
    )


def account_sections(data: dict[str, Any]) -> str:
    source = "pipelineAccounts"
    holds = [
        [name, value(row.get("reason")), value(row.get("count"))]
        for name, current in _routes(data, source, "accounts.current")
        for row in current.get("holdReasons", [])
    ]
    return (
        card(
            "Signup to first retained lesson",
            "The signup cohort is followed to the observed cutoff. A retained qualifying lesson "
            "start is evidence of a first lesson, not a reconstructed "
            "activation or completion event.",
            _matrix(
                data,
                source,
                "accounts.signupFunnel",
                [
                    ("signedUp", "Signed up"),
                    ("firstLessonObserved", "First lesson observed"),
                    ("noFirstLessonObserved", "No first lesson observed"),
                    ("medianSecondsToFirstLesson", "Median signup-to-lesson seconds"),
                ],
            ),
        )
        + card(
            "Account state now",
            "Current account and age-assurance state does not establish earlier hold transitions. "
            "Identifiable follow-up remains in the existing permission-controlled staff tools.",
            _matrix(
                data,
                source,
                "accounts.current",
                [
                    ("learners", "Learners"),
                    ("activeAccounts", "Active"),
                    ("invitedAccounts", "Invited"),
                    ("deactivatedAccounts", "Deactivated"),
                    ("ageMismatchHolds", "Age mismatch holds"),
                ],
            )
            + _table(["Product", "Recorded hold reason", "Learners"], holds),
        )
        + card(
            "Consent and guardian waits now",
            "A sent outbox item proves a recorded send, not inbox delivery or guardian reading. "
            "Outstanding invitation and guardian waits use retained timestamps.",
            _matrix(
                data,
                source,
                "accounts.consentInvitationsNow",
                [
                    ("livePending", "Live pending invitations"),
                    ("oldestPendingSeconds", "Oldest pending seconds"),
                ],
            )
            + _matrix(
                data,
                source,
                "accounts.consentOutboxNow",
                [
                    ("queued", "Queued"),
                    ("processing", "Processing"),
                    ("sent", "Sent"),
                    ("failed", "Failed"),
                    ("oldestWaitingSeconds", "Oldest queued seconds"),
                    ("inboxDelivery", "Inbox delivery"),
                ],
            )
            + _matrix(
                data,
                source,
                "accounts.guardiansNow",
                [
                    ("outstanding", "Outstanding"),
                    ("dormant", "Dormant"),
                    ("notNominated", "Not nominated"),
                    ("unknownAge", "Unknown age"),
                    ("oldestOutstandingSeconds", "Oldest outstanding seconds"),
                ],
            ),
        )
    )


def economics_sections(data: dict[str, Any], part: str = "all") -> str:
    amounts, units, cache, providers, reasons, credits = [], [], [], [], [], []
    for name, costs in _routes(data, "economics", "costs"):
        amounts.append(
            [
                name,
                status(costs),
                _money(costs.get("mediaEstimatedByCurrency")),
                value(costs.get("gatewayEstimatedUsd")),
                value(costs.get("unknownMediaCostCalls")),
                value(costs.get("duplicateChargesExcluded")),
                value(costs.get("combinedEstimatedCost")),
            ]
        )
        denominators, unit = costs.get("denominators") or {}, costs.get("unitCosts") or {}
        for key, label, media_key, gateway_key in (
            (
                "preparedLessons",
                "Text-parse-completed lessons",
                "mediaPerPreparedLesson",
                "gatewayUsdPerPreparedLesson",
            ),
            (
                "activeLearners",
                "Active learners",
                "mediaPerActiveLearner",
                "gatewayUsdPerActiveLearner",
            ),
            (
                "activeSchools",
                "Active schools",
                "mediaPerActiveSchool",
                "gatewayUsdPerActiveSchool",
            ),
        ):
            units.append(
                [
                    name,
                    label,
                    value(denominators.get(key)),
                    _money(unit.get(media_key)),
                    value(unit.get(gateway_key)),
                ]
            )
        for row in costs.get("cacheReuse", []):
            cache.append(
                [name]
                + [
                    value(row.get(key))
                    for key in ("assetType", "runs", "cacheHits", "hitRate", "eligibleMisses")
                ]
            )
    for name, provider in _routes(data, "economics", "providers"):
        for kind in ("media", "gateway"):
            for row in provider.get(kind, []):
                providers.append(
                    [
                        name,
                        kind,
                        value(row.get("provider")),
                        value(row.get("operation")),
                        value(row.get("calls" if kind == "media" else "logicalRequests")),
                        *[
                            value(row.get(key))
                            for key in (
                                "accepted",
                                "failed",
                                "unfinished",
                                "retryAttempts",
                                "polls",
                                "fallbacks",
                                "complianceRetries",
                                "medianLatencyMs",
                            )
                        ],
                    ]
                )
                for reason, count in (row.get("failureReasons") or {}).items():
                    reasons.append(
                        [name, kind, value(row.get("provider")), value(reason), value(count)]
                    )
    for name, credit in _routes(data, "economics", "credits"):
        credits.append(
            [name, status(credit)]
            + [
                value(credit.get(key))
                for key in (
                    "observedChargedCredits",
                    "terminalObservations",
                    "observedCreditsPerDay",
                    "openingBalance",
                    "topUps",
                    "currentBalance",
                    "projectedExhaustion",
                    "forecastConfidence",
                )
            ]
        )
    parts = [
        (
            "costs",
            card(
                "Recorded cost estimates",
                "Media and gateway accounting are shown separately. Their "
                "overlap is unresolved, so "
                "there is no combined total. Currencies remain separate. "
                "Surviving joins provide current "
                "route attribution, not an event-time school allocation.",
                _table(
                    [
                        "Product",
                        "Coverage",
                        "Media estimate by currency",
                        "Gateway estimate USD",
                        "Media cost unknown",
                        "Duplicate charges excluded",
                        "Combined total",
                    ],
                    amounts,
                ),
            ),
        ),
        (
            "costs",
            card(
                "Unit costs and asset reuse",
                "Prepared lessons counts distinct retained text-parse completions. "
                "It does not establish all-media readiness. "
                "The denominator is explicit. Shared school preparation is not "
                "charged once per learner. "
                "Asset reuse differs from prompt-cache tokens; missing eligible "
                "misses stay unavailable.",
                _table(
                    [
                        "Product",
                        "Denominator",
                        "Count",
                        "Media estimate per unit",
                        "Gateway USD per unit",
                    ],
                    units,
                )
                + _table(
                    ["Product", "Asset type", "Runs", "Cache hits", "Hit rate", "Eligible misses"],
                    cache,
                ),
            ),
        ),
        (
            "providers",
            card(
                "Provider requests and failure categories",
                "Media HTTP observations include polls; gateway rows represent logical requests. "
                "Retry counts do not establish additional bills. Their latency boundaries differ.",
                _table(
                    [
                        "Product",
                        "Source",
                        "Provider",
                        "Operation",
                        "Requests",
                        "Accepted",
                        "Failed",
                        "Unfinished",
                        "Retry attempts",
                        "Polls",
                        "Fallbacks",
                        "Compliance retries",
                        "Median latency ms",
                    ],
                    providers,
                )
                + "<details><summary>Recorded failure categories</summary>"
                + _table(["Product", "Source", "Provider", "Category", "Count"], reasons)
                + "</details>",
            ),
        ),
        (
            "credits",
            card(
                "Credits: observations and balance evidence",
                "An exact balance and exhaustion forecast require a verified opening balance and "
                "top-ups. Recorded terminal credits alone cannot establish available credit.",
                _table(
                    [
                        "Product",
                        "Coverage",
                        "Observed charged credits",
                        "Terminal observations",
                        "Observed credits/day",
                        "Opening balance",
                        "Top-ups",
                        "Current balance",
                        "Projected exhaustion",
                        "Forecast confidence",
                    ],
                    credits,
                ),
            ),
        ),
    ]
    return "".join(html for key, html in parts if part == "all" or key == part)


def health_sections(data: dict[str, Any]) -> str:
    source = data.get("operationalHealth") or {}
    health, navigation = source.get("health") or {}, source.get("navigation") or {}
    keepalive = health.get("databaseKeepalive") or {}
    current = keepalive.get("current") or {}
    jobs = health.get("scheduledJobs") or {}
    queue = health.get("deferredMedia") or {}
    rows = []
    for key, label in (
        ("endpointServiceLevels", "Endpoint error and latency history"),
        ("workerHeartbeats", "Per-worker liveness"),
        ("deploymentCorrelation", "Deployment and log correlations"),
    ):
        item = health.get(key) or {}
        rows.append([label, status(item)])
    rows.append(["Queue history", value(queue.get("historicalDepth"))])
    nav = [
        [label, status(navigation.get(key) or {"status": navigation.get("status", "unavailable")})]
        for key, label in (
            ("screenViews", "Screen views"),
            ("screenSequences", "Screen sequences"),
            ("repeatScreenUse", "Repeat screen use"),
            ("exits", "Screen exits"),
            ("lessonEntryPoints", "Lesson entry points"),
            ("unreachableScreens", "Unreachable screens"),
            ("unusedScreens", "Unused screens"),
            ("clientErrors", "Queryable client error history"),
        )
    ]
    job_rows = [
        [
            value(row.get(key))
            for key in ("job", "state", "lastStartedAt", "lastFinishedAt", "secondsSinceLastFinish")
        ]
        for row in jobs.get("jobs", [])
    ]
    queue_rows = [
        [ROUTE_NAMES.get(route.get("route"), "Unattributed")]
        + [
            value(row.get(key))
            for key in (
                "kind",
                "state",
                "jobs",
                "oldestCreatedAt",
                "oldestAgeSeconds",
                "expiredProcessingLeases",
                "processingWithoutLease",
            )
        ]
        for route in queue.get("routes", [])
        for row in route.get("groups", [])
    ]
    return (
        card(
            "Platform database keepalive and scheduled jobs",
            "These are platform-wide observations regardless of cohort filters. A database write "
            "does not establish every worker's liveness. A latest mutable "
            "job row is not run history.",
            _table(
                ["Evidence", "Coverage", "Value"],
                [
                    [
                        "Days with a recorded write",
                        status(keepalive),
                        value(keepalive.get("daysWithRecordedWrite")),
                    ],
                    [
                        "Days without a recorded write",
                        status(keepalive),
                        value(keepalive.get("daysWithoutRecordedWrite")),
                    ],
                    [
                        "Latest recorded database write",
                        status(current),
                        value(current.get("lastRecordedAt")),
                    ],
                    [
                        "Latest write age, seconds",
                        status(current),
                        value(current.get("ageSeconds")),
                    ],
                ],
            )
            + _table(
                [
                    "Job",
                    "Current state",
                    "Last started UTC",
                    "Last finished UTC",
                    "Seconds since last finish",
                ],
                job_rows,
            ),
        )
        + card(
            "Deferred media queue now",
            "Current retained work is grouped by media and state. Expired leases point to work "
            "that needs investigation. Queue history and class-level attribution are unavailable.",
            "<p>Coverage: "
            + status(queue)
            + "</p>"
            + _table(
                [
                    "Product",
                    "Media",
                    "State",
                    "Jobs",
                    "Oldest created UTC",
                    "Oldest age seconds",
                    "Expired processing leases",
                    "Processing without lease",
                ],
                queue_rows,
            ),
        )
        + card(
            "System evidence and diagnostic entry points",
            "Current configuration and existing diagnostics remain on System health. "
            "Missing history is distinct from healthy service.",
            f'<p><a href="{BASE}/health">Open System health and current diagnostics</a></p>'
            + _table(["Evidence", "Coverage"], rows),
        )
        + card(
            "Navigation coverage",
            "API requests and client errors do not establish actual screen "
            "use. A missing screen-event "
            "stream cannot distinguish unreachable screens from screens nobody chose to open.",
            _table(["Evidence", "Coverage"], nav),
        )
    )


def _notes(data: dict[str, Any]) -> list[str]:
    notes = list(data.get("interpretation", []))
    for key, _ in SOURCES:
        notes.extend(data.get(key, {}).get("limitations", []))
    return list(dict.fromkeys(str(note) for note in notes))


def render(data: dict[str, Any], period: Period) -> str:
    body = filters(data, period, report_path="/api/ops/product-operations")
    pipeline = data.get("pipelineAccounts") or {}
    economics = data.get("economics") or {}
    preparation = ui.metrics(
        [
            ui.metric(
                "Finished preparation runs",
                ui.route_values(pipeline, "pipeline.period.finishedRuns"),
            ),
            ui.metric("Ready runs", ui.route_values(pipeline, "pipeline.period.readyRuns")),
            ui.metric("Failed runs", ui.route_values(pipeline, "pipeline.period.failedRuns")),
            ui.metric(
                "Ready time · p90",
                ui.route_values(pipeline, "pipeline.period.readySeconds.p90"),
                "Recorded run start to ready",
                seconds=True,
            ),
        ]
    )
    routes = pipeline.get("routes") or []
    days = sorted(
        {
            row["day"]
            for route in routes
            for row in (ui.get(route, "pipeline.period.dailyTotals") or [])
        }
    )
    series = []
    for route in routes:
        points = {
            row["day"]: row.get("readyRuns")
            for row in (ui.get(route, "pipeline.period.dailyTotals") or [])
        }
        series.append(
            (ROUTE_NAMES.get(route.get("route"), "Unattributed"), [points.get(day) for day in days])
        )
    prep_chart = ui.trend(
        "Ready preparation runs",
        days,
        series,
        "Recorded dates only. Run readiness is separate from all-media readiness.",
    )
    queue = ui.metrics(
        [
            ui.metric(
                "Waiting uploads now", ui.route_values(pipeline, "pipeline.queueNow.waitingUploads")
            ),
            ui.metric(
                "Processing now", ui.route_values(pipeline, "pipeline.queueNow.processingUploads")
            ),
            ui.metric(
                "Oldest upload wait",
                ui.route_values(pipeline, "pipeline.queueNow.oldestWaitingSeconds"),
                seconds=True,
            ),
            ui.metric(
                "Pending safety review", ui.route_values(pipeline, "pipeline.safety.pendingReview")
            ),
        ]
    )
    accounts = ui.metrics(
        [
            ui.metric("Learners now", ui.route_values(pipeline, "accounts.current.learners")),
            ui.metric(
                "First lesson observed",
                ui.route_values(pipeline, "accounts.signupFunnel.firstLessonObserved"),
                "Selected signup cohort",
            ),
            ui.metric(
                "Consent invitations waiting",
                ui.route_values(pipeline, "accounts.consentInvitationsNow.livePending"),
            ),
            ui.metric(
                "Age mismatch holds", ui.route_values(pipeline, "accounts.current.ageMismatchHolds")
            ),
        ]
    )
    costs = ui.metrics(
        [
            ui.amounts(
                "Recorded media estimate",
                ui.route_values(economics, "costs.mediaEstimatedByCurrency"),
            ),
            ui.amounts(
                "Gateway estimate · USD",
                ui.route_values(economics, "costs.gatewayEstimatedUsd"),
                currency="USD",
            ),
            ui.metric(
                "Observed charged credits",
                ui.route_values(economics, "credits.observedChargedCredits"),
                "Retained terminal observations only",
            ),
            ui.metric(
                "Unknown-price media calls",
                ui.route_values(economics, "costs.unknownMediaCostCalls"),
            ),
        ]
    )
    failures = [
        (
            f"{ROUTE_NAMES.get(route.get('route'), 'Unattributed')} · "
            f"{row.get('provider', 'Provider')} · {row.get('operation', 'logical request')}",
            row.get("failed"),
        )
        for route in (economics.get("routes") or [])
        for kind in ("media", "gateway")
        for row in ((route.get("providers") or {}).get(kind) or [])
    ]
    failures = sorted(failures, key=lambda pair: ui.number(pair[1]) or 0, reverse=True)[:8]
    prep_views, account_views, cost_views, queue_views, provider_views = [], [], [], [], []
    for route in ui.product_routes(data):
        scope = ui.ROUTES.get(route, route)
        prep_views.append(
            (
                route,
                ui.metrics(
                    [
                        ui.product_metric(
                            pipeline,
                            route,
                            "pipeline.period.readyRuns",
                            "Ready runs",
                            "Selected period",
                        ),
                        ui.product_metric(
                            pipeline,
                            route,
                            "pipeline.period.failedRuns",
                            "Failed runs",
                            "Selected period",
                        ),
                        ui.product_metric(
                            pipeline,
                            route,
                            "pipeline.period.readySeconds.p90",
                            "Ready time · p90",
                            "Run start to ready",
                            seconds=True,
                        ),
                    ]
                )
                + ui.trend(
                    "Ready preparation runs",
                    days,
                    [(name, values) for name, values in series if name == scope],
                    "Recorded finish dates. Preparation readiness is not all-media readiness.",
                ),
            )
        )
        account_views.append(
            (
                route,
                ui.metrics(
                    [
                        ui.product_metric(
                            pipeline,
                            route,
                            "accounts.current.learners",
                            "Learners",
                            "Current snapshot",
                        ),
                        ui.product_metric(
                            pipeline,
                            route,
                            "accounts.consentInvitationsNow.livePending",
                            "Consent invitations waiting",
                            "Current snapshot",
                        ),
                        ui.product_metric(
                            pipeline,
                            route,
                            "accounts.current.ageMismatchHolds",
                            "Age checks on hold",
                            "Current snapshot",
                        ),
                    ]
                ),
            )
        )
        queue_views.append(
            (
                route,
                ui.metrics(
                    [
                        ui.product_metric(
                            pipeline,
                            route,
                            "pipeline.queueNow.waitingUploads",
                            "Uploads waiting",
                            "Current snapshot",
                        ),
                        ui.product_metric(
                            pipeline,
                            route,
                            "pipeline.queueNow.processingUploads",
                            "Uploads processing",
                            "Current snapshot",
                        ),
                        ui.product_metric(
                            pipeline,
                            route,
                            "pipeline.queueNow.oldestWaitingSeconds",
                            "Oldest upload wait",
                            "Current snapshot",
                            seconds=True,
                        ),
                    ]
                ),
            )
        )
        cost_views.append(
            (
                route,
                ui.metrics(
                    [
                        ui.amounts(
                            "Recorded media estimate",
                            [
                                (
                                    scope,
                                    ui.product_value(
                                        economics, "costs.mediaEstimatedByCurrency", route
                                    ),
                                )
                            ],
                        ),
                        ui.amounts(
                            "Gateway estimate · USD",
                            [
                                (
                                    scope,
                                    ui.product_value(economics, "costs.gatewayEstimatedUsd", route),
                                )
                            ],
                            currency="USD",
                        ),
                        ui.product_metric(
                            economics,
                            route,
                            "costs.unknownMediaCostCalls",
                            "Unknown-price media calls",
                            "Selected period",
                        ),
                    ]
                ),
            )
        )
        providers = ui.product_value(economics, "providers", route) or {}
        provider_failures = [
            (
                f"{kind.title()}: {row.get('provider', 'Unknown')} / "
                f"{str(row.get('operation', 'request')).replace('_', ' ')}",
                row.get("failed"),
            )
            for kind in ("media", "gateway")
            for row in providers.get(kind, [])
        ]
        provider_failures.sort(key=lambda pair: ui.number(pair[1]) or 0, reverse=True)
        provider_views.append(
            (
                route,
                ui.bars(
                    "Recorded provider failures",
                    provider_failures[:8],
                    note=(
                        "Largest observed groups. Media HTTP calls and gateway logical calls "
                        "have different boundaries."
                    ),
                ),
            )
        )
    focused_preparation = ui.product_focus(prep_views, key="preparation-summary")
    focused_accounts = ui.product_focus(account_views, key="account-summary")
    focused_costs = ui.product_focus(cost_views, key="cost-summary")
    focused_queues = ui.product_focus(queue_views, key="queue-summary")
    focused_providers = ui.product_focus(provider_views, key="provider-summary")
    body += ui.workspace(
        [
            (
                "preparation",
                "Preparation",
                "Follow preparation throughput, readiness and failures.",
                focused_preparation
                + ui.dialog("Compare products", preparation + prep_chart)
                + ui.disclosure(
                    "Preparation, safety and paper-work tables", pipeline_sections(data)
                ),
            ),
            (
                "accounts",
                "Accounts & consent",
                "Find registration, access and consent waits.",
                focused_accounts
                + ui.dialog("Compare products", accounts)
                + ui.disclosure(
                    "Account funnel, holds and guardian details", account_sections(data)
                ),
            ),
            (
                "costs",
                "Costs & credits",
                "Source-separated estimates; currencies and unverified balances stay separate.",
                focused_costs
                + ui.dialog("Compare products", costs)
                + ui.disclosure(
                    "Cost, unit-cost and cache tables", economics_sections(data, "costs")
                )
                + ui.disclosure(
                    "Credit evidence and balance gaps", economics_sections(data, "credits")
                ),
            ),
            (
                "providers",
                "Providers",
                "Inspect recorded provider failures and request boundaries.",
                focused_providers
                + ui.dialog("Compare products", ui.bars("Recorded provider failures", failures))
                + economics_sections(data, "providers"),
            ),
            (
                "queues",
                "Queues & system",
                "Current work and operational evidence, separately from period trends.",
                focused_queues
                + ui.dialog("Compare products", queue)
                + ui.disclosure("Queue, job and system evidence", health_sections(data)),
            ),
        ]
    )
    cutoffs = [
        [label, value(data.get(key, {}).get("observedUntil")), value(data.get(key, {}).get("asOf"))]
        for key, label in SOURCES
    ]
    body += ui.disclosure(
        "Observation windows & evidence limits",
        _table(["Evidence", "Observed through", "Snapshot as of"], cutoffs)
        + "<ul>"
        + "".join(f"<li>{escape(note)}</li>" for note in _notes(data))
        + "</ul>",
    )
    return page(
        navigation_scope=data.get("filters"),
        active="Product operations",
        title="Lesson delivery",
        lede="Trace preparation, account blockage, consumption and missing operational evidence.",
        body=body,
        period=period,
        show_period=False,
    )


def term_report(data: dict[str, Any]) -> str:
    lines = [
        "# Nevo product operations evidence",
        "",
        f"Period: {data['period']['from']} to {data['period']['untilExclusive']} (exclusive), UTC.",
        "",
    ]
    for key, label in SOURCES:
        source = data.get(key) or {}
        lines.extend(
            [
                f"{label} observed through: {source.get('observedUntil') or 'unavailable'}.",
                f"{label} current snapshot as of: {source.get('asOf') or 'unavailable'}.",
            ]
        )
    for source, path, title, fields in (
        (
            "pipelineAccounts",
            "pipeline.period",
            "Preparation",
            [
                ("finishedRuns", "Finished runs"),
                ("readyRuns", "Ready"),
                ("failedRuns", "Failed"),
                ("readySeconds.p90", "Ready p90 seconds"),
            ],
        ),
        (
            "pipelineAccounts",
            "accounts.signupFunnel",
            "Signup cohort",
            [("signedUp", "Signed up"), ("firstLessonObserved", "First lesson observed")],
        ),
        (
            "economics",
            "costs",
            "Separate cost estimates",
            [
                ("mediaEstimatedByCurrency", "Media by currency"),
                ("gatewayEstimatedUsd", "Gateway USD"),
                ("combinedEstimatedCost", "Combined total"),
            ],
        ),
        (
            "economics",
            "credits",
            "Credit evidence",
            [
                ("observedChargedCredits", "Observed charged credits"),
                ("openingBalance", "Opening balance"),
                ("currentBalance", "Current balance"),
                ("projectedExhaustion", "Projected exhaustion"),
            ],
        ),
    ):
        lines.extend(["", f"## {title}", ""])
        for name, item in _routes(data, source, path):
            lines.append(f"### {name}")
            if item.get("suppressed") or item.get("status") == "suppressed":
                lines.append("Too few to report; values withheld.")
                continue
            for field, label in fields:
                raw = _get(item, field)
                text = "unavailable or withheld" if raw is None else str(raw)
                lines.append(f"- {label}: {text.replace(chr(10), ' ').replace(chr(13), ' ')}")
    lines.extend(["", "## Coverage and interpretation", ""])
    lines.extend(f"- {note}" for note in _notes(data))
    return "\n".join(lines) + "\n"
