"""Product money and obligations, without inferred settlement or policy deadlines."""

from html import escape
from typing import Any

from nevo.ops.dashboard import presentation as ui
from nevo.ops.dashboard.outcomes import ROUTE_NAMES, filters, status, value
from nevo.ops.dashboard.pages import card, table
from nevo.ops.dashboard.shell import Period, page

SOURCES = (
    ("schoolFinance", "School finance"),
    ("individualFinance", "Individual purchases"),
    ("obligations", "Retention and rights"),
)


def _get(item: dict[str, Any], path: str) -> Any:
    selected: Any = item
    for key in path.split("."):
        selected = selected.get(key) if isinstance(selected, dict) else None
    return selected


def _table(headers: list[str], rows: list[list[str]]) -> str:
    return table(
        [(label, index > 1) for index, label in enumerate(headers)], rows, "No reportable evidence."
    )


def _money(amounts: Any) -> str:
    if not isinstance(amounts, dict) or not amounts:
        return value(None)
    return "; ".join(
        f"{escape(str(currency))} {value(amount)}" for currency, amount in sorted(amounts.items())
    )


def _display(item: Any) -> str:
    return ("Yes" if item else "No") if isinstance(item, bool) else value(item)


def _metrics(item: dict[str, Any], fields: list[tuple[str, str]]) -> str:
    return _table(
        ["Measure", "Coverage", "Value"],
        [
            [
                label,
                status(item),
                _money(_get(item, key))
                if key.endswith("ByCurrency")
                else _display(_get(item, key)),
            ]
            for key, label in fields
        ],
    )


def school_sections(data: dict[str, Any]) -> str:
    source = data.get("schoolFinance") or {}
    issued, current = _get(source, "invoices.period") or {}, _get(source, "invoices.current") or {}
    payments, transactions = (
        _get(source, "payments.period") or {},
        _get(source, "payments.current") or {},
    )
    recon = _get(source, "reconciliation.current") or {}
    historical = _get(source, "payments.historicalMode") or {}
    ledger = _get(source, "reconciliation.billingLedger") or {}
    coverage = {"status": source.get("status", "unavailable"), **(source.get("coverage") or {})}
    return (
        card(
            "School invoices: issue activity",
            "Invoice amounts use major currency units. Current invoice state is separate "
            "from issue activity; the source does not retain historical test/live mode.",
            _metrics(
                issued,
                [
                    ("raisedInvoices", "Invoices issued in period"),
                    ("raisedByCurrency", "Issued amount by currency"),
                ],
            ),
        )
        + card(
            "School invoices now",
            "Outstanding and paid amounts describe retained current invoice/payment "
            "state. Date-overdue and reversal grace follow existing business rules, not a "
            "new collections policy.",
            _metrics(
                current,
                [
                    ("invoices", "Retained invoices"),
                    ("paidInvoices", "Paid invoices"),
                    ("outstandingInvoices", "Outstanding invoices"),
                    ("overdueByDateInvoices", "Overdue by date"),
                    ("inReversalGraceInvoices", "In reversal grace"),
                    ("paidByCurrency", "Face value of paid invoices by currency"),
                    ("outstandingByCurrency", "Face value of outstanding invoices by currency"),
                ],
            ),
        )
        + card(
            "School payment and reversal activity",
            "Attempts use creation dates, received payments use paid timestamps, and "
            "reversals use reversal timestamps. A reversal of an earlier payment can make "
            "the period net flow negative. Amounts are major currency units; records are "
            "not proof of provider settlement.",
            _metrics(
                payments,
                [
                    ("createdAttempts", "Attempts created"),
                    ("successfulPayments", "Recorded successful payments"),
                    ("grossReceivedByCurrency", "Received by currency"),
                    ("reversedPayments", "Reversed payments"),
                    ("reversedByCurrency", "Reversed by currency"),
                    ("netFlowByCurrency", "Net recorded flow by currency"),
                ],
            )
            + _metrics(
                transactions,
                [
                    ("pending", "Pending now"),
                    ("failed", "Failed now"),
                    ("abandoned", "Abandoned now"),
                    ("successUnreversed", "Success, unreversed now"),
                    ("successReversed", "Success, reversed now"),
                ],
            )
            + _metrics(
                historical,
                [
                    ("unknown", "Historical mode unknown"),
                    ("test", "Historically identified test"),
                    ("live", "Historically identified live"),
                ],
            ),
        )
        + card(
            "School reconciliation exceptions",
            "These flags compare retained invoices and payment transactions. They require "
            "investigation; they do not automatically change invoices, settle payments or "
            "issue refunds. The separate BillingLedger is not added to product invoices.",
            _metrics(
                recon,
                [
                    ("paidWithoutMatchingPayment", "Paid without matching payment"),
                    ("unpaidWithUnreversedPayment", "Unpaid with unreversed payment"),
                    ("partialPaymentInvoices", "Partially paid invoices"),
                    ("overpaidInvoices", "Overpaid invoices"),
                    ("unallocatedSuccessfulPayments", "Unallocated successful payments"),
                    ("currencyMismatchInvoices", "Currency mismatch invoices"),
                    ("amountMinorMismatchTransactions", "Major/minor amount mismatch"),
                    ("duplicateProviderReferenceGroups", "Duplicate provider-reference groups"),
                    ("crossSchoolInvoiceLinks", "Cross-school invoice links"),
                    ("unverifiableInvoiceAmounts", "Unverifiable invoice amounts"),
                ],
            )
            + _metrics(
                ledger,
                [
                    ("rows", "Separate ledger rows"),
                    ("combinedTotal", "Combined invoice/ledger total"),
                ],
            )
            + _metrics(
                coverage,
                [
                    ("invalidMoneyRows", "Rows with invalid or unknown money evidence"),
                    ("invalidSuccessTiming", "Invalid success timing"),
                    ("invalidReversalTiming", "Invalid reversal timing"),
                ],
            ),
        )
    )


def individual_sections(data: dict[str, Any]) -> str:
    source = data.get("individualFinance") or {}
    purchases = source.get("purchases") or {}
    created = purchases.get("checkoutsCreatedInPeriod") or {}
    payments = purchases.get("paymentsInPeriod") or {}
    entitlements = source.get("entitlements") or {}
    recon = source.get("reconciliation") or {}
    mode_rows = [
        [
            value(row.get("mode")),
            value(row.get("paidMonths")),
            _money(row.get("amountMinorByCurrency")),
        ]
        for row in payments.get("byMode", [])
    ]
    tier_rows = [
        [value(row.get("tier")), value(row.get("learners"))]
        for row in entitlements.get("effectiveTiers", [])
    ]
    periods = [
        [value(row.get(key)) for key in ("mode", "activePeriods", "queuedPeriods", "endedPeriods")]
        for row in entitlements.get("periodsByMode", [])
    ]
    return (
        card(
            "Individual checkouts and recorded purchases",
            "Checkout-cohort statuses are current. Paid purchase records use paid "
            "timestamps and stored test/live mode. Amounts below are minor units by "
            "currency. Test purchases never count as revenue, and these records do not "
            "prove provider settlement.",
            _metrics(
                {
                    "status": purchases.get("status"),
                    "suppressed": purchases.get("suppressed"),
                    **created,
                },
                [
                    ("started", "Checkouts created"),
                    ("pendingNow", "Pending now"),
                    ("successNow", "Successful now"),
                    ("failedNow", "Failed now"),
                    ("abandonedNow", "Abandoned now"),
                ],
            )
            + _table(
                ["Stored payment mode", "Paid month records", "Amount by currency, minor units"],
                mode_rows,
            )
            + _metrics(
                {
                    "status": purchases.get("status"),
                    "suppressed": purchases.get("suppressed"),
                    **payments,
                },
                [
                    ("invalidAmountRows", "Invalid amount observations"),
                ],
            ),
        )
        + card(
            "Individual entitlement now",
            "Current entitlement follows the existing runtime tier and stored period "
            "boundaries, including its handling of test purchases. It is separate from "
            "cash received. Calendar-month periods are not replaced with a fixed 30-day "
            "assumption; period groups are not additive learner totals.",
            _metrics(
                entitlements,
                [
                    ("currentAsOf", "Current snapshot UTC"),
                    ("learnersWithSuccessfulPeriods", "Learners with successful periods"),
                    ("activePaidLearners", "Active paid-period learners"),
                    ("lapsedPaidLearners", "Lapsed paid-period learners"),
                    ("queuedOnlyLearners", "Queued-only learners"),
                    ("invalidPeriodLearners", "Invalid period evidence"),
                ],
            )
            + _table(["Effective tier now", "Learners"], tier_rows)
            + _table(["Stored mode", "Active periods", "Queued periods", "Ended periods"], periods),
        )
        + card(
            "Individual reconciliation coverage",
            "Purchase identity and recorded double-payment flags remain distinct from "
            "refunds. The school reversal lifecycle does not establish an individual "
            "refund workflow.",
            _metrics(
                recon,
                [
                    ("successfulPurchases", "Successful purchases"),
                    ("distinctPaymentRecords", "Distinct payment records"),
                    ("doublePaidFlags", "Recorded double-payment flags"),
                    ("successfulWithoutPaidAt", "Success without a paid timestamp"),
                    ("duplicateRowsExcluded", "Duplicate rows excluded"),
                    ("providerSettlement", "Provider settlement verification"),
                ],
            )
            + _metrics(
                purchases,
                [("refunds", "Individual refunds"), ("reversals", "Individual reversals")],
            ),
        )
    )


def obligation_sections(data: dict[str, Any]) -> str:
    source = data.get("obligations") or {}
    retention, rights, consent = (
        source.get("retention") or {},
        source.get("rights") or {},
        source.get("consent") or {},
    )
    latest = retention.get("latestJob") or {}
    due, receipts, requests, waits, states, withdrawals = [], [], [], [], [], []
    gaps = []
    for row in retention.get("routes", []):
        name = ROUTE_NAMES.get(row.get("route"), "Unattributed")
        current, recorded = row.get("current") or {}, row.get("receipts") or {}
        due.append(
            [name, status(current)]
            + [
                value(current.get(key))
                for key in ("scheduled", "overdueNotPurged", "oldestOverdueSeconds")
            ]
        )
        receipts.append(
            [name, status(recorded)]
            + [
                value(recorded.get(key))
                for key in ("created", "completed", "retrying", "pending", "removedRecords")
            ]
        )
    for row in rights.get("routes", []):
        name = ROUTE_NAMES.get(row.get("route"), "Unattributed")
        gaps.append(
            [name]
            + [
                _display(row.get(key))
                for key in (
                    "deletionRequests",
                    "deadlineAt",
                    "acknowledgementRecorded",
                    "verifiedFulfilment",
                )
            ]
        )
        period, current = row.get("period") or {}, row.get("current") or {}
        requests.append(
            [name, status(period)]
            + [
                value(period.get(key))
                for key in (
                    "requests",
                    "withdrawals",
                    "dataRequests",
                    "objections",
                    "restorations",
                    "recordedResolvedByCutoff",
                    "withoutRecordedResolutionByCutoff",
                )
            ]
        )
        waits.append(
            [name, status(current)]
            + [
                value(current.get(key))
                for key in ("openRequests", "recordedResolved", "oldestOpenSeconds")
            ]
        )
    for row in consent.get("routes", []):
        name = ROUTE_NAMES.get(row.get("route"), "Unattributed")
        current, period = row.get("current") or {}, row.get("period") or {}
        for state in current.get("states", []):
            states.append(
                [name, status(current)]
                + [value(state.get(key)) for key in ("consentType", "consentStatus", "records")]
            )
        withdrawals.append(
            [
                name,
                status(period),
                value(period.get("latestWithdrawalsRecorded")),
                value(period.get("withoutRecordedChangeTime")),
            ]
        )
    return (
        card(
            "Retention runner and scheduled erasure",
            "The latest retention job is platform-wide regardless of cohort filters. Due "
            "dates use retained policy scheduling. A completed job does not establish "
            "that every due record was erased.",
            _metrics(
                latest,
                [
                    ("lastStartedAt", "Last started UTC"),
                    ("lastFinishedAt", "Last finished UTC"),
                    ("hoursSinceLastFinish", "Hours since last finish"),
                    ("staleAfterHours", "Existing stale-evidence threshold, hours"),
                    ("runCount", "Recorded run count"),
                    ("executionHistory", "Execution history"),
                ],
            )
            + _table(
                [
                    "Product",
                    "Coverage",
                    "Scheduled learners",
                    "Overdue, not purged",
                    "Oldest overdue seconds",
                ],
                due,
            ),
        )
        + card(
            "Purge receipts and removals",
            "Receipt creation and completion have their own timestamps. Completed "
            "receipts deliberately lose learner identity, so attribution can become "
            "unknown. Receipt counts are operational evidence, not a reconstructed "
            "learner history.",
            _table(
                [
                    "Product",
                    "Coverage",
                    "Created",
                    "Completed",
                    "Retrying",
                    "Pending",
                    "Removed records",
                ],
                receipts,
            ),
        )
        + card(
            "Rights requests and elapsed waits",
            "A retained resolution timestamp is not verified fulfilment or delivery. "
            "Elapsed age is not a legal deadline. The source lacks acknowledgement and "
            "deadline evidence; no deletion-request workflow is inferred from withdrawal.",
            _table(
                [
                    "Product",
                    "Coverage",
                    "Requests",
                    "Withdrawals",
                    "Data requests",
                    "Objections",
                    "Restorations",
                    "Recorded resolved",
                    "No recorded resolution by cutoff",
                ],
                requests,
            )
            + _table(
                [
                    "Product",
                    "Current coverage",
                    "Open now",
                    "Recorded resolved now",
                    "Oldest open seconds",
                ],
                waits,
            )
            + _table(
                [
                    "Product",
                    "Explicit deletion workflow",
                    "Deadline evidence",
                    "Acknowledgement evidence",
                    "Verified fulfilment",
                ],
                gaps,
            ),
        )
        + card(
            "Consent state and transfer evidence",
            "Current consent records and their latest recorded withdrawal changes are "
            "separate from transfer events. Consent does not prove an actual transfer "
            "occurred. Automatic cross-border request state follows the existing product "
            "setting.",
            _table(["Product", "Coverage", "Consent type", "Current state", "Records"], states)
            + _table(
                [
                    "Product",
                    "Period coverage",
                    "Latest withdrawal changes",
                    "Without recorded change time",
                ],
                withdrawals,
            )
            + _metrics(
                consent,
                [
                    (
                        "automaticCrossBorderRequestEnabled",
                        "Automatic cross-border requests enabled",
                    ),
                    ("actualTransferEvents", "Actual transfer events"),
                    ("consentLinkedTransfers", "Consent-linked transfers"),
                ],
            ),
        )
        + card(
            "Incident register readiness",
            "Technical incident fingerprints are not a compliance incident register. "
            "Named platform-operator access, incident lifecycle and audit history must be "
            "defined before incident creation or updates are available.",
            _metrics(
                source.get("incidentRegister") or {},
                [
                    ("records", "Authoritative incident records"),
                    ("history", "Controlled update history"),
                ],
            ),
        )
    )


def _notes(data: dict[str, Any]) -> list[str]:
    notes = list(data.get("interpretation", []))
    for key, _ in SOURCES:
        notes.extend(data.get(key, {}).get("limitations", []))
    return list(dict.fromkeys(str(note) for note in notes))


def render(data: dict[str, Any], period: Period) -> str:
    body = filters(data, period, report_path="/api/ops/money-obligations")
    school = data.get("schoolFinance") or {}
    individual = data.get("individualFinance") or {}
    configuration = data.get("currentPaymentConfiguration") or {}
    body += ui.observation_note(
        f"Current payment configuration: {configuration.get('mode') or 'unknown'}. "
        "Historical school payment mode is separate; test purchases are not revenue."
    )
    summary = ui.metrics(
        [
            ui.metric(
                "School invoices issued",
                [("Selected period", ui.get(school, "invoices.period.raisedInvoices"))],
            ),
            ui.metric(
                "Outstanding school invoices",
                [("Current snapshot", ui.get(school, "invoices.current.outstandingInvoices"))],
            ),
            ui.metric(
                "Active paid-period learners",
                [("Individual · current", ui.get(individual, "entitlements.activePaidLearners"))],
            ),
            ui.metric(
                "Lapsed paid-period learners",
                [("Individual · current", ui.get(individual, "entitlements.lapsedPaidLearners"))],
            ),
        ]
    )
    overview_charts = (
        '<div class="chart-grid">'
        + ui.bars(
            "School invoice state now",
            [
                ("Paid", ui.get(school, "invoices.current.paidInvoices")),
                ("Outstanding", ui.get(school, "invoices.current.outstandingInvoices")),
            ],
            note="Current invoice categories; payment settlement is separate.",
        )
        + ui.bars(
            "Individual entitlement now",
            [
                ("Active", ui.get(individual, "entitlements.activePaidLearners")),
                ("Lapsed", ui.get(individual, "entitlements.lapsedPaidLearners")),
                ("Queued only", ui.get(individual, "entitlements.queuedOnlyLearners")),
            ],
            note="Entitlement follows runtime period rules, including stored test purchases.",
        )
        + "</div>"
    )
    invoice_amounts = ui.metrics(
        [
            ui.amounts(
                "Invoices issued · face value",
                [("School · period", ui.get(school, "invoices.period.raisedByCurrency"))],
            ),
            ui.amounts(
                "Outstanding · face value",
                [("School · current", ui.get(school, "invoices.current.outstandingByCurrency"))],
            ),
            ui.amounts(
                "Recorded payment flow",
                [("School · period", ui.get(school, "payments.period.netFlowByCurrency"))],
            ),
        ]
    )
    individual_summary = ui.metrics(
        [
            ui.metric(
                "Checkouts created",
                [
                    (
                        "Individual · period",
                        ui.get(individual, "purchases.checkoutsCreatedInPeriod.started"),
                    )
                ],
            ),
            ui.metric(
                "Successful purchase records",
                [
                    (
                        "Individual · current",
                        ui.get(individual, "reconciliation.successfulPurchases"),
                    )
                ],
            ),
            ui.metric(
                "Recorded double-payment flags",
                [("Individual · current", ui.get(individual, "reconciliation.doublePaidFlags"))],
            ),
        ]
    )
    payments = ui.get(individual, "purchases.paymentsInPeriod.byMode") or []
    mode_chart = ui.bars(
        "Paid purchase records by stored mode",
        [(str(row.get("mode", "Unknown")), row.get("paidMonths")) for row in payments],
        note="Test and live records remain separate. This is a record count, not revenue.",
    )
    product_views = []
    for route in ui.product_routes(data, ("individual", "school")):
        if route == "individual":
            product_views.append(
                (
                    route,
                    ui.metrics(
                        [
                            ui.metric(
                                "Active paid-period learners",
                                [
                                    (
                                        "Individual",
                                        ui.get(individual, "entitlements.activePaidLearners"),
                                    )
                                ],
                                "Current snapshot",
                            ),
                            ui.metric(
                                "Lapsed paid-period learners",
                                [
                                    (
                                        "Individual",
                                        ui.get(individual, "entitlements.lapsedPaidLearners"),
                                    )
                                ],
                                "Current snapshot",
                            ),
                            ui.metric(
                                "Queued-only learners",
                                [
                                    (
                                        "Individual",
                                        ui.get(individual, "entitlements.queuedOnlyLearners"),
                                    )
                                ],
                                "Current snapshot",
                            ),
                        ]
                    )
                    + ui.bars(
                        "Individual entitlement now",
                        [
                            ("Active", ui.get(individual, "entitlements.activePaidLearners")),
                            ("Lapsed", ui.get(individual, "entitlements.lapsedPaidLearners")),
                            ("Queued only", ui.get(individual, "entitlements.queuedOnlyLearners")),
                        ],
                        note=(
                            "Runtime period rules can include stored test purchases. "
                            "Entitlement is not revenue."
                        ),
                    ),
                )
            )
        else:
            product_views.append(
                (
                    route,
                    ui.metrics(
                        [
                            ui.metric(
                                "Invoices issued",
                                [("School", ui.get(school, "invoices.period.raisedInvoices"))],
                                "Selected period",
                            ),
                            ui.metric(
                                "Outstanding invoices",
                                [
                                    (
                                        "School",
                                        ui.get(school, "invoices.current.outstandingInvoices"),
                                    )
                                ],
                                "Current snapshot",
                            ),
                            ui.metric(
                                "Overdue by date",
                                [
                                    (
                                        "School",
                                        ui.get(school, "invoices.current.overdueByDateInvoices"),
                                    )
                                ],
                                "Current snapshot",
                            ),
                        ]
                    )
                    + ui.bars(
                        "School invoice state now",
                        [
                            ("Paid", ui.get(school, "invoices.current.paidInvoices")),
                            ("Outstanding", ui.get(school, "invoices.current.outstandingInvoices")),
                        ],
                        note=(
                            "Current invoice categories. Settlement and historical payment mode "
                            "are separate."
                        ),
                    ),
                )
            )
    focused_overview = ui.product_focus(product_views, key="billing-summary")
    body += ui.workspace(
        [
            (
                "overview",
                "Overview",
                "Money records and entitlement are separate measures.",
                focused_overview + ui.dialog("Compare products", summary + overview_charts),
            ),
            (
                "school",
                "School billing",
                "Face values and recorded payment flow by currency.",
                invoice_amounts
                + ui.disclosure(
                    "Invoice, payment and reconciliation tables", school_sections(data)
                ),
            ),
            (
                "individual",
                "Individual plans",
                "Checkouts, recorded paid periods and effective entitlement.",
                individual_summary
                + mode_chart
                + ui.disclosure(
                    "Purchase, entitlement and mode details", individual_sections(data)
                ),
            ),
            (
                "obligations",
                "Rights & retention",
                "Recorded erasure, requests and consent evidence; unknown "
                "completion stays unknown.",
                obligation_sections(data),
            ),
        ]
    )
    windows = [
        [label, value(data.get(key, {}).get("observedUntil")), value(data.get(key, {}).get("asOf"))]
        for key, label in SOURCES
    ]
    body += ui.disclosure(
        "Observation windows, payment setup & evidence limits",
        _table(["Evidence", "Observed through", "Snapshot as of"], windows)
        + _metrics(
            configuration,
            [("mode", "Current configured mode"), ("asOf", "Configuration observed UTC")],
        )
        + "<ul>"
        + "".join(f"<li>{escape(note)}</li>" for note in _notes(data))
        + "</ul>",
    )
    return page(
        navigation_scope=data.get("filters"),
        active="Money and obligations",
        title="Billing & rights",
        lede="Separate recorded money, current entitlement, erasure and unresolved obligations.",
        body=body,
        period=period,
        show_period=False,
    )


def term_report(data: dict[str, Any]) -> str:
    lines = [
        "# Nevo money and obligation evidence",
        "",
        f"Period: {data['period']['from']} to {data['period']['untilExclusive']} (exclusive), UTC.",
        "",
    ]
    mode = (data.get("currentPaymentConfiguration") or {}).get("mode") or "unavailable"
    lines.append(f"Current configured payment mode: {mode} (not historical transaction mode).")
    for key, label in SOURCES:
        source = data.get(key) or {}
        lines.extend(
            [
                f"{label} observed through: {source.get('observedUntil') or 'unavailable'}.",
                f"{label} current snapshot as of: {source.get('asOf') or 'unavailable'}.",
            ]
        )
    for key, path, label, fields in (
        (
            "schoolFinance",
            "invoices.current",
            "School invoice snapshot, major currency units",
            [
                ("invoices", "Retained invoices"),
                ("outstandingByCurrency", "Outstanding by currency"),
            ],
        ),
        (
            "schoolFinance",
            "payments.period",
            "School payment activity, major currency units",
            [
                ("grossReceivedByCurrency", "Received by currency"),
                ("reversedByCurrency", "Reversed by currency"),
                ("netFlowByCurrency", "Net recorded flow"),
            ],
        ),
        (
            "individualFinance",
            "entitlements",
            "Individual current entitlement",
            [
                ("activePaidLearners", "Active paid-period learners"),
                ("lapsedPaidLearners", "Lapsed paid-period learners"),
            ],
        ),
        (
            "obligations",
            "retention.latestJob",
            "Platform retention runner",
            [
                ("lastFinishedAt", "Last finished UTC"),
                ("hoursSinceLastFinish", "Hours since last finish"),
            ],
        ),
        (
            "obligations",
            "incidentRegister",
            "Incident workflow",
            [("records", "Authoritative records"), ("history", "Controlled history")],
        ),
    ):
        item = _get(data.get(key) or {}, path) or {}
        lines.extend(["", f"## {label}", ""])
        if item.get("suppressed") or item.get("status") == "suppressed":
            lines.append("Too few to report; values withheld.")
            continue
        for field, title in fields:
            raw = item.get(field)
            text = "unavailable or withheld" if raw is None else str(raw)
            lines.append(f"- {title}: {text.replace(chr(10), ' ').replace(chr(13), ' ')}")
    lines.extend(["", "## Individual payments by stored mode, minor currency units", ""])
    modes = _get(data.get("individualFinance") or {}, "purchases.paymentsInPeriod.byMode") or []
    if not modes:
        lines.append("Unavailable or withheld; no test/live revenue total is inferred.")
    for row in modes:
        lines.append(
            f"- {row.get('mode')}: {row.get('paidMonths')} paid records; "
            f"minor-unit amounts by currency: {row.get('amountMinorByCurrency')}."
        )
    lines.extend(["", "## Coverage and interpretation", ""])
    lines.extend(f"- {note}" for note in _notes(data))
    return "\n".join(lines) + "\n"
