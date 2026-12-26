"""Operational evidence with global liveness and product navigation kept distinct.

A daily database keepalive is not a worker heartbeat. Latest mutable job/queue
rows are current snapshots, never a historical uptime or queue-length series.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from nevo.db.models.account import School, User
from nevo.db.models.content import Lesson
from nevo.db.models.deferred_media import DeferredLessonMedia
from nevo.db.models.heartbeat import SystemHeartbeat
from nevo.db.models.scheduled_job import ScheduledJobRun

MAX_SOURCE_ROWS = 20_000
ROUTES = ("individual", "school", "unknown")
JOB_NAMES = frozenset(
    {
        "attention.weekly_digest",
        "retention.anonymise",
        "consent.expire_unanswered",
        "safety.expire_review_text",
        "scheduler.refresh_due_dates",
        "sso.roster_sync",
        "sso.health_probe",
        "content.close_stale_parse_runs",
        "sso.close_stale_roster_syncs",
        "billing.issue_invoices",
        "billing.invoice_reminders",
        "me.renewal_reminders",
        "me.double_payment_alerts",
        "me.waitlist_digest",
        "me.waitlist_opening",
        "class_moves.scheduled",
    }
)
JOB_STATES = frozenset({"pending", "running", "succeeded", "failed"})
QUEUE_STATES = frozenset({"queued", "processing", "awaiting_review", "failed", "stale"})


def _time(value: Any) -> datetime | None:
    return value.astimezone(UTC) if isinstance(value, datetime) and value.tzinfo else None


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _jobs(rows: list[dict[str, Any]], as_of: datetime) -> dict[str, Any]:
    named, other = [], 0
    for row in rows:
        name = row.get("name")
        if name not in JOB_NAMES:
            other += 1
            continue
        started, finished = _time(row.get("started")), _time(row.get("finished"))
        # Bad future timestamps do not establish a completed run.
        started = started if started is not None and started <= as_of else None
        finished = finished if finished is not None and finished <= as_of else None
        named.append(
            {
                "job": name,
                "state": row.get("state") if row.get("state") in JOB_STATES else "unknown",
                "lastStartedAt": _iso(started),
                "lastFinishedAt": _iso(finished),
                "secondsSinceLastFinish": (as_of - finished).total_seconds()
                if finished is not None
                else None,
            }
        )
    return {
        "status": "current_snapshot" if rows else "no_evidence",
        "scope": "platform_global",
        "asOf": as_of.isoformat(),
        "jobs": sorted(named, key=lambda row: row["job"]),
        "otherRecordedJobDefinitions": other,
        "executionHistory": None,
        "basis": "latest mutable record per scheduled job; not process or worker liveness",
    }


def _queue(
    rows: list[dict[str, Any]], as_of: datetime, route: str, class_id: UUID | None
) -> dict[str, Any]:
    routes = []
    if class_id is not None:
        rows = []
    for selected in ROUTES:
        if route != "all" and route != selected:
            continue
        groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for row in rows:
            if row.get("route") != selected:
                continue
            kind = str(row.get("kind")) if row.get("kind") in {"image", "audio"} else "other"
            state = str(row.get("state")) if row.get("state") in QUEUE_STATES else "unknown"
            created = _time(row.get("created"))
            if created is not None and created <= as_of:
                groups[(kind, state)].append(row)
        counts = []
        for (kind, state), group in sorted(groups.items()):
            created_times = [_time(row.get("created")) for row in group]
            oldest = min(at for at in created_times if at is not None)
            leases = [_time(row.get("lease")) for row in group]
            counts.append(
                {
                    "kind": kind,
                    "state": state,
                    "jobs": len(group),
                    "oldestCreatedAt": oldest.isoformat(),
                    "oldestAgeSeconds": (as_of - oldest).total_seconds(),
                    "expiredProcessingLeases": sum(
                        lease is not None and lease < as_of for lease in leases
                    )
                    if state == "processing"
                    else 0,
                    "processingWithoutLease": sum(lease is None for lease in leases)
                    if state == "processing"
                    else 0,
                }
            )
        routes.append({"route": selected, "groups": counts})
    return {
        "status": "class_attribution_unavailable" if class_id is not None else "current_snapshot",
        "asOf": as_of.isoformat(),
        "routes": routes,
        "historicalDepth": None,
        "basis": "current retained deferred-media states; route from surviving lesson ownership",
    }


def _assemble(
    beats: list[dict[str, Any]],
    latest: datetime | None,
    jobs: list[dict[str, Any]],
    queue: list[dict[str, Any]],
    *,
    since: datetime,
    until: datetime,
    as_of: datetime,
    route: str,
    class_id: UUID | None,
) -> dict[str, Any]:
    since, until, as_of = (at.astimezone(UTC) for at in (since, until, as_of))
    cutoff = min(until, as_of)
    observed = since < cutoff
    days = set()
    for row in beats:
        at = _time(row.get("at"))
        if at is not None and since <= at < cutoff:
            days.add(at.date())
    period_days = []
    day = since.date()
    while observed and datetime.combine(day, datetime.min.time(), tzinfo=UTC) < cutoff:
        period_days.append(day)
        day += timedelta(days=1)
    latest = _time(latest)
    latest = latest if latest is not None and latest <= as_of else None
    return {
        "from": since.isoformat(),
        "until": until.isoformat(),
        "asOf": as_of.isoformat(),
        "observedUntil": cutoff.isoformat(),
        "health": {
            "databaseKeepalive": {
                "status": "observed_window" if observed else "awaiting_period",
                "scope": "platform_global",
                "daysWithRecordedWrite": len(days) if observed else None,
                "daysWithoutRecordedWrite": len(set(period_days) - days) if observed else None,
                "days": [
                    {"date": day.isoformat(), "writeRecorded": day in days} for day in period_days
                ],
                "current": {
                    "status": "observed" if latest is not None else "no_evidence",
                    "asOf": as_of.isoformat(),
                    "lastRecordedAt": _iso(latest),
                    "ageSeconds": (as_of - latest).total_seconds() if latest is not None else None,
                },
                "basis": "at most one retained daily database-keepalive write; not uptime",
            },
            "scheduledJobs": _jobs(jobs, as_of),
            "deferredMedia": _queue(queue, as_of, route, class_id),
            "endpointServiceLevels": {
                "status": "not_collected",
                "requestCounts": None,
                "errorRate": None,
                "latencyPercentilesMs": None,
            },
            "workerHeartbeats": {"status": "not_collected", "workers": None},
            "deploymentCorrelation": {
                "status": "external_evidence_required",
                "timeline": None,
                "basis": (
                    "build identity and incident fingerprints are not a persisted "
                    "release/log timeline"
                ),
            },
        },
        "navigation": {
            "status": "not_collected",
            "screenViews": None,
            "screenSequences": None,
            "repeatScreenUse": None,
            "exits": None,
            "lessonEntryPoints": None,
            "unusedScreens": None,
            "unreachableScreens": None,
            "clientErrors": {"status": "external_logs_only", "counts": None},
            "basis": "no durable screen-open/entry-source sequence; API calls are not screen views",
        },
        "coverage": {
            "timezone": "UTC",
            "periodStatus": "observed_window" if observed else "awaiting_period",
            "platformGlobalFilters": (
                "daily keepalive and scheduled jobs ignore product/cohort filters"
            ),
            "queueFilters": (
                "route and school use current surviving lesson ownership; "
                "class attribution unavailable"
            ),
            "queueCounts": (
                "operational jobs, not learner counts; synthetic/purged creators/requesters "
                "and synthetic schools excluded"
            ),
            "sourceRowLimit": MAX_SOURCE_ROWS,
            "existingDiagnostics": "retained separately on the System health page",
            "clientErrorSource": (
                "closed metadata and fingerprints in application logs; no queryable database store"
            ),
        },
        "limitations": [
            "A missing daily write is missing keepalive evidence, not measured downtime.",
            "Daily keepalives and last job execution do not establish per-worker liveness.",
            "Scheduled-job and deferred-media states are current snapshots, not period histories.",
            (
                "Expired or absent media leases warrant inspection, not a "
                "conclusion that a worker is down."
            ),
            (
                "Queue trends, endpoint latency/error history and deployment/log "
                "correlations need durable telemetry."
            ),
            (
                "Actual screen capture needs allowed screen IDs, event IDs, "
                "ordering, foreground and entry boundaries."
            ),
            (
                "Unused versus unreachable screens needs an eligible-screen "
                "inventory and eligible users."
            ),
            (
                "No provider probes, client data, raw errors, external log reads "
                "or outbound alerts are performed."
            ),
        ],
    }


async def _rows(session: AsyncSession, query: Any) -> list[dict[str, Any]]:
    rows = (await session.execute(query.limit(MAX_SOURCE_ROWS + 1))).mappings().all()
    if len(rows) > MAX_SOURCE_ROWS:
        raise ValueError("report_row_limit_exceeded")
    return [dict(row) for row in rows]


async def build_operational_health_report(
    session: AsyncSession,
    *,
    since: datetime,
    until: datetime,
    route: str = "all",
    school_id: UUID | None = None,
    class_id: UUID | None = None,
) -> dict[str, Any]:
    if route not in {"all", *ROUTES}:
        raise ValueError("invalid_report_route")
    if (
        since.tzinfo is None
        or until.tzinfo is None
        or not since < until
        or until - since > timedelta(days=366)
    ):
        raise ValueError("invalid_report_period")
    since, until = since.astimezone(UTC), until.astimezone(UTC)
    as_of = datetime.now(UTC)
    cutoff = min(until, as_of)
    beats = await _rows(
        session,
        select(SystemHeartbeat.created_at.label("at")).where(
            SystemHeartbeat.created_at >= since, SystemHeartbeat.created_at < cutoff
        ),
    )
    latest = await _rows(
        session,
        select(func.max(SystemHeartbeat.created_at).label("at")).where(
            SystemHeartbeat.created_at <= as_of
        ),
    )
    jobs = await _rows(
        session,
        select(
            ScheduledJobRun.job_name.label("name"),
            ScheduledJobRun.last_status.label("state"),
            ScheduledJobRun.last_started_at.label("started"),
            ScheduledJobRun.last_finished_at.label("finished"),
        ).where(ScheduledJobRun.created_at <= as_of),
    )
    queue = []
    if class_id is None:
        requester = aliased(User)
        label = case(
            (Lesson.school_id.is_not(None), "school"),
            (and_(Lesson.school_id.is_(None), User.account_type == "individual"), "individual"),
            else_="unknown",
        )
        statement = (
            select(
                label.label("route"),
                DeferredLessonMedia.kind,
                DeferredLessonMedia.status.label("state"),
                DeferredLessonMedia.created_at.label("created"),
                DeferredLessonMedia.lease_until.label("lease"),
            )
            .join(Lesson, Lesson.id == DeferredLessonMedia.lesson_id)
            .join(User, User.id == Lesson.created_by_user_id)
            .join(requester, requester.id == DeferredLessonMedia.requested_by)
            .outerjoin(School, School.id == Lesson.school_id)
            .where(
                DeferredLessonMedia.status.in_(QUEUE_STATES),
                DeferredLessonMedia.created_at <= as_of,
                User.synthetic.is_(False),
                User.retention_purged_at.is_(None),
                requester.synthetic.is_(False),
                requester.retention_purged_at.is_(None),
                or_(Lesson.school_id.is_(None), School.synthetic.is_(False)),
            )
        )
        if route != "all":
            statement = statement.where(label == route)
        if school_id is not None:
            statement = statement.where(Lesson.school_id == school_id)
        queue = await _rows(session, statement)
    return _assemble(
        beats,
        latest[0]["at"] if latest else None,
        jobs,
        queue,
        since=since,
        until=until,
        as_of=as_of,
        route=route,
        class_id=class_id,
    )
