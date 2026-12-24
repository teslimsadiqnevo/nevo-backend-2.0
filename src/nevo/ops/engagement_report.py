"""Observed engagement, separating wall time, client timing and absent evidence.

No open-session interval is counted as active study. Session completion flags
are not substituted for the server's verified completion decision. These are
descriptive observations, never a diagnosis or a claim of causal effect.
"""

from __future__ import annotations

import math
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from statistics import median
from typing import Any
from uuid import UUID

from sqlalchemy import Select, Text, and_, case, cast, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.db.models.account import School, StudentClassEnrollment, User
from nevo.db.models.content import LessonSegment
from nevo.db.models.product import LessonProgress, LessonQuestionAttempt
from nevo.db.models.signal_event import LessonSession, SignalEvent
from nevo.transformation_metrics.service import REPORTING_FLOOR

MAX_ROWS = 20_000
ROUTES = ("individual", "school", "unknown")
SIGNALS = ("time_on_segment", "system_busy", "break_end")
SESSION_COUNTS = (
    "started",
    "declaredCompleted",
    "verifiedCompleted",
    "explicitExits",
    "missingEnd",
    "openAtObservedCutoff",
    "repeatLessonVisits",
    "invalidSessionTiming",
)
TIMING_COUNTS = (
    "recordedSectionSamples",
    "busySamples",
    "breakEndSamples",
    "invalidSamples",
    "duplicateSamples",
    "sessionsWithoutRecordedOnlineVerifiedCorrect",
    "offlineVerifiedCorrectSamples",
    "unmappedSectionSamples",
)


def _time(value: Any) -> datetime | None:
    return value.astimezone(UTC) if isinstance(value, datetime) and value.tzinfo else None


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) and number >= 0 else None


def _stats(values: list[float], basis: str) -> dict[str, Any]:
    return {
        "count": len(values) if values else None,
        "median": median(values) if values else None,
        "basis": basis,
    }


def _hide(groups: list[set[Any]]) -> bool:
    return any(0 < len(group) < REPORTING_FLOOR for group in groups)


def _position(value: Any) -> str:
    # exit_position is free text. Return only bounded numeric positions,
    # never a possible lesson title, learner name, or authored text.
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 10_000:
        return str(value)
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 5:
        return str(int(value)) if int(value) <= 10_000 else "unclassified"
    return "unclassified"


def _lesson_times(rows: list[dict[str, Any]], until: datetime, suppressed: bool) -> dict[str, Any]:
    if suppressed or not rows:
        return {"status": "suppressed" if suppressed else "no_evidence", "groups": []}
    lessons: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        try:
            lesson = str(UUID(str(row.get("lesson"))))
        except (ValueError, TypeError, AttributeError):
            return {"status": "unavailable", "groups": []}
        lessons[lesson].append(row)
    result = []
    for lesson, group in sorted(lessons.items()):
        people = {row["student"] for row in group}
        durations, observed = [], set()
        for row in group:
            began, ended = _time(row.get("started_at")), _time(row.get("ended_at"))
            if began is not None and ended is not None and began <= ended < until:
                durations.append((ended - began).total_seconds())
                observed.add(row["student"])
        if len(people) < REPORTING_FLOOR or _hide([observed]):
            # Withhold the complete lesson partition; otherwise route totals
            # and the other lesson groups can reveal the small group.
            return {"status": "suppressed", "groups": []}
        result.append(
            {
                "lessonId": lesson,
                "status": "observed",
                "sessions": len(group),
                "wallClockSeconds": _stats(durations, "closed-session wall-clock duration"),
            }
        )
    return {"status": "observed", "groups": result}


def _session_report(rows: list[dict[str, Any]], until: datetime) -> dict[str, Any]:
    groups: dict[str, list[Any]] = defaultdict(list)
    wall, intervals = [], []
    wall_people: set[Any] = set()
    interval_people: set[Any] = set()
    for row in rows:
        person = row["student"]
        groups["started"].append(person)
        began, ended = _time(row.get("started_at")), _time(row.get("ended_at"))
        verified = _time(row.get("verified_complete_at"))
        closed_in_window = began is not None and ended is not None and began <= ended < until
        if ended is None:
            groups["missingEnd"].append(person)
        if ended is None or ended >= until:
            groups["openAtObservedCutoff"].append(person)
        if began is None or (ended is not None and ended < began):
            groups["invalidSessionTiming"].append(person)
        if closed_in_window:
            assert began is not None and ended is not None
            wall.append((ended - began).total_seconds())
            wall_people.add(person)
            if row.get("completion_status") == "completed":
                groups["declaredCompleted"].append(person)
            if row.get("completion_status") == "exited":
                groups["explicitExits"].append(person)
        if began is not None and verified is not None and began <= verified < until:
            groups["verifiedCompleted"].append(person)
        prior = _time(row.get("prior_started_at"))
        if began is not None and prior is not None and prior < began:
            intervals.append((began - prior).total_seconds())
            interval_people.add(person)
        prior_lesson = _time(row.get("prior_lesson_started_at"))
        if began is not None and prior_lesson is not None and prior_lesson < began:
            groups["repeatLessonVisits"].append(person)
    suppressed = bool(rows) and _hide(
        [set(values) for values in groups.values()] + [wall_people, interval_people]
    )
    return {
        "status": "suppressed" if suppressed else "observed" if rows else "no_evidence",
        "suppressed": suppressed,
        **{name: None if suppressed or not rows else len(groups[name]) for name in SESSION_COUNTS},
        "wallClockSeconds": _stats(
            [] if suppressed else wall, "closed-session wall-clock duration"
        ),
        "returnIntervalsSeconds": _stats(
            [] if suppressed else intervals, "elapsed time between recorded lesson-session starts"
        ),
        "lessonBreakdown": _lesson_times(rows, until, suppressed),
        "limitations": [
            "Session cohort is lesson sessions started in the selected period.",
            "Completion/exit evidence must precede the observed cutoff, never a future term end.",
            "Missing ends and still-open intervals are unknown, not inferred abandonment.",
            "Declared completion differs from server-verified completion; categories may overlap.",
            "Wall-clock and intervals between starts are not active learning time.",
        ],
    }


def _timing_report(
    sessions: list[dict[str, Any]], attempts: list[dict[str, Any]], signals: list[dict[str, Any]]
) -> dict[str, Any]:
    groups: dict[str, list[Any]] = defaultdict(list)
    client_values, first_correct = [], []
    client_people: set[Any] = set()
    correct_people: set[Any] = set()
    section_values: dict[tuple[str, str, int], list[float]] = defaultdict(list)
    section_people: dict[tuple[str, str, int], set[Any]] = defaultdict(set)
    first_by_session: dict[Any, datetime] = {}
    by_session = {row["session"]: row for row in sessions}
    for attempt in attempts:
        at = _time(attempt.get("submitted_at"))
        sitting = by_session.get(attempt.get("session"))
        began = _time(sitting.get("started_at")) if sitting else None
        if not sitting or began is None or at is None or at < began:
            continue
        if attempt.get("offline_marked") is True:
            groups["offlineVerifiedCorrectSamples"].append(attempt["student"])
            continue
        ended = _time(sitting.get("ended_at"))
        if ended is not None and at > ended:
            continue
        previous = first_by_session.get(attempt["session"])
        if previous is None or at < previous:
            first_by_session[attempt["session"]] = at
    for sitting in sessions:
        began = _time(sitting.get("started_at"))
        at = first_by_session.get(sitting["session"])
        if began is not None and at is not None:
            first_correct.append((at - began).total_seconds())
            correct_people.add(sitting["student"])
        else:
            groups["sessionsWithoutRecordedOnlineVerifiedCorrect"].append(sitting["student"])
    seen = set()
    for event in signals:
        person = event["student"]
        raw_data = event.get("data")
        data: dict[str, Any] = raw_data if isinstance(raw_data, dict) else {}
        at = _time(event.get("at"))
        duration = _number(data.get("durationMs"))
        if at is None or duration is None:
            groups["invalidSamples"].append(person)
            continue
        client_id = data.get("clientEventId")
        segment = data.get("segmentId")
        segment = segment if isinstance(segment, str) and len(segment) <= 160 else None
        key = (
            (person, event["session"], client_id)
            if isinstance(client_id, str) and 0 < len(client_id) <= 128
            else (
                person,
                event["session"],
                event["type"],
                at,
                segment,
                duration,
                data.get("awayTimeExcluded") is True,
                data.get("awayTimingUnestablished") is True,
            )
        )
        if key in seen:
            groups["duplicateSamples"].append(person)
            continue
        seen.add(key)
        if event["type"] == "system_busy":
            groups["busySamples"].append(person)
        elif event["type"] == "break_end":
            groups["breakEndSamples"].append(person)
        elif event["type"] == "time_on_segment":
            if data.get("awayTimingUnestablished") is True:
                groups["invalidSamples"].append(person)
                continue
            groups["recordedSectionSamples"].append(person)
            # These flags are in open client event_data. The retained row
            # does not establish whether ingestion actually set the flag.
            # Never upgrade a claimed adjustment to verified timing.
            client_values.append(duration / 1000)
            client_people.add(person)
            position = event.get("position")
            if (
                isinstance(position, int)
                and not isinstance(position, bool)
                and 1 <= position <= 10_000
                and isinstance(event.get("section"), UUID)
                and isinstance(event.get("lesson"), UUID)
            ):
                section_key = (str(event["lesson"]), str(event["section"]), position)
                section_values[section_key].append(duration / 1000)
                section_people[section_key].add(person)
            else:
                groups["unmappedSectionSamples"].append(person)
    participants = {row["student"] for row in sessions + signals + attempts}
    suppressed = bool(participants) and _hide(
        [participants, client_people, correct_people]
        + [set(values) for values in groups.values()]
        + list(section_people.values())
    )
    return {
        "status": "suppressed" if suppressed else "observed" if participants else "no_evidence",
        "suppressed": suppressed,
        **{
            name: None if suppressed or not participants else len(groups[name])
            for name in TIMING_COUNTS
        },
        "clientSectionSeconds": _stats(
            [] if suppressed else client_values, "per recorded client section-timing observation"
        ),
        "verifiedAdjustedSectionSeconds": {
            "count": None,
            "median": None,
            "status": "unavailable",
            "basis": "retained signal flags do not independently prove server adjustment",
        },
        "sections": []
        if suppressed
        else [
            {
                "lessonId": lesson,
                "sectionId": section,
                "position": position,
                "status": "observed",
                "suppressed": False,
                "samples": len(values),
                "medianSeconds": median(values),
            }
            for (lesson, section, position), values in sorted(section_values.items())
        ],
        "firstCorrectFromSessionStartSeconds": _stats(
            [] if suppressed else first_correct,
            "wall-clock to first recorded online server-verified correct submission",
        ),
        "firstQuestionPresentationLatency": None,
        "activeStudySeconds": None,
        "limitations": [
            "Section samples are not summed; cumulative or overlapping samples may exist.",
            "Client adjustment flags cannot establish historical server verification.",
            "Section groups use retained same-lesson section IDs and ordinal positions.",
            "Section material may have changed; timing is not a versioned comparison.",
            "Exact retry observations are deduplicated conservatively; client IDs may be missing.",
            "Busy/break samples are not subtracted; overlap and lifecycle are incomplete.",
            "Question presentation time and a complete active-study history are unavailable.",
            "Offline sync/reconciliation timestamps are excluded from first-correct timing.",
            "No reporting-only idle cutoff or active-time estimate is invented.",
        ],
    }


def _drop_off_report(
    sessions: list[dict[str, Any]], progress: list[dict[str, Any]], until: datetime
) -> dict[str, Any]:
    historical: dict[str, list[Any]] = defaultdict(list)
    current: dict[str, list[Any]] = defaultdict(list)
    for row in sessions:
        end, began = _time(row.get("ended_at")), _time(row.get("started_at"))
        if (
            row.get("completion_status") == "exited"
            and end is not None
            and began is not None
            and began <= end < until
        ):
            historical[_position(row.get("exit_position"))].append(row["student"])
    for row in progress:
        current[_position(row.get("segment_position"))].append(row["student"])
    buckets = list(historical.values()) + list(current.values())
    suppressed = _hide([set(values) for values in buckets])

    def positions(source: dict[str, list[Any]]) -> list[dict[str, Any]]:
        return (
            []
            if suppressed
            else [{"position": key, "count": len(values)} for key, values in sorted(source.items())]
        )

    return {
        "status": "suppressed" if suppressed else "observed" if buckets else "no_evidence",
        "suppressed": suppressed,
        "currentExitPositions": positions(current),
        "historicalSessionExitPositions": positions(historical),
        "limitations": [
            "Only explicit recorded exits are counted, not missing session ends.",
            "Current progress cursor is not a reconstructed historical section exit.",
            "Positions are numeric cursors; free-text exits are unclassified.",
            "Exit counts do not prove abandonment or a format's effect.",
        ],
    }


def _assemble_report(
    sessions: list[dict[str, Any]],
    attempts: list[dict[str, Any]],
    signals: list[dict[str, Any]],
    progress: list[dict[str, Any]],
    *,
    since: datetime,
    until: datetime,
    as_of: datetime,
    route: str = "all",
) -> dict[str, Any]:
    cutoff = min(until, as_of)
    awaiting = since >= cutoff
    if awaiting:
        sessions, attempts, signals, progress = [], [], [], []
    else:
        sessions = [
            row
            for row in sessions
            if (at := _time(row.get("started_at"))) is not None and since <= at < cutoff
        ]
        selected_sittings = {(row["student"], row["session"]) for row in sessions}
        attempts = [
            row
            for row in attempts
            if (row["student"], row["session"]) in selected_sittings
            and (at := _time(row.get("submitted_at"))) is not None
            and since <= at < cutoff
        ]
        signals = [
            row
            for row in signals
            if (row["student"], row["session"]) in selected_sittings
            and ((at := _time(row.get("at"))) is None or since <= at < cutoff)
        ]
    routes: list[dict[str, Any]] = []
    for name in ROUTES if route == "all" else (route,):
        selected = [
            [row for row in source if row["route"] == name]
            for source in (sessions, attempts, signals, progress)
        ]
        sits, answers, events, cursors = selected
        routes.append(
            {
                "route": name,
                "sessions": _session_report(sits, cutoff),
                "timing": _timing_report(sits, answers, events),
                "dropOff": _drop_off_report(sits, cursors, cutoff),
            }
        )
        if awaiting:
            for name_section in ("sessions", "timing", "dropOff"):
                routes[-1][name_section]["status"] = "awaiting_period"
    return {
        "from": since.isoformat(),
        "until": until.isoformat(),
        "asOf": as_of.isoformat(),
        "observedUntil": cutoff.isoformat(),
        "reportingFloor": REPORTING_FLOOR,
        "routes": routes,
        "coverage": {
            "cohortBasis": "current school/class membership",
            "timezone": "UTC",
            "sessionBasis": "lesson sessions started in selected period",
            "currentProgressBasis": "latest progress exit cursors as of report generation",
            "sourceRowLimit": MAX_ROWS,
            "activeStudyHistoryAvailable": False,
            "periodStatus": "awaiting_period" if awaiting else "observed_window",
        },
        "limitations": [
            "Only retained sessions/signals are measured; collection completeness is unknown.",
            "Small nonzero cells suppress their subsection and complementary statistics.",
            "Routes have no cross-route total that could disclose withheld small groups.",
        ],
    }


def _scope(route: str, school_id: UUID | None, class_id: UUID | None) -> Any:
    label = case(
        (and_(User.account_type == "individual", User.school_id.is_(None)), "individual"),
        (and_(User.account_type == "school", User.school_id.is_not(None)), "school"),
        else_="unknown",
    ).label("route")
    query = (
        select(User.id.label("student"), label)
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


async def _rows(session: AsyncSession, query: Select[Any]) -> list[dict[str, Any]]:
    rows = (await session.execute(query.limit(MAX_ROWS + 1))).mappings().all()
    if len(rows) > MAX_ROWS:
        raise ValueError("report_row_limit_exceeded")
    return [dict(row) for row in rows]


async def build_engagement_report(
    session: AsyncSession,
    *,
    since: datetime,
    until: datetime,
    route: str = "all",
    school_id: UUID | None = None,
    class_id: UUID | None = None,
) -> dict[str, Any]:
    if route not in {"all", *ROUTES}:
        raise ValueError("unknown_learning_route")
    if (
        since.tzinfo is None
        or until.tzinfo is None
        or not since < until
        or until - since > timedelta(days=366)
    ):
        raise ValueError("invalid_reporting_period")
    people = _scope(route, school_id, class_id)
    as_of = datetime.now(UTC)
    cutoff = min(until, as_of)
    if since >= cutoff:
        return _assemble_report([], [], [], [], since=since, until=until, as_of=as_of, route=route)
    sitting = LessonSession
    history = (
        select(
            people.c.student,
            people.c.route,
            sitting.id.label("session"),
            sitting.lesson_id.label("lesson"),
            sitting.started_at,
            sitting.ended_at,
            sitting.completion_status,
            sitting.verified_complete_at,
            sitting.exit_position,
            func.lag(sitting.started_at)
            .over(partition_by=sitting.student_id, order_by=(sitting.started_at, sitting.id))
            .label("prior_started_at"),
            func.lag(sitting.started_at)
            .over(
                partition_by=(sitting.student_id, sitting.lesson_id),
                order_by=(sitting.started_at, sitting.id),
            )
            .label("prior_lesson_started_at"),
        )
        .select_from(sitting)
        .join(people, people.c.student == sitting.student_id)
        .where(
            sitting.session_type == "lesson",
            sitting.lesson_id.is_not(None),
            sitting.started_at < cutoff,
        )
        .subquery()
    )
    sessions = await _rows(session, select(history).where(history.c.started_at >= since))
    attempt = LessonQuestionAttempt
    attempts = await _rows(
        session,
        select(
            history.c.student,
            history.c.route,
            attempt.session_id.label("session"),
            attempt.submitted_at,
            attempt.offline_marked,
        )
        .select_from(attempt)
        .join(history, history.c.session == attempt.session_id)
        .where(
            history.c.started_at >= since,
            attempt.submitted_at >= history.c.started_at,
            attempt.submitted_at < cutoff,
            or_(
                attempt.offline_marked.is_(True),
                history.c.ended_at.is_(None),
                attempt.submitted_at <= history.c.ended_at,
            ),
            attempt.correct.is_(True),
            attempt.server_verified_at.is_not(None),
            attempt.server_verified_at < cutoff,
        ),
    )
    signal = SignalEvent
    signals = await _rows(
        session,
        select(
            history.c.student,
            history.c.route,
            signal.session_id.label("session"),
            signal.event_type.label("type"),
            signal.timestamp.label("at"),
            signal.event_data.label("data"),
            LessonSegment.id.label("section"),
            LessonSegment.lesson_id.label("lesson"),
            LessonSegment.sequence_order.label("position"),
        )
        .select_from(signal)
        .join(history, history.c.session == signal.session_id)
        .outerjoin(
            LessonSegment,
            and_(
                LessonSegment.lesson_id == history.c.lesson,
                cast(LessonSegment.id, Text) == signal.event_data["segmentId"].as_string(),
            ),
        )
        .where(
            history.c.started_at >= since,
            signal.timestamp >= history.c.started_at,
            signal.timestamp >= since,
            signal.timestamp < cutoff,
            or_(history.c.ended_at.is_(None), signal.timestamp <= history.c.ended_at),
            signal.event_type.in_(SIGNALS),
        ),
    )
    progress = await _rows(
        session,
        select(people.c.student, people.c.route, LessonProgress.segment_position)
        .select_from(LessonProgress)
        .join(people, people.c.student == LessonProgress.student_id)
        .where(
            LessonProgress.status == "exited",
            LessonProgress.updated_at <= as_of,
        ),
    )
    return _assemble_report(
        sessions,
        attempts,
        signals,
        progress,
        since=since,
        until=until,
        as_of=as_of,
        route=route,
    )
