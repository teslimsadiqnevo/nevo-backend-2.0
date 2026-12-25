"""Preparation operations and account evidence, without private follow-up records.

A finished preparation run is not a unique uploaded document or full media
completion. Current waits and holds are snapshots, never historical states.
"""

from __future__ import annotations

import math
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from statistics import median
from typing import Any
from uuid import UUID

from sqlalchemy import Select, and_, case, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.db.models.account import ConsentRecord, School, StudentClassEnrollment, User
from nevo.db.models.consent import ConsentInvitation, ConsentNotificationOutbox, GuardianInvitation
from nevo.db.models.consent_assurance import AgeCheck
from nevo.db.models.paper_work import PaperWorkEvidence
from nevo.db.models.product import UploadJob, UploadTiming
from nevo.db.models.safety import ContentSafetyEvent
from nevo.db.models.signal_event import LessonSession
from nevo.domain.accounts.age_bands import age_on
from nevo.transformation_metrics.service import REPORTING_FLOOR

MAX_SOURCE_ROWS = 20_000
ROUTES = ("individual", "school", "unknown")
HOLD_REASONS = {
    "date_missing",
    "enrolled_age_band_unavailable",
    "date_gap_exceeds_two_years",
    "outside_enrolled_age_band",
    "reconfirmation_required",
}


def _time(value: Any) -> datetime | None:
    return value.astimezone(UTC) if isinstance(value, datetime) and value.tzinfo else None


def _age(value: Any, now: datetime) -> float | None:
    at = _time(value)
    return (now - at).total_seconds() if at is not None and at <= now else None


def _oldest(rows: list[dict[str, Any]], now: datetime, key: str = "created_at") -> float | None:
    ages = [_age(row.get(key), now) for row in rows]
    valid = [age for age in ages if age is not None]
    return max(valid) if valid else None


def _quantile(values: list[float], fraction: float) -> float | None:
    return sorted(values)[max(0, math.ceil(len(values) * fraction) - 1)] if values else None


def _family(buckets: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    """Hide the whole overlapping family when any populated learner cell is small."""
    people = [{row["student"] for row in rows} for rows in buckets.values()]
    hidden = any(0 < len(group) < REPORTING_FLOOR for group in people)
    observed = any(people)
    return {
        "status": "suppressed" if hidden else "observed" if observed else "no_evidence",
        "suppressed": hidden,
        **{name: None if hidden or not observed else len(rows) for name, rows in buckets.items()},
    }


def _pipeline(
    timings: list[dict[str, Any]],
    jobs: list[dict[str, Any]],
    safety: list[dict[str, Any]],
    paper: list[dict[str, Any]],
    *,
    as_of: datetime,
    awaiting: bool,
    class_scoped: bool,
) -> dict[str, Any]:
    outcomes = {
        key: [row for row in timings if row["outcome"] == key]
        for key in ("ready", "failed", "cancelled")
    }
    seconds, invalid = [], 0
    for row in timings:
        start, end = _time(row.get("started_at")), _time(row.get("finished_at"))
        value = row.get("total_seconds")
        if (
            start is None
            or end is None
            or end < start
            or isinstance(value, bool)
            or not isinstance(value, int | float)
            or not math.isfinite(value)
            or value < 0
            or abs((end - start).total_seconds() - value) > 1
        ):
            invalid += 1
        elif row["outcome"] == "ready":
            seconds.append(float(value))
    days: dict[str, dict[str, Any]] = {}
    for row in timings:
        at = _time(row.get("finished_at"))
        if at is None:
            continue
        day = at.date().isoformat()
        item = days.setdefault(
            day,
            {"day": day, "finishedRuns": 0, "readyRuns": 0, "failedRuns": 0, "cancelledRuns": 0},
        )
        item["finishedRuns"] += 1
        key = {"ready": "readyRuns", "failed": "failedRuns", "cancelled": "cancelledRuns"}.get(
            row["outcome"]
        )
        if key:
            item[key] += 1
    observed = bool(timings)
    available = not class_scoped and not awaiting
    period = {
        "status": "unavailable_class_attribution"
        if class_scoped
        else "awaiting_period"
        if awaiting
        else "observed"
        if observed
        else "no_evidence",
        "finishedRuns": len(timings) if available and observed else None,
        **{
            key + "Runs": len(rows) if available and observed else None
            for key, rows in outcomes.items()
        },
        "repeatRuns": sum(int(row.get("run_number", 1)) > 1 for row in timings)
        if available and observed
        else None,
        "invalidTimingRuns": invalid if available and observed else None,
        "readySeconds": {
            "count": len(seconds) if seconds and available else None,
            "p50": _quantile(seconds, 0.5) if available else None,
            "p90": _quantile(seconds, 0.9) if available else None,
            "p95": _quantile(seconds, 0.95) if available else None,
        },
        "readyWithin90Seconds": sum(value <= 90 for value in seconds)
        if seconds and available
        else None,
        "readyAbove90Seconds": sum(value > 90 for value in seconds)
        if seconds and available
        else None,
        "dailyTotals": [days[key] for key in sorted(days)] if available else [],
        "failureReasons": None,
    }
    waiting = [row for row in jobs if row["status"] == "pending"]
    processing = [row for row in jobs if row["status"] == "processing"]
    queue = {
        "status": "unavailable_class_attribution" if class_scoped else "observed",
        "waitingUploads": len(waiting) if not class_scoped else None,
        "processingUploads": len(processing) if not class_scoped else None,
        "oldestWaitingSeconds": _oldest(waiting, as_of) if not class_scoped else None,
    }
    reviewed = [
        row
        for row in safety
        if _time(row.get("reviewed_at")) is not None and row["reviewed_at"] <= as_of
    ]
    reviewable = [row for row in safety if row.get("reviewable")]
    dispositions: dict[str, int] = defaultdict(int)
    for row in reviewed:
        label = row.get("review_label")
        dispositions[
            label if label in {"true_positive", "false_positive", "uncertain"} else "unclassified"
        ] += 1
    safety_report = {
        "status": "awaiting_period" if awaiting else "observed" if safety else "no_evidence",
        "recordedEvents": len(safety) if safety and not awaiting else None,
        "heldEvents": sum(row["action"] == "block" for row in safety)
        if safety and not awaiting
        else None,
        "reviewedEvents": len(reviewed) if safety and not awaiting else None,
        "pendingReview": sum(row.get("review_label") is None for row in reviewable)
        if safety and not awaiting
        else None,
        "dispositions": [
            {"disposition": label, "count": count} for label, count in sorted(dispositions.items())
        ]
        if not awaiting
        else [],
        "basis": (
            "events created in period; disposition is current as of report, block "
            "is not a retained hold lifecycle"
        ),
    }
    typed = _family(
        {"typedSubmissions": [row for row in paper if row.get("source") == "typed_no_camera"]}
    )
    if awaiting:
        typed["status"] = "awaiting_period"
    typed.update(photoSubmitted=None, photoRead=None, photoRefused=None, photoSkipped=None)
    return {
        "status": "unavailable_class_attribution" if class_scoped else "observed_sources",
        "period": period,
        "queueNow": queue,
        "safety": safety_report,
        "paperWork": typed,
    }


def _accounts(
    people: list[dict[str, Any]],
    consents: list[dict[str, Any]],
    invitations: list[dict[str, Any]],
    outbox: list[dict[str, Any]],
    guardians: list[dict[str, Any]],
    holds: list[dict[str, Any]],
    *,
    since: datetime,
    cutoff: datetime,
    as_of: datetime,
) -> dict[str, Any]:
    cohort = [row for row in people if since <= row["created_at"] < cutoff]
    started = [
        row
        for row in cohort
        if (at := _time(row.get("first_lesson"))) is not None and row["created_at"] <= at < cutoff
    ]
    pending = [row for row in cohort if row not in started]
    funnel = _family(
        {"signedUp": cohort, "firstLessonObserved": started, "noFirstLessonObserved": pending}
    )
    elapsed = [(row["first_lesson"] - row["created_at"]).total_seconds() for row in started]
    funnel["medianSecondsToFirstLesson"] = (
        median(elapsed) if elapsed and not funnel["suppressed"] else None
    )
    if since >= cutoff:
        funnel["status"] = "awaiting_period"
    mismatch = [row for row in holds if row["state"] == "mismatch"]
    current = _family(
        {
            "learners": people,
            "activeAccounts": [row for row in people if row["status"] == "active"],
            "invitedAccounts": [row for row in people if row["status"] == "invited"],
            "deactivatedAccounts": [row for row in people if row["status"] == "deactivated"],
            "ageMismatchHolds": mismatch,
        }
    )
    reasons: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in mismatch:
        for reason in set(row.get("hold_reasons") or []):
            reasons[reason if reason in HOLD_REASONS else "unclassified"].append(row)
    reason_family = _family(dict(reasons))
    if reason_family["suppressed"]:
        current.update(
            dict.fromkeys(
                (
                    "learners",
                    "activeAccounts",
                    "invitedAccounts",
                    "deactivatedAccounts",
                    "ageMismatchHolds",
                )
            )
        )
        current.update(status="suppressed", suppressed=True)
    current["holdReasons"] = (
        []
        if current["suppressed"]
        else [{"reason": key, "count": len(rows)} for key, rows in sorted(reasons.items())]
    )
    live = [
        row
        for row in invitations
        if row["accepted_at"] is None and row["revoked_at"] is None and row["expires_at"] > as_of
    ]
    live_report = _family({"livePending": live})
    live_report["oldestPendingSeconds"] = (
        None if live_report["suppressed"] else _oldest(live, as_of)
    )
    deliveries = {
        key: [row for row in outbox if row["status"] == key]
        for key in ("queued", "processing", "sent", "failed")
    }
    delivery = _family(deliveries)
    delivery["oldestWaitingSeconds"] = (
        None
        if delivery["suppressed"]
        else _oldest(deliveries["queued"] + deliveries["processing"], as_of)
    )
    delivery["inboxDelivery"] = None
    granted: dict[Any, set[str]] = defaultdict(set)
    for row in consents:
        if row["status"] == "confirmed" and row["consent_type"] in {
            "data_processing",
            "cross_border_transfer",
        }:
            granted[row["student"]].add(row["consent_type"])
    nominations: dict[Any, list[dict[str, Any]]] = defaultdict(list)
    for row in guardians:
        nominations[row["student"]].append(row)
    guardian_buckets: dict[str, list[dict[str, Any]]] = {
        name: [] for name in ("outstanding", "dormant", "notNominated", "unknownAge")
    }
    clocks = []
    for row in people:
        if row["route"] != "individual":
            continue
        born = row.get("date_of_birth")
        age = age_on(born, as_of.date()) if born is not None else None
        if age is None:
            guardian_buckets["unknownAge"].append(row)
            continue
        if age >= 18 or len(granted[row["student"]]) == 2:
            continue
        guardian_buckets["outstanding"].append(row)
        history = nominations[row["student"]]
        clock = min((item["created_at"] for item in history), default=row["created_at"])
        clocks.append({"created_at": clock})
        if as_of - clock >= timedelta(days=14):
            guardian_buckets["dormant"].append(row)
        if not any(item["superseded_at"] is None for item in history):
            guardian_buckets["notNominated"].append(row)
    guardian = _family(guardian_buckets)
    guardian["oldestOutstandingSeconds"] = (
        None if guardian["suppressed"] else _oldest(clocks, as_of)
    )
    return {
        "signupFunnel": funnel,
        "current": current,
        "consentInvitationsNow": live_report,
        "consentOutboxNow": delivery,
        "guardiansNow": guardian,
    }


def _people(route: str, school_id: UUID | None, class_id: UUID | None) -> Any:
    label = case(
        (and_(User.account_type == "individual", User.school_id.is_(None)), "individual"),
        (and_(User.account_type == "school", User.school_id.is_not(None)), "school"),
        else_="unknown",
    ).label("route")
    query = (
        select(User.id.label("student"), label, User.created_at, User.status, User.date_of_birth)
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
            exists(
                select(1).where(
                    StudentClassEnrollment.student_id == User.id,
                    StudentClassEnrollment.class_id == class_id,
                )
            )
        )
    return query.subquery()


async def _rows(session: AsyncSession, query: Select[Any]) -> list[dict[str, Any]]:
    result = await session.execute(query.limit(MAX_SOURCE_ROWS + 1))
    rows = [dict(row) for row in result.mappings()]
    if len(rows) > MAX_SOURCE_ROWS:
        raise ValueError("report_row_limit_exceeded")
    return rows


async def build_pipeline_accounts_report(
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
    as_of = datetime.now(UTC)
    cutoff = min(until, as_of)
    people_scope = _people(route, school_id, class_id)
    first = (
        select(LessonSession.student_id, func.min(LessonSession.started_at).label("first_lesson"))
        .where(
            LessonSession.session_type == "lesson",
            LessonSession.lesson_id.is_not(None),
            LessonSession.started_at < cutoff,
        )
        .group_by(LessonSession.student_id)
        .subquery()
    )
    people = await _rows(
        session,
        select(people_scope, first.c.first_lesson)
        .outerjoin(first, first.c.student_id == people_scope.c.student)
        .where(people_scope.c.created_at <= as_of),
    )
    consents = await _rows(
        session,
        select(
            people_scope.c.student,
            people_scope.c.route,
            ConsentRecord.status,
            ConsentRecord.consent_type,
        ).join(ConsentRecord, ConsentRecord.subject_user_id == people_scope.c.student),
    )
    inv = ConsentInvitation
    invitations = await _rows(
        session,
        select(
            people_scope.c.student,
            people_scope.c.route,
            inv.created_at,
            inv.accepted_at,
            inv.revoked_at,
            inv.expires_at,
        )
        .join(inv, inv.student_id == people_scope.c.student)
        .where(inv.created_at <= as_of),
    )
    notice = ConsentNotificationOutbox
    # Legacy notices have only invitation_id. coalesce preserves their child
    # attribution without selecting contacts, URLs or delivery diagnostics.
    outbox = await _rows(
        session,
        select(people_scope.c.student, people_scope.c.route, notice.created_at, notice.status)
        .select_from(notice)
        .outerjoin(inv, inv.id == notice.invitation_id)
        .join(
            people_scope, people_scope.c.student == func.coalesce(notice.student_id, inv.student_id)
        )
        .where(notice.created_at <= as_of),
    )
    guardian = GuardianInvitation
    guardians = await _rows(
        session,
        select(
            people_scope.c.student,
            people_scope.c.route,
            guardian.created_at,
            guardian.superseded_at,
        )
        .join(guardian, guardian.student_id == people_scope.c.student)
        .where(guardian.created_at <= as_of),
    )
    holds = await _rows(
        session,
        select(
            people_scope.c.student, people_scope.c.route, AgeCheck.state, AgeCheck.hold_reasons
        ).join(AgeCheck, AgeCheck.student_id == people_scope.c.student),
    )
    paper = await _rows(
        session,
        select(people_scope.c.student, people_scope.c.route, PaperWorkEvidence.source)
        .join(PaperWorkEvidence, PaperWorkEvidence.student_id == people_scope.c.student)
        .where(PaperWorkEvidence.created_at >= since, PaperWorkEvidence.created_at < cutoff),
    )
    timings: list[dict[str, Any]] = []
    jobs: list[dict[str, Any]] = []
    if class_id is None:
        timing_route = case((UploadTiming.for_me.is_(True), "individual"), else_="school").label(
            "route"
        )
        tq = (
            select(
                timing_route,
                UploadTiming.outcome,
                UploadTiming.run_number,
                UploadTiming.started_at,
                UploadTiming.finished_at,
                UploadTiming.total_seconds,
            )
            .select_from(UploadTiming)
            .outerjoin(UploadJob, UploadJob.id == UploadTiming.upload_id)
            .outerjoin(User, User.id == UploadJob.requested_by_id)
            .outerjoin(School, School.id == UploadJob.school_id)
            .where(
                UploadTiming.synthetic.is_(False),
                or_(
                    User.id.is_(None),
                    and_(User.synthetic.is_(False), User.retention_purged_at.is_(None)),
                ),
                or_(UploadJob.school_id.is_(None), School.synthetic.is_(False)),
                UploadTiming.finished_at >= since,
                UploadTiming.finished_at < cutoff,
            )
        )
        job_route = case(
            (and_(UploadJob.school_id.is_(None), User.account_type == "individual"), "individual"),
            (UploadJob.school_id.is_not(None), "school"),
            else_="unknown",
        ).label("route")
        jq = (
            select(job_route, UploadJob.status, UploadJob.created_at)
            .select_from(UploadJob)
            .join(User, User.id == UploadJob.requested_by_id)
            .outerjoin(School, School.id == UploadJob.school_id)
            .where(
                User.synthetic.is_(False),
                User.retention_purged_at.is_(None),
                or_(UploadJob.school_id.is_(None), School.synthetic.is_(False)),
                UploadJob.created_at <= as_of,
                UploadJob.status.in_(("pending", "processing")),
            )
        )
        if route != "all":
            tq, jq = tq.where(timing_route == route), jq.where(job_route == route)
        if school_id is not None:
            tq, jq = (
                tq.where(UploadJob.school_id == school_id),
                jq.where(UploadJob.school_id == school_id),
            )
        timings, jobs = await _rows(session, tq), await _rows(session, jq)
    event = ContentSafetyEvent
    safety_route = case(
        (event.school_id.is_not(None), "school"),
        (User.account_type == "individual", "individual"),
        else_="unknown",
    ).label("route")
    sq = (
        select(
            safety_route,
            event.action,
            event.review_label,
            event.reviewed_at,
            or_(event.findings.is_not(None), event.review_material.is_not(None)).label(
                "reviewable"
            ),
        )
        .select_from(event)
        .outerjoin(User, User.id == func.coalesce(event.student_id, event.actor_user_id))
        .outerjoin(School, School.id == event.school_id)
        .where(
            event.created_at >= since,
            event.created_at < cutoff,
            or_(
                User.id.is_(None),
                and_(User.synthetic.is_(False), User.retention_purged_at.is_(None)),
            ),
            or_(event.school_id.is_(None), School.synthetic.is_(False)),
        )
    )
    if route != "all":
        sq = sq.where(safety_route == route)
    if school_id is not None:
        sq = sq.where(event.school_id == school_id)
    if class_id is not None:
        sq = sq.where(
            exists(
                select(1).where(
                    StudentClassEnrollment.student_id == event.student_id,
                    StudentClassEnrollment.class_id == class_id,
                )
            )
        )
    safety = await _rows(session, sq)
    sections = []
    for selected in ROUTES if route == "all" else (route,):
        sources = [
            [row for row in source if row["route"] == selected]
            for source in (
                timings,
                jobs,
                safety,
                paper,
                people,
                consents,
                invitations,
                outbox,
                guardians,
                holds,
            )
        ]
        ts, js, ss, ps, us, cs, ins, obs, gs, hs = sources
        sections.append(
            {
                "route": selected,
                "pipeline": _pipeline(
                    ts,
                    js,
                    ss,
                    ps,
                    as_of=as_of,
                    awaiting=since >= cutoff,
                    class_scoped=class_id is not None,
                ),
                "accounts": _accounts(
                    us, cs, ins, obs, gs, hs, since=since, cutoff=cutoff, as_of=as_of
                ),
            }
        )
    return {
        "from": since.isoformat(),
        "until": until.isoformat(),
        "asOf": as_of.isoformat(),
        "observedUntil": cutoff.isoformat(),
        "reportingFloor": REPORTING_FLOOR,
        "routes": sections,
        "coverage": {
            "sourceRowLimit": MAX_SOURCE_ROWS,
            "periodStatus": "awaiting_period" if since >= cutoff else "observed_window",
            "cohortBasis": (
                "current surviving non-synthetic learners and current enrollment; "
                "no historical membership reconstruction"
            ),
            "preparationBoundary": (
                "each recorded run start to upload ready-to-assign, grouped by "
                "finish UTC day; /me extras and practice may follow"
            ),
            "funnelBoundary": (
                "learners created in period to first retained non-null-lesson "
                "lesson session before observed cutoff; no proof of lesson "
                "engagement"
            ),
            "snapshotBasis": "current account, consent and hold state as of report generation",
            "uploadClassAttribution": "unavailable",
            "pipelinePrivacy": (
                "aggregate operational runs, queues and safety events; "
                "learner-linked account and typed-work families use five-learner "
                "suppression"
            ),
        },
        "limitations": [
            (
                "Preparation runs include repeated page reads; repeatRuns are not "
                "unique documents or separately billed retries."
            ),
            (
                "A ready upload is not proof that all media, practice or review "
                "content is ready. The 90-second boundary starts each run, not "
                "upload ingress."
            ),
            (
                "Historical failure reasons were not retained on timing rows; "
                "overwritten free-text errors are not reconstructed or exported."
            ),
            (
                "Deleted upload timings retain their recorded route, but cannot "
                "be school/class attributed or rechecked against a deleted owner."
            ),
            (
                "Class filters cannot safely attribute shared preparation runs or "
                "queue jobs; those measures are unavailable rather than "
                "school-wide totals."
            ),
            (
                "Safety dispositions are current review state on period-created "
                "events, not a historical hold-release lifecycle."
            ),
            (
                "Only typed_no_camera paper-work records count as typed submissions. "
                "Photo lifecycle totals remain unavailable in this report."
            ),
            (
                "Signup funnel is observed registration to first retained lesson "
                "start; it is not proof of completed activation, school "
                "activation or a historical access decision."
            ),
            (
                "Current waits exclude expired/revoked/accepted consent "
                "invitations. Outbox sent means dispatch recorded, never inbox "
                "delivery or reading."
            ),
            (
                "Guardian state follows existing minor/consent/14-day nomination "
                "clock rules; unknown birth dates remain unknown. Dormancy gates "
                "upload, not all learning."
            ),
            (
                "Only current age-mismatch holds and account status are reported. "
                "No historical hold transitions or complete access-policy "
                "decision is invented."
            ),
        ],
    }
