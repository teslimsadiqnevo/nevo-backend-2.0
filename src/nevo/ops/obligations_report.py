"""Retained obligation evidence, without inventing fulfilment or policy clocks."""

from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import and_, case, exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.api.assurance import PURGE_STALE_AFTER_HOURS
from nevo.consent.cross_border import REQUEST_ON
from nevo.db.models.account import ConsentRecord, School, StudentClassEnrollment, User
from nevo.db.models.product import ParentDataRequest
from nevo.db.models.retention import LearnerPurgeReceipt
from nevo.db.models.scheduled_job import ScheduledJobRun
from nevo.transformation_metrics.service import REPORTING_FLOOR

ROUTES = ("individual", "school", "unknown")
MAX_SOURCE_ROWS = 20_000
CONSENT_TYPES = {"data_processing", "cross_border_transfer"}
CONSENT_STATES = {"confirmed", "withdrawn", "pending", "not_sent"}
REMOVAL_COUNT_LIMIT = 10**12


def _time(value: Any) -> datetime | None:
    return value.astimezone(UTC) if isinstance(value, datetime) and value.tzinfo else None


def _family(buckets: dict[str, list[dict[str, Any]]], *, key: str = "student") -> dict[str, Any]:
    populations = [{row[key] for row in rows} for rows in buckets.values()]
    hidden = any(0 < len(people) < REPORTING_FLOOR for people in populations)
    observed = any(populations)
    return {
        "status": "suppressed" if hidden else "observed" if observed else "no_evidence",
        "suppressed": hidden,
        **{name: None if hidden or not observed else len(rows) for name, rows in buckets.items()},
    }


def _oldest(rows: list[dict[str, Any]], field: str, as_of: datetime) -> float | None:
    moments = [_time(row.get(field)) for row in rows]
    valid = [at for at in moments if at is not None and at <= as_of]
    return (as_of - min(valid)).total_seconds() if valid else None


def _latest_job(rows: list[dict[str, Any]], as_of: datetime) -> dict[str, Any]:
    row = rows[0] if rows else {}
    started, finished = _time(row.get("started")), _time(row.get("finished"))
    started = started if started is not None and started <= as_of else None
    finished = finished if finished is not None and finished <= as_of else None
    state = row.get("state")
    return {
        "scope": "platform_global",
        "status": state if state in {"pending", "running", "succeeded", "failed"} else "unknown",
        "lastStartedAt": started.isoformat() if started else None,
        "lastFinishedAt": finished.isoformat() if finished else None,
        "hoursSinceLastFinish": (as_of - finished).total_seconds() / 3600 if finished else None,
        "staleAfterHours": PURGE_STALE_AFTER_HOURS,
        "runCount": row.get("runs") if type(row.get("runs")) is int else None,
        "executionHistory": None,
    }


def _receipt_report(
    rows: list[dict[str, Any]], since: datetime, cutoff: datetime, class_scoped: bool
) -> dict[str, Any]:
    created = [
        row
        for row in rows
        if (at := _time(row.get("created"))) is not None and since <= at < cutoff
    ]
    completed = [
        row
        for row in rows
        if row.get("state") == "completed"
        and (at := _time(row.get("completed"))) is not None
        and since <= at < cutoff
    ]
    body = _family(
        {
            "created": created,
            "completed": completed,
            "retrying": [row for row in created if row["state"] == "retry"],
            "pending": [row for row in created if row["state"] == "pending"],
            "otherState": [
                row for row in created if row["state"] not in {"pending", "retry", "completed"}
            ],
        },
        key="receipt",
    )
    removals = []
    for row in completed:
        counts = row.get("counts")
        if isinstance(counts, dict) and all(
            type(value) is int and 0 <= value <= REMOVAL_COUNT_LIMIT for value in counts.values()
        ):
            removals.append(sum(counts.values()))
    body["removedRecords"] = (
        sum(removals)
        if completed and len(removals) == len(completed) and not body["suppressed"]
        else None
    )
    if class_scoped or since >= cutoff:
        for name in ("created", "completed", "retrying", "pending", "otherState", "removedRecords"):
            body[name] = None
        body["status"] = "class_attribution_unavailable" if class_scoped else "awaiting_period"
    body["attributionBasis"] = (
        "retained receipt school; surviving subject for individual route, otherwise unknown"
    )
    return body


def _rights(
    rows: list[dict[str, Any]], since: datetime, cutoff: datetime, as_of: datetime
) -> dict[str, Any]:
    period = [row for row in rows if since <= row["created"] < cutoff]
    names = {
        "withdrawals": "withdraw_consent",
        "dataRequests": "request_data",
        "objections": "object",
        "restorations": "restore_consent",
    }
    resolved = [
        row
        for row in period
        if (at := _time(row.get("resolved"))) is not None and row["created"] <= at < cutoff
    ]
    buckets = {
        "requests": period,
        **{name: [row for row in period if row["kind"] == kind] for name, kind in names.items()},
        "other": [row for row in period if row["kind"] not in set(names.values())],
        "recordedResolvedByCutoff": resolved,
        "withoutRecordedResolutionByCutoff": [row for row in period if row not in resolved],
    }
    history = _family(buckets)
    if since >= cutoff:
        history["status"] = "awaiting_period"
    opened = [row for row in rows if row["state"] == "open"]
    closed = [row for row in rows if row["state"] == "resolved"]
    current = _family(
        {
            "openRequests": opened,
            "recordedResolved": closed,
            "otherState": [row for row in rows if row["state"] not in {"open", "resolved"}],
        }
    )
    current["oldestOpenSeconds"] = (
        None if current["suppressed"] else _oldest(opened, "created", as_of)
    )
    return {
        "period": history,
        "current": current,
        "deletionRequests": None,
        "deadlineAt": None,
        "acknowledgementRecorded": None,
        "verifiedFulfilment": None,
    }


def _consent(rows: list[dict[str, Any]], since: datetime, cutoff: datetime) -> dict[str, Any]:
    groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        kind = str(row["kind"]) if row["kind"] in CONSENT_TYPES else "other"
        state = str(row["state"]) if row["state"] in CONSENT_STATES else "other"
        groups[(kind, state)].append(row)
    family = _family({f"{kind}:{state}": selected for (kind, state), selected in groups.items()})
    changed = [
        row
        for row in rows
        if row["state"] == "withdrawn"
        and (at := _time(row.get("changed"))) is not None
        and since <= at < cutoff
    ]
    missing = [
        row for row in rows if row["state"] == "withdrawn" and _time(row.get("changed")) is None
    ]
    period = _family({"latestWithdrawalsRecorded": changed, "withoutRecordedChangeTime": missing})
    if period["suppressed"] or family["suppressed"]:
        family.update(status="suppressed", suppressed=True)
        period.update(
            status="suppressed",
            suppressed=True,
            latestWithdrawalsRecorded=None,
            withoutRecordedChangeTime=None,
        )
    if since >= cutoff:
        period.update(
            status="awaiting_period", latestWithdrawalsRecorded=None, withoutRecordedChangeTime=None
        )
    return {
        "current": {
            "status": family["status"],
            "suppressed": family["suppressed"],
            "states": []
            if family["suppressed"]
            else [
                {"consentType": kind, "consentStatus": state, "records": len(selected)}
                for (kind, state), selected in sorted(groups.items())
            ],
        },
        "period": period,
    }


def assemble_report(
    people: list[dict[str, Any]],
    receipts: list[dict[str, Any]],
    requests: list[dict[str, Any]],
    consents: list[dict[str, Any]],
    jobs: list[dict[str, Any]],
    *,
    since: datetime,
    until: datetime,
    as_of: datetime,
    route: str = "all",
    class_id: UUID | None = None,
) -> dict[str, Any]:
    since, until, as_of = since.astimezone(UTC), until.astimezone(UTC), as_of.astimezone(UTC)
    cutoff = min(until, as_of)
    retained, rights, consent = [], [], []
    for name in ROUTES if route == "all" else (route,):
        current = [row for row in people if row["route"] == name]
        scheduled = [row for row in current if _time(row.get("due")) is not None]
        overdue = [row for row in scheduled if row["due"] <= as_of]
        counts = _family(
            {
                "scheduled": scheduled,
                "overdueNotPurged": overdue,
                "notDueYet": [row for row in scheduled if row not in overdue],
            }
        )
        counts["oldestOverdueSeconds"] = (
            None if counts["suppressed"] else _oldest(overdue, "due", as_of)
        )
        retained.append(
            {
                "route": name,
                "current": counts,
                "receipts": _receipt_report(
                    [row for row in receipts if row["route"] == name],
                    since,
                    cutoff,
                    class_id is not None,
                ),
            }
        )
        rights.append(
            {
                "route": name,
                **_rights([row for row in requests if row["route"] == name], since, cutoff, as_of),
            }
        )
        consent.append(
            {
                "route": name,
                **_consent([row for row in consents if row["route"] == name], since, cutoff),
            }
        )
    return {
        "from": since.isoformat(),
        "until": until.isoformat(),
        "asOf": as_of.isoformat(),
        "observedUntil": cutoff.isoformat(),
        "reportingFloor": REPORTING_FLOOR,
        "retention": {"latestJob": _latest_job(jobs, as_of), "routes": retained},
        "rights": {"routes": rights},
        "consent": {
            "routes": consent,
            "automaticCrossBorderRequestEnabled": REQUEST_ON,
            "actualTransferEvents": None,
            "consentLinkedTransfers": None,
        },
        "incidentRegister": {"status": "not_implemented", "records": None, "history": None},
        "coverage": {
            "periodStatus": "awaiting_period" if since >= cutoff else "observed_window",
            "sourceRowLimit": MAX_SOURCE_ROWS,
            "timezone": "UTC",
            "cohortBasis": "current learner membership; retained receipt school "
            "survives subject unlinking",
            "jobScope": "platform global latest mutable job, independent of cohort filters",
            "receiptBasis": "created in period and completed in period are "
            "different overlapping sets",
            "rightsBasis": "retained requests and recorded resolution "
            "timestamps, not proof of delivery",
        },
        "limitations": [
            "A recent retention job is not proof every due learner was removed; "
            "current due dates are separate.",
            "Completed receipts unlink their student. Individual route and prior "
            "synthetic provenance may be unknown; no reconstruction from subject digests.",
            "Receipt counts sum retained nonnegative deleted-record counts, not "
            "people or verified external copies.",
            "Purge receipts do not establish fulfilment of a particular rights "
            "request without a retained request link.",
            "Parent requests have no acknowledgement, policy deadline or "
            "verified-fulfilment ledger. A deletion-request workflow is not "
            "inferred from withdrawals.",
            "Consent state and latest change are not a full transition ledger or "
            "evidence of actual cross-border transfers.",
            "Automatic cross-border requests follow the existing disabled "
            "switch; no automatic delivery is claimed.",
            "No incident register exists. Controlled writes need an agreed "
            "lifecycle, named platform actor authorization and immutable change "
            "history; a shared ops key is not a named actor.",
            "Synthetic/purged learner histories are excluded where surviving "
            "source attribution permits; deleted history is incomplete.",
        ],
    }


def _people(route: str, school_id: UUID | None, class_id: UUID | None) -> Any:
    label = case(
        (and_(User.account_type == "individual", User.school_id.is_(None)), "individual"),
        (and_(User.account_type == "school", User.school_id.is_not(None)), "school"),
        else_="unknown",
    ).label("route")
    query = (
        select(User.id.label("student"), label, User.retention_due_at.label("due"))
        .outerjoin(School, School.id == User.school_id)
        .where(
            User.role == "student",
            User.synthetic.is_(False),
            User.retention_purged_at.is_(None),
            or_(User.school_id.is_(None), School.synthetic.is_(False)),
        )
    )
    if route != "all":
        query = query.where(label == route)
    if school_id is not None:
        query = query.where(User.school_id == school_id)
    if class_id is not None:
        query = query.where(
            exists().where(
                StudentClassEnrollment.student_id == User.id,
                StudentClassEnrollment.class_id == class_id,
            )
        )
    return query.subquery()


async def _rows(session: AsyncSession, statement: Any) -> list[dict[str, Any]]:
    rows = [
        dict(row)
        for row in (await session.execute(statement.limit(MAX_SOURCE_ROWS + 1))).mappings()
    ]
    if len(rows) > MAX_SOURCE_ROWS:
        raise ValueError("report_row_limit_exceeded")
    return rows


async def build_obligations_report(
    session: AsyncSession,
    *,
    since: datetime,
    until: datetime,
    route: str = "all",
    school_id: UUID | None = None,
    class_id: UUID | None = None,
) -> dict[str, Any]:
    if (
        route not in {"all", *ROUTES}
        or since.tzinfo is None
        or until.tzinfo is None
        or not since < until
        or until - since > timedelta(days=366)
    ):
        raise ValueError("invalid_report_scope")
    since, until = since.astimezone(UTC), until.astimezone(UTC)
    as_of = datetime.now(UTC)
    cutoff = min(until, as_of)
    scope = _people(route, school_id, class_id)
    people = await _rows(session, select(scope))
    requests = await _rows(
        session,
        select(
            scope.c.student,
            scope.c.route,
            ParentDataRequest.request_type.label("kind"),
            ParentDataRequest.status.label("state"),
            ParentDataRequest.created_at.label("created"),
            ParentDataRequest.resolved_at.label("resolved"),
        )
        .join(ParentDataRequest, ParentDataRequest.student_id == scope.c.student)
        .where(ParentDataRequest.created_at <= as_of),
    )
    consents = await _rows(
        session,
        select(
            scope.c.student,
            scope.c.route,
            ConsentRecord.consent_type.label("kind"),
            ConsentRecord.status.label("state"),
            ConsentRecord.last_changed_at.label("changed"),
        ).join(ConsentRecord, ConsentRecord.subject_user_id == scope.c.student),
    )
    jobs = await _rows(
        session,
        select(
            ScheduledJobRun.last_status.label("state"),
            ScheduledJobRun.last_started_at.label("started"),
            ScheduledJobRun.last_finished_at.label("finished"),
            ScheduledJobRun.run_count.label("runs"),
        ).where(ScheduledJobRun.job_name == "retention.anonymise"),
    )
    receipts = []
    if class_id is None:
        receipt = LearnerPurgeReceipt
        label = case(
            (receipt.school_id.is_not(None), "school"),
            (and_(User.account_type == "individual", User.school_id.is_(None)), "individual"),
            else_="unknown",
        ).label("route")
        query = (
            select(
                receipt.id.label("receipt"),
                label,
                receipt.status.label("state"),
                receipt.created_at.label("created"),
                receipt.completed_at.label("completed"),
                receipt.counts,
            )
            .outerjoin(User, User.id == receipt.student_id)
            .outerjoin(School, School.id == receipt.school_id)
            .where(
                or_(
                    and_(receipt.created_at >= since, receipt.created_at < cutoff),
                    and_(receipt.completed_at >= since, receipt.completed_at < cutoff),
                ),
                or_(User.id.is_(None), User.synthetic.is_(False)),
                or_(receipt.school_id.is_(None), School.synthetic.is_(False)),
            )
        )
        if route != "all":
            query = query.where(label == route)
        if school_id is not None:
            query = query.where(receipt.school_id == school_id)
        receipts = await _rows(session, query)
    return assemble_report(
        people,
        receipts,
        requests,
        consents,
        jobs,
        since=since,
        until=until,
        as_of=as_of,
        route=route,
        class_id=class_id,
    )
