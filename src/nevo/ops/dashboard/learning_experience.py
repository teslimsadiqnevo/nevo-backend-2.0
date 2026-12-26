"""Learning explanations displayed as state, evidence and explicit gaps."""

from html import escape
from typing import Any

from nevo.ops.dashboard import presentation as ui
from nevo.ops.dashboard.outcomes import ROUTE_NAMES, filters, status, value
from nevo.ops.dashboard.pages import card, table
from nevo.ops.dashboard.shell import Period, page


def _rows(report: dict[str, Any], section: str) -> list[tuple[str, dict[str, Any]]]:
    result = []
    for row in report.get("routes", []):
        item: Any = row
        for key in section.split("."):
            item = item.get(key) if isinstance(item, dict) else None
        result.append((ROUTE_NAMES.get(row["route"], "Unattributed"), item or {}))
    return result


def _metric(item: dict[str, Any], path: str) -> Any:
    selected: Any = item
    for key in path.split("."):
        selected = selected.get(key) if isinstance(selected, dict) else None
    return selected


def _table(
    headers: list[str], rows: list[list[str]], empty: str = "No reportable evidence."
) -> str:
    return table([(label, index > 1) for index, label in enumerate(headers)], rows, empty)


def affect_sections(data: dict[str, Any]) -> str:
    rows, boredom, actions = [], [], []
    for name, section in _rows(data["affectScaffolds"], "affect"):
        for state in section.get("states", []):
            rows.append(
                [name, value(state.get("label")), status(state)]
                + [
                    value(state.get(key))
                    for key in (
                        "decisions",
                        "learnerReports",
                        "withConcept",
                        "subsequentEvidence",
                        "newlyReachedAfter",
                        "followUpPending",
                    )
                ]
            )
            if state.get("decisions") is not None and not state.get("suppressed"):
                for action, count in (state.get("actions") or {}).items():
                    if count is None or count:
                        actions.append(
                            [
                                name,
                                value(state.get("label")),
                                escape(str(action).replace("_", " ")),
                                value(count),
                            ]
                        )
            if state.get("state") == "boredom":
                response = state.get("boredomResponse") or {}
                boredom.append(
                    [name, status(state)]
                    + [
                        value(response.get(key))
                        for key in (
                            "scaffoldWithdrawal",
                            "harderWork",
                            "bothObserved",
                            "continuedEngagement",
                        )
                    ]
                )
    return card(
        "Detected states and subsequent evidence",
        "Engine inferences and learner check-ins are separate observations. "
        "A later reached state does not establish that a response caused improvement.",
        _table(
            [
                "Product",
                "Detected state",
                "Coverage",
                "Decisions",
                "Learner reports",
                "Concept known",
                "Follow-up observed",
                "Reached afterwards",
                "Pending follow-up",
            ],
            rows,
        )
        + "<details><summary>Recorded engine responses</summary>"
        + _table(
            ["Product", "State", "Response", "Count"],
            actions,
            "No reportable engine response observations.",
        )
        + "</details>",
    ) + card(
        "Boredom: support and challenge",
        "Only recorded applied responses can establish both reduced support and harder work. "
        "An offer alone is not a completed response; missing components remain unavailable.",
        _table(
            [
                "Product",
                "Coverage",
                "Support withdrawn",
                "Harder work accepted",
                "Both recorded",
                "Later recorded activity",
            ],
            boredom,
        ),
    )


def scaffold_sections(data: dict[str, Any]) -> str:
    scaffolds, accommodations, slow_history = [], [], []
    for name, section in _rows(data["affectScaffolds"], "scaffolds"):
        scaffolds.append(
            [name, status(section)]
            + [
                value(section.get(key))
                for key in (
                    "observedProblems",
                    "fadingEvents",
                    "increasedSupport",
                    "followUpObserved",
                    "previouslyReachedLevelHeldAfterFading",
                    "reachedAtNextObservedCheck",
                    "followUpPending",
                )
            ]
        )
    for name, section in _rows(data["affectScaffolds"], "accommodations"):
        for change in section.get("changes", []):
            label = str(change.get("accommodation", "Unknown")).replace("_", " ")
            accommodations.append(
                [name, escape(label), status(change)]
                + [
                    value(change.get(key))
                    for key in (
                        "added",
                        "removed",
                        "activeNow",
                        "withMultiLessonEvidence",
                        "medianObservedLessons",
                        "medianCompletedDurationDays",
                        "medianActiveDurationDays",
                    )
                ]
            )
    for name, section in _rows(data["affectScaffolds"], "slowProfileHistory"):
        slow_history.append(
            [name, status(section)]
            + [
                value(section.get(key))
                for key in (
                    "recordedChanges",
                    "withObservedEventCount",
                    "withoutObservedEventCount",
                    "supportingSessionLinks",
                )
            ]
        )
    return (
        card(
            "Scaffolding and later mastery evidence",
            "A held reached level needs a reached baseline and a later check on the same level. "
            "Reaching something later without that baseline is a separate temporal association.",
            _table(
                [
                    "Product",
                    "Coverage",
                    "Observed problems",
                    "Support reductions",
                    "Support increases",
                    "Follow-up observed",
                    "Prior reached level held",
                    "Reached at next check",
                    "Pending",
                ],
                scaffolds,
            ),
        )
        + card(
            "Accommodations across sessions",
            "Pattern labels and lesson counts are retained where recorded. "
            "Completed durations require both dates. Exact source links remain a gap.",
            _table(
                [
                    "Product",
                    "Accommodation",
                    "Coverage",
                    "Established",
                    "Withdrawn",
                    "Recorded active now",
                    "Multi-lesson evidence",
                    "Median observed lessons",
                    "Median completed days",
                    "Median active days",
                ],
                accommodations,
            ),
        )
        + card(
            "Slow-layer audit coverage",
            "Recorded pattern counts and profile history are evidence summaries. "
            "Missing source-session links remain an explicit audit gap.",
            _table(
                [
                    "Product",
                    "Coverage",
                    "Recorded changes",
                    "Observed-event count present",
                    "Observed-event count absent",
                    "Source-session links",
                ],
                slow_history,
            ),
        )
    )


def calibration_sections(data: dict[str, Any]) -> str:
    rows, trends, paired = [], [], []
    for name, section in _rows(data["calibrationReading"], "calibration"):
        rows.append(
            [name, status(section)]
            + [
                value(section.get(key))
                for key in (
                    "predictions",
                    "answeredPredictions",
                    "unansweredPredictions",
                    "pendingPredictions",
                    "ambiguousPredictions",
                    "meanAbsoluteGap",
                )
            ]
        )
        pair = section.get("pairedTrend") or {}
        paired.append(
            [name, status(pair)]
            + [
                value(pair.get(key))
                for key in ("pairedLearners", "gapNarrowed", "gapWidened", "unchanged")
            ]
        )
        for point in section.get("trends", []):
            trends.append(
                [name, value(point.get("from")), status(point)]
                + [
                    value(point.get(key))
                    for key in (
                        "predictions",
                        "answeredPredictions",
                        "unansweredPredictions",
                        "pendingPredictions",
                        "meanAbsoluteGap",
                    )
                ]
            )
    return card(
        "Expected versus reached in checks",
        "Calibration compares an expected level with the highest correctly answered check level, "
        "rather than sustained mastery. Missing levelled answers cannot establish a gap. "
        "School predictions remain unavailable where they are not captured.",
        _table(
            [
                "Product",
                "Coverage",
                "Predictions",
                "Answered",
                "No levelled answer",
                "Pending marking",
                "Ambiguous",
                "Mean absolute level gap",
            ],
            rows,
        )
        + "<details><summary>Weekly calibration evidence</summary>"
        + _table(
            [
                "Product",
                "Week from",
                "Coverage",
                "Predictions",
                "Answered",
                "No levelled answer",
                "Pending marking",
                "Mean absolute level gap",
            ],
            trends,
        )
        + "</details>",
    ) + card(
        "Calibration change for matched learners",
        "Compare learners observed in both halves of the reporting window. This separates a "
        "matched cohort from changes caused by different people appearing in each half.",
        _table(
            ["Product", "Coverage", "Matched learners", "Gap narrowed", "Gap widened", "Unchanged"],
            paired,
        ),
    )


def reading_sections(data: dict[str, Any]) -> str:
    current_rows, direction_rows = [], []
    for name, section in _rows(data["calibrationReading"], "reading"):
        current = section.get("current") or {}
        states = current.get("states") or {}
        current_rows.append(
            [name, status(current)]
            + [value(states.get(key)) for key in ("at", "support", "none", "no_evidence")]
        )
        changes = section.get("changes") or {}
        direction_rows.append(
            [name, status(changes)]
            + [
                value(changes.get(key))
                for key in (
                    "comparableUpdates",
                    "readingEstimateIncreased",
                    "readingEstimateDecreased",
                    "conceptEstimateIncreased",
                    "conceptEstimateDecreased",
                    "baselineUnavailableUpdates",
                )
            ]
        )
    return card(
        "Reading separately from concept mastery",
        "Current reading state uses the existing engine read and recorded text demand. "
        "Low reading demand differs from needing support and from having no evidence. "
        "These are estimates, not diagnoses.",
        _table(
            [
                "Product",
                "Coverage",
                "Reading at demand",
                "Support likely needed",
                "Low reading demand",
                "No evidence",
            ],
            current_rows,
        ),
    ) + card(
        "Recorded estimate changes",
        "Reading and concept directions are separate observations. Seeded or incompatible "
        "baselines are excluded. Historical support transitions need retained demand context.",
        _table(
            [
                "Product",
                "Coverage",
                "Comparable updates",
                "Reading estimate up",
                "Reading estimate down",
                "Concept estimate up",
                "Concept estimate down",
                "Baseline unavailable",
            ],
            direction_rows,
        ),
    )


def engagement_sections(data: dict[str, Any]) -> str:
    sessions, timing, section_times, returns, exits, lesson_times = [], [], [], [], [], []
    for row in data["engagement"].get("routes", []):
        name = ROUTE_NAMES.get(row["route"], "Unattributed")
        observed = row.get("sessions") or {}
        sessions.append(
            [name, status(observed)]
            + [
                value(observed.get(key))
                for key in (
                    "started",
                    "declaredCompleted",
                    "verifiedCompleted",
                    "explicitExits",
                    "missingEnd",
                    "openAtObservedCutoff",
                )
            ]
        )
        returns.append(
            [
                name,
                status(observed),
                value((observed.get("wallClockSeconds") or {}).get("median")),
                value((observed.get("returnIntervalsSeconds") or {}).get("median")),
                value(observed.get("repeatLessonVisits")),
            ]
        )
        for lesson in (observed.get("lessonBreakdown") or {}).get("groups", []):
            lesson_times.append(
                [
                    name,
                    value(lesson.get("lessonId")),
                    status(lesson),
                    value(lesson.get("sessions")),
                    value((lesson.get("wallClockSeconds") or {}).get("median")),
                ]
            )
        effort = row.get("timing") or {}
        timing.append(
            [
                name,
                status(effort),
                value(effort.get("recordedSectionSamples")),
                value((effort.get("clientSectionSeconds") or {}).get("median")),
                value((effort.get("firstCorrectFromSessionStartSeconds") or {}).get("median")),
                value(effort.get("offlineVerifiedCorrectSamples")),
                value(effort.get("invalidSamples")),
                value(effort.get("duplicateSamples")),
            ]
        )
        for section in effort.get("sections", []):
            section_times.append(
                [
                    name,
                    value(section.get("lessonId")),
                    value(section.get("position")),
                    status(section),
                    value(section.get("samples")),
                    value(section.get("medianSeconds")),
                ]
            )
        drop = row.get("dropOff") or {}
        for key, basis in (
            ("currentExitPositions", "Current saved progress"),
            ("historicalSessionExitPositions", "Observed session exits"),
        ):
            for point in drop.get(key, []):
                exits.append([name, basis, value(point.get("position")), value(point.get("count"))])
    return (
        card(
            "Lesson journeys and explicit exits",
            "Declared completion and server-verified completion are different facts. An unclosed "
            "session is not proof of active study or a choice to abandon the lesson.",
            _table(
                [
                    "Product",
                    "Coverage",
                    "Started",
                    "Declared complete",
                    "Verified complete",
                    "Explicit exits",
                    "Missing end",
                    "Open at observed cutoff",
                ],
                sessions,
            ),
        )
        + card(
            "Duration and return behaviour",
            "Median seconds use recorded session wall-clock boundaries and return intervals. "
            "These are not active effort or time spent reading.",
            _table(
                [
                    "Product",
                    "Coverage",
                    "Median session seconds",
                    "Median return interval seconds",
                    "Repeat lesson visits",
                ],
                returns,
            )
            + "<details><summary>Recorded duration by lesson</summary>"
            + _table(
                [
                    "Product",
                    "Lesson reference",
                    "Coverage",
                    "Sessions",
                    "Median closed-session seconds",
                ],
                lesson_times,
                "No reportable lesson-duration groups.",
            )
            + "</details>",
        )
        + card(
            "Recorded effort and section timing",
            "Client section durations are reported observations. Active study time and question "
            "presentation latency need authoritative boundaries. First-correct "
            "timing is wall-clock from session start, not from the question appearing.",
            _table(
                [
                    "Product",
                    "Coverage",
                    "Section samples",
                    "Median client section seconds",
                    "Median session-to-first-correct seconds",
                    "Offline correct syncs, excluded",
                    "Invalid samples",
                    "Duplicate samples",
                ],
                timing,
            )
            + "<details><summary>Comparable recorded section groups</summary>"
            + _table(
                [
                    "Product",
                    "Lesson reference",
                    "Section position",
                    "Coverage",
                    "Samples",
                    "Median client seconds",
                ],
                section_times,
            )
            + "</details>",
        )
        + card(
            "Where recorded journeys stop",
            "Current saved positions and historical explicit session exits are kept separate. "
            "Unknown or missing exits are not assigned a position or an abandonment reason.",
            _table(["Product", "Basis", "Position", "Count"], exits),
        )
    )


def render(data: dict[str, Any], period: Period) -> str:
    body = filters(data, period, report_path="/api/ops/learning-experience")
    engagement = data.get("engagement") or {}
    summary = ui.metrics(
        [
            ui.metric("Sessions started", ui.route_values(engagement, "sessions.started")),
            ui.metric(
                "Verified complete", ui.route_values(engagement, "sessions.verifiedCompleted")
            ),
            ui.metric(
                "Sessions without an end",
                ui.route_values(engagement, "sessions.missingEnd"),
                "Missing ends are not confirmed abandonment",
            ),
            ui.metric(
                "Median closed-session time",
                ui.route_values(engagement, "sessions.wallClockSeconds.median"),
                "Wall time, not verified active effort",
                seconds=True,
            ),
        ]
    )
    charts = (
        '<div class="chart-grid">'
        + ui.bars("Session starts by product", ui.route_values(engagement, "sessions.started"))
        + ui.bars(
            "Verified completions by product",
            ui.route_values(engagement, "sessions.verifiedCompleted"),
            note="Server verification is separate from declared completion.",
        )
        + "</div>"
    )
    calibration = data.get("calibrationReading") or {}
    calibration_chart = ui.bars(
        "Average prediction gap",
        ui.route_values(calibration, "calibration.meanAbsoluteGap"),
        unit="levels",
        note=(
            "Available individual checks only; a prediction gap is separate from sustained mastery."
        ),
    )
    product_views = []
    for route in ui.product_routes(data):
        product_views.append(
            (
                route,
                ui.metrics(
                    [
                        ui.product_metric(
                            engagement,
                            route,
                            "sessions.started",
                            "Sessions started",
                            "Selected period",
                        ),
                        ui.product_metric(
                            engagement,
                            route,
                            "sessions.verifiedCompleted",
                            "Verified complete",
                            "Server-verified session outcome",
                        ),
                        ui.product_metric(
                            engagement,
                            route,
                            "sessions.wallClockSeconds.median",
                            "Median closed-session time",
                            "Wall time, not active effort",
                            seconds=True,
                        ),
                    ]
                )
                + ui.bars(
                    "Session records",
                    [
                        ("Started", ui.product_value(engagement, "sessions.started", route)),
                        (
                            "Verified complete",
                            ui.product_value(engagement, "sessions.verifiedCompleted", route),
                        ),
                        (
                            "Without an end",
                            ui.product_value(engagement, "sessions.missingEnd", route),
                        ),
                    ],
                    note="Counts overlap. Missing ends are not confirmed abandonment.",
                ),
            )
        )
    focused_summary = ui.product_focus(product_views, key="engagement-summary")
    body += ui.workspace(
        [
            (
                "engagement",
                "Engagement",
                "Session activity and recorded duration at a glance.",
                focused_summary
                + ui.dialog("Compare products", summary + charts)
                + ui.disclosure("Session, timing and journey details", engagement_sections(data)),
            ),
            (
                "support",
                "Support & response",
                "Recorded states, support changes and subsequent evidence.",
                affect_sections(data) + scaffold_sections(data),
            ),
            (
                "calibration",
                "Prediction checks",
                "Compare expected and answered levels without treating "
                "pending marking as a result.",
                calibration_chart
                + ui.disclosure(
                    "Prediction and weekly comparison tables", calibration_sections(data)
                ),
            ),
            (
                "reading",
                "Reading",
                "Reading evidence is shown separately from concept mastery.",
                reading_sections(data),
            ),
        ]
    )
    cutoffs = []
    for key, label in (
        ("affectScaffolds", "Affect and support"),
        ("calibrationReading", "Calibration and reading"),
        ("engagement", "Engagement"),
    ):
        source = data.get(key) or {}
        coverage = source.get("coverage") or {}
        cutoffs.append(
            [
                label,
                value(source.get("observedUntil") or coverage.get("observedUntil")),
                value(source.get("snapshotAsOf") or source.get("asOf")),
            ]
        )
    notes = list(data.get("interpretation", []))
    for key in ("affectScaffolds", "calibrationReading", "engagement"):
        notes.extend(data.get(key, {}).get("limitations", []))
    body += ui.disclosure(
        "Observation windows & evidence limits",
        _table(["Evidence", "Observed through", "Snapshot as of"], cutoffs)
        + "<ul>"
        + "".join(f"<li>{escape(str(note))}</li>" for note in dict.fromkeys(notes))
        + "</ul>",
    )
    return page(
        navigation_scope=data.get("filters"),
        active="Learning and engagement",
        title="Learning experience",
        lede="What the engine observed, how support changed, and what happened afterwards.",
        body=body,
        period=period,
        show_period=False,
    )


def term_report(data: dict[str, Any]) -> str:
    """Fixed labels and already-suppressed aggregate values only."""
    lines = [
        "# Nevo learning and engagement evidence",
        "",
        f"Period: {data['period']['from']} to {data['period']['untilExclusive']} (exclusive), UTC.",
        "",
    ]
    for key, label in (
        ("affectScaffolds", "Affect and support"),
        ("calibrationReading", "Calibration and reading"),
        ("engagement", "Engagement"),
    ):
        source = data.get(key) or {}
        cutoff = source.get("observedUntil") or (source.get("coverage") or {}).get("observedUntil")
        lines.append(f"{label} observed through: {cutoff or 'unavailable'}.")
        snapshot = source.get("snapshotAsOf") or source.get("asOf")
        lines.append(f"{label} current snapshot as of: {snapshot or 'unavailable'}.")
    lines.append("")
    metrics = [
        (
            "calibrationReading",
            "reading.current",
            "Reading separately from concept mastery",
            [
                ("states.at", "Reading at recorded demand"),
                ("states.support", "Reading support likely needed"),
                ("states.none", "Low recorded reading demand"),
                ("states.no_evidence", "No reading evidence"),
            ],
        ),
        (
            "affectScaffolds",
            "scaffolds",
            "Scaffolding",
            [
                ("fadingEvents", "Recorded support reductions"),
                ("followUpObserved", "Subsequent evidence observations"),
                (
                    "previouslyReachedLevelHeldAfterFading",
                    "Previously reached level held at later check",
                ),
            ],
        ),
        (
            "calibrationReading",
            "calibration",
            "Calibration",
            [
                ("predictions", "Recorded predictions"),
                ("answeredPredictions", "Answered predictions"),
                ("unansweredPredictions", "No levelled answer recorded"),
                ("pendingPredictions", "Pending marking"),
                ("meanAbsoluteGap", "Mean absolute level gap"),
            ],
        ),
        (
            "engagement",
            "sessions",
            "Engagement",
            [
                ("started", "Sessions started"),
                ("verifiedCompleted", "Verified complete"),
                ("explicitExits", "Explicit exits"),
                ("missingEnd", "Missing end"),
            ],
        ),
    ]
    for source, section_path, title, fields in metrics:
        lines += [f"## {title}", ""]
        for name, item in _rows(data[source], section_path):
            lines += [f"### {name}", ""]
            if item.get("suppressed"):
                lines += ["Too few to report; counts withheld.", ""]
                continue
            for key, label in fields:
                number = _metric(item, key)
                lines.append(
                    f"- {label}: {number if number is not None else 'unavailable or withheld'}"
                )
            lines.append("")
    lines += ["## Recorded affect and responses", ""]
    labels = {"frustration": "Frustration", "confusion": "Confusion", "boredom": "Boredom"}
    for name, section in _rows(data["affectScaffolds"], "affect"):
        for state in section.get("states", []):
            state_label = labels.get(state.get("state"))
            if state_label is None:
                continue
            lines.append(f"### {name}: {state_label}")
            lines.append("")
            if state.get("suppressed"):
                lines += ["Too few to report; counts withheld.", ""]
                continue
            for key, text in (
                ("decisions", "Engine decisions"),
                ("learnerReports", "Learner reports"),
                ("subsequentEvidence", "Subsequent evidence observations"),
            ):
                number = state.get(key)
                lines.append(
                    f"- {text}: {number if number is not None else 'unavailable or withheld'}"
                )
            lines.append("")
    lines += ["## Accommodations", ""]
    for name, section in _rows(data["affectScaffolds"], "accommodations"):
        for change in section.get("changes", []):
            label = {"reading": "Reading", "attention": "Attention", "numerical": "Numerical"}.get(
                change.get("accommodation"), "Other recorded accommodation"
            )
            lines += [f"### {name}: {label}", ""]
            if change.get("suppressed"):
                lines += ["Too few to report; counts withheld.", ""]
                continue
            for key, text in (
                ("added", "Established in period"),
                ("removed", "Withdrawn in period"),
                ("activeNow", "Active now"),
                ("withMultiLessonEvidence", "Multi-lesson summary evidence"),
            ):
                number = change.get(key)
                lines.append(
                    f"- {text}: {number if number is not None else 'unavailable or withheld'}"
                )
            lines.append("")
    lines += ["## Interpretation", ""]
    notes = list(data.get("interpretation", []))
    for key in ("affectScaffolds", "calibrationReading", "engagement"):
        notes.extend(data.get(key, {}).get("limitations", []))
    lines += [f"- {note}" for note in dict.fromkeys(str(note) for note in notes)]
    return "\n".join(lines) + "\n"
