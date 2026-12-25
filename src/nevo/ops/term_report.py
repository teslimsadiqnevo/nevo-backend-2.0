"""Capture existing aggregate reports without inventing a single historical snapshot.

The captured artifact is the reproducibility boundary: it retains the selected
filters, source data, observation windows and definitions. Re-running later can
change current-state snapshots and is not a reconstruction of this artifact.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, time, timedelta
from typing import Any
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.api.ops_learning_experience import build_report as build_learning_experience_report
from nevo.api.ops_money_obligations import build_report as build_money_obligations_report
from nevo.api.ops_outcomes import Route
from nevo.api.ops_outcomes import build_report as build_outcomes_report
from nevo.api.ops_product_operations import build_report as build_product_operations_report
from nevo.ops.dashboard.shell import Period
from nevo.ops.schema_version import expected_revision

REPORT_VERSION = 1
QUERY_BUDGET_SECONDS = 20.0
RECOVERY_BUDGET_SECONDS = 5.0

Builder = Callable[
    [AsyncSession, Period, Route, UUID | None, UUID | None], Awaitable[dict[str, Any]]
]


def _builders() -> tuple[tuple[str, str, Builder], ...]:
    return (
        ("outcomes", "Learning outcomes", build_outcomes_report),
        ("learningExperience", "Teaching effectiveness", build_learning_experience_report),
        ("productOperations", "Product operations", build_product_operations_report),
        ("moneyObligations", "Money and obligations", build_money_obligations_report),
    )


# This is an implementation/capture map, not a claim that a cohort has evidence.
# Runtime source failure is represented separately from missing instrumentation.
_COVERAGE = (
    (
        1,
        "Mastery and movement",
        "outcomes",
        "partial",
        "Current state and collected transitions",
        "Route collection gates and retained history limit period movement.",
    ),
    (
        2,
        "Step attribution",
        "outcomes",
        "partial",
        "Retained step/check observations",
        "Complete versioned step populations and attribution history remain incomplete.",
    ),
    (
        3,
        "Interventions and outcomes",
        "outcomes",
        "partial",
        "Recorded intervention follow-up",
        "A shared exposure/withdrawal/outcome lifecycle and durable links remain incomplete.",
    ),
    (
        4,
        "Affect and response",
        "learningExperience",
        "partial",
        "Explicit named retained markers",
        "Named capture is incomplete; temporal follow-up does not establish causation.",
    ),
    (
        5,
        "Scaffolds and accommodations",
        "learningExperience",
        "partial",
        "Support/history evidence",
        "Exact session/target links and durable slow-layer supporting evidence remain incomplete.",
    ),
    (
        6,
        "Spaced return and retention",
        "outcomes",
        "partial",
        "Retained reviews and return windows",
        "Complete review-opportunity and intervention lifecycle evidence is missing.",
    ),
    (
        7,
        "Calibration",
        "learningExperience",
        "partial",
        "Individual predictions and levelled answers",
        "School prediction capture is absent; unresolved grading and "
        "ambiguous intervals are separate.",
    ),
    (
        8,
        "Reading separately",
        "learningExperience",
        "partial",
        "Current state and estimate directions",
        "Historical demand context cannot reconstruct all earlier support states.",
    ),
    (
        9,
        "Engagement and effort",
        "learningExperience",
        "partial",
        "Sessions and recorded client timing",
        "Verified active effort, presentation latency and abandonment reasons are unavailable.",
    ),
    (
        10,
        "Preparation pipeline",
        "productOperations",
        "partial",
        "Recorded runs, queues and safety",
        "Ready boundaries, failure history and the full photo lifecycle remain incomplete.",
    ),
    (
        11,
        "People and accounts",
        "productOperations",
        "partial",
        "Signup/first lesson and current waits",
        "Inbox delivery and historical account/hold transitions are not reconstructed.",
    ),
    (
        12,
        "Cost and consumption",
        "productOperations",
        "partial",
        "Source-separated cost and credits",
        "Verified balances, top-ups, exclusive cost overlap and "
        "cache opportunities remain missing.",
    ),
    (
        13,
        "Providers",
        "productOperations",
        "partial",
        "Attempts, logical requests and failure groups",
        "Attempt-level text usage and additional retry billing are incomplete.",
    ),
    (
        14,
        "Obligations",
        "moneyObligations",
        "partial",
        "Retention, requests and consent records",
        "Verified fulfilment, transfer events and a named-operator "
        "incident workflow remain missing.",
    ),
    (
        15,
        "Money",
        "moneyObligations",
        "partial",
        "Invoices, payment records and purchased periods",
        "Settlement, historical school mode and individual refunds are not established.",
    ),
    (
        16,
        "System health",
        "productOperations",
        "partial",
        "Existing diagnostics and job/queue snapshots",
        "Endpoint history, per-worker liveness and deploy/log correlation remain incomplete.",
    ),
    (
        17,
        "Navigation and use",
        "productOperations",
        "missing",
        "No durable screen-event sequence",
        "Screen views, repeat use, exits and entry points cannot be inferred from API calls.",
    ),
    (
        18,
        "School external assessment results",
        "outcomes",
        "partial",
        "Named-staff result API and audit",
        "The frontend entry form and mature comparable school results remain dependencies.",
    ),
)

_DEFINITIONS = (
    (
        "period",
        "Selected period",
        "Whole UTC days; from is inclusive and untilExclusive is exclusive.",
    ),
    ("cutoff", "Observed cutoff", "Each source limits observations to its actual generation time."),
    (
        "snapshot",
        "Current state",
        "Current membership/state is separately dated, not period-end history.",
    ),
    (
        "privacy",
        "Reporting floor",
        "Existing five-learner and complementary-cell suppression is retained.",
    ),
    (
        "unknown",
        "Unavailable evidence",
        "Missing, suppressed, pending and source failures are not zero.",
    ),
    (
        "causation",
        "Follow-up",
        "Subsequent evidence is association, not proof of an intervention effect.",
    ),
    (
        "mastery",
        "Mastery versus calibration",
        "Sustained mastery and a correctly answered check differ.",
    ),
    (
        "effort",
        "Effort",
        "Wall-clock/client timing is not verified active study or question latency.",
    ),
    (
        "money",
        "Money",
        "Currencies, major/minor units and stored payment modes remain source-separated.",
    ),
    (
        "costs",
        "Provider costs",
        "Media/gateway estimates are not combined into an unreconciled total.",
    ),
    (
        "entitlement",
        "Entitlement",
        "Current access follows runtime rules, not an inferred cash balance.",
    ),
    (
        "obligations",
        "Obligation clocks",
        "Retained elapsed age does not invent a legal deadline or fulfilment.",
    ),
)

_ROW_CAP_CODES = {
    "outcomes_report_too_large",
    "learning_experience_report_too_large",
    "product_operations_report_too_large",
    "money_obligations_report_too_large",
}
_UNAVAILABLE_CODES = {
    "outcomes_evidence_temporarily_unavailable",
    "learning_experience_evidence_unavailable",
    "product_operations_evidence_unavailable",
    "money_obligations_evidence_unavailable",
}


def _failure(error: Exception) -> str | None:
    if isinstance(error, TimeoutError):
        return "source_timeout"
    if isinstance(error, SQLAlchemyError):
        return "source_database_unavailable"
    if isinstance(error, ValueError) and str(error) == "report_row_limit_exceeded":
        return "source_row_limit_exceeded"
    if isinstance(error, HTTPException):
        detail: dict[str, Any] = error.detail if isinstance(error.detail, dict) else {}
        code = detail.get("code")
        if error.status_code == 422 and code in _ROW_CAP_CODES:
            return "source_row_limit_exceeded"
        if error.status_code == 503 and code in _UNAVAILABLE_CODES:
            if isinstance(error.__cause__, TimeoutError):
                return "source_timeout"
            if isinstance(error.__cause__, SQLAlchemyError):
                return "source_database_unavailable"
            return "source_temporarily_unavailable"
    return None


def _commit() -> str | None:
    for name in ("DEPLOY_COMMIT", "HEROKU_SLUG_COMMIT", "RENDER_GIT_COMMIT"):
        value = os.environ.get(name, "")
        if re.fullmatch(r"[a-fA-F0-9]{7,40}", value):
            return value.lower()
    return None


def _capture(data: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ValueError("invalid_aggregate_report")
    captured: dict[str, Any] = json.loads(json.dumps(data, allow_nan=False))
    return captured


def _windows(sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # Only fixed structural paths and timestamp field names enter the manifest.
    paths = {
        "outcomes": ("mastery", "followUp", "schoolResults"),
        "learningExperience": ("affectScaffolds", "calibrationReading", "engagement"),
        "productOperations": ("pipelineAccounts", "economics", "operationalHealth"),
        "moneyObligations": ("individualFinance", "schoolFinance", "obligations"),
    }
    result = []
    for source in sources:
        data = source["data"] or {}
        for path in paths[source["key"]]:
            item = data.get(path) or {}
            coverage = item.get("coverage") or {}
            result.append(
                {
                    "sourceKey": source["key"],
                    "component": path,
                    "status": source["status"],
                    "observedUntil": item.get("observedUntil") or coverage.get("observedUntil"),
                    "snapshotAsOf": item.get("snapshotAsOf") or item.get("asOf"),
                }
            )
    return result


def _coverage(sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    available = {source["key"] for source in sources if source["status"] == "available"}
    return [
        {
            "section": section,
            "title": title,
            "status": state if key in available else "unavailable",
            "measurementStatus": state,
            "sourceKeys": [key],
            "availableEvidence": evidence,
            "dependencies": [dependency],
        }
        for section, title, key, state, evidence, dependency in _COVERAGE
    ]


async def _recover(session: AsyncSession) -> bool:
    try:
        async with asyncio.timeout(RECOVERY_BUDGET_SECONDS):
            await session.rollback()
        return True
    except (SQLAlchemyError, TimeoutError):
        return False


async def build_term_report(
    session: AsyncSession,
    period: Period,
    route: Route = "all",
    school_id: UUID | None = None,
    class_id: UUID | None = None,
) -> dict[str, Any]:
    """Capture four aggregate envelopes; the caller supplies a clean read session."""
    if route not in {"all", "individual", "school"} or not 1 <= period.days <= 366:
        raise HTTPException(422, detail={"code": "invalid_term_report_scope"})
    if route == "individual" and (school_id is not None or class_id is not None):
        raise HTTPException(422, detail={"code": "individual_route_has_no_school_cohort"})
    try:
        until = datetime.combine(period.last + timedelta(days=1), time.min, tzinfo=UTC)
    except OverflowError as error:
        raise HTTPException(422, detail={"code": "invalid_term_report_scope"}) from error
    if isinstance(session, AsyncSession) and (session.new or session.dirty or session.deleted):
        raise ValueError("report_session_has_pending_changes")
    started = datetime.now(UTC)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + QUERY_BUDGET_SECONDS
    sources: list[dict[str, Any]] = []
    recovery_failed = False
    for key, label, builder in _builders():
        source_started = datetime.now(UTC)
        remaining = deadline - loop.time()
        data, error_code = None, None
        if recovery_failed:
            error_code = "session_recovery_failed"
        elif remaining <= 0:
            error_code = "report_budget_exhausted"
        else:
            try:
                async with asyncio.timeout(remaining):
                    data = _capture(await builder(session, period, route, school_id, class_id))
            except (HTTPException, SQLAlchemyError, TimeoutError, ValueError) as error:
                error_code = _failure(error)
                if error_code is None:
                    raise
                recovery_failed = not await _recover(session)
        sources.append(
            {
                "key": key,
                "label": label,
                "status": "available" if data is not None else "unavailable",
                "data": data,
                "errorCode": error_code,
                "captureStartedAt": source_started.isoformat(),
                "captureFinishedAt": datetime.now(UTC).isoformat(),
            }
        )
    finished = datetime.now(UTC)
    available = sum(source["status"] == "available" for source in sources)
    return {
        "reportVersion": REPORT_VERSION,
        "captureId": str(uuid4()),
        "generatedAt": finished.isoformat(),
        "period": {
            "from": datetime.combine(period.first, time.min, tzinfo=UTC).isoformat(),
            "untilExclusive": until.isoformat(),
            "timezone": "UTC",
        },
        "filters": {
            "route": route,
            "schoolId": str(school_id) if school_id else None,
            "classId": str(class_id) if class_id else None,
        },
        "status": "sources_loaded"
        if available == len(sources)
        else "partial"
        if available
        else "unavailable",
        "sources": sources,
        "definitions": [
            {"key": key, "label": label, "definition": text} for key, label, text in _DEFINITIONS
        ],
        "coverage": _coverage(sources),
        "limitations": [
            "Source availability is separate from complete measurement coverage or observed data.",
            "Existing privacy suppression, denominators and interpretation remain source-specific.",
            "Overlapping sources are not added together; currencies and "
            "test/live modes stay separate.",
            "Reads are sequential, not an atomic database snapshot; source cutoffs are retained.",
            "Archive this captured artifact to reproduce it. "
            "Re-running can change current snapshots.",
            "Source row caps and a combined query deadline can produce "
            "explicit partial availability.",
            "This report does not authorize publishing learner evidence "
            "or filling missing history.",
        ],
        "manifest": {
            "captureStartedAt": started.isoformat(),
            "captureFinishedAt": finished.isoformat(),
            "codeCommit": _commit(),
            "expectedSchemaRevision": expected_revision(),
            "appliedSchemaRevision": None,
            "schemaBasis": "expected source-tree revision; not a fresh applied-database check",
            "consistency": "sequential_reads_not_atomic_snapshot",
            "archiveBasis": (
                "captured aggregate envelopes plus filters, definitions and source cutoffs"
            ),
            "coverageBasis": (
                "implementation and retained capture; cohort evidence remains source-specific"
            ),
            "sourceObservationWindows": _windows(sources),
            "queryBudgetSeconds": QUERY_BUDGET_SECONDS,
            "recoveryBudgetSeconds": RECOVERY_BUDGET_SECONDS,
            "budgetBasis": (
                "query deadline excludes up to five extra seconds of failed-transaction cleanup; "
                "later queries never begin after the deadline"
            ),
            "captureElapsedSeconds": round(loop.time() - (deadline - QUERY_BUDGET_SECONDS), 3),
        },
    }
