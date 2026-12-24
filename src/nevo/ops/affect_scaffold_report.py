"""Recorded affect responses, scaffold changes and accommodation evidence.

The report never turns weak comprehension/engagement proxies into named affect.
It distinguishes explicit learner reports from named engine evidence. Follow-up
is a same-concept temporal association, not a causal or diagnostic claim.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from statistics import median
from typing import Any
from uuid import UUID

from sqlalchemy import Select, and_, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.db.models.account import School, StudentClassEnrollment, User
from nevo.db.models.learner_profile import LearnerProfileHistory
from nevo.db.models.learning_support import AccommodationChange
from nevo.db.models.mastery import ScaffoldProblemLog
from nevo.db.models.mastery_evidence import MasteryTransitionEvidence
from nevo.db.models.signal_event import AdaptationDecision, SignalEvent
from nevo.intelligence.accommodations import MIN_CONFIRMING_LESSONS
from nevo.transformation_metrics.service import REPORTING_FLOOR

MAX_SOURCE_ROWS = 20_000
FOLLOW_UP_DAYS = 7
RESPONSE_MINUTES = 10
ROUTES = ("individual", "school", "unknown")
STATES = {"frustration": "Frustration", "confusion": "Confusion", "boredom": "Boredom"}
STATE_MARKERS = {
    "frustration": "frustration",
    "frustrated": "frustration",
    "frustration_detected": "frustration",
    "confusion": "confusion",
    "confused": "confusion",
    "confusion_detected": "confusion",
    "boredom": "boredom",
    "bored": "boredom",
    "boredom_detected": "boredom",
}
ACTIONS = {
    "simplify",
    "expand",
    "slower",
    "rechunk",
    "offer_hint",
    "show_socratic_panel",
    "offer_modality_shift",
    "modality_suggestion",
    "calculation_scaffold",
}
INTENSITY = {"full_support": 0, "partial_support": 1, "hints_only": 2, "independent": 3}
ACCOMMODATIONS = ("reading", "attention", "numerical")
ACTIVITY_TYPES = (
    "feeling_checkin",
    "step_up_offered",
    "step_up_accepted",
    "step_up_declined",
    "comprehension_response",
    "calculation_step_response",
    "time_on_segment",
    "reading_chunk_viewed",
    "module_boundary_reached",
)


@dataclass(frozen=True)
class Decision:
    student: UUID
    route: str
    session: UUID
    at: datetime
    action: str
    triggers: list[dict[str, Any]]


@dataclass(frozen=True)
class Activity:
    student: UUID
    route: str
    session: UUID
    at: datetime
    kind: str
    concept: UUID | None = None
    response: str | None = None


@dataclass(frozen=True)
class Scaffold:
    student: UUID
    route: str
    concept: UUID
    at: datetime
    before: str
    after: str


@dataclass(frozen=True)
class Change:
    student: UUID
    route: str
    accommodation: str
    action: str
    at: datetime
    lessons: int | None = None
    prior_action: str | None = None
    prior_at: datetime | None = None


@dataclass(frozen=True)
class Active:
    student: UUID
    route: str
    accommodation: str
    at: datetime
    ambiguous: bool = False


@dataclass(frozen=True)
class ProfileChange:
    student: UUID
    route: str
    at: datetime
    event_count: int


@dataclass(frozen=True)
class FollowUp:
    student: UUID
    route: str
    concept: UUID
    at: datetime
    before: str | None
    after: str
    level: str | None = None


@dataclass(frozen=True)
class Affect:
    student: UUID
    route: str
    session: UUID
    at: datetime
    state: str
    source: str
    concept: UUID | None
    action: str | None


def _uuid(value: object) -> UUID | None:
    try:
        return UUID(str(value)) if value else None
    except (ValueError, TypeError):
        return None


def _small(buckets: dict[str, list[UUID]]) -> bool:
    return any(0 < len(set(people)) < REPORTING_FLOOR for people in buckets.values())


def _metrics(
    buckets: dict[str, list[UUID]], names: tuple[str, ...], population: set[UUID]
) -> dict[str, Any]:
    suppressed = bool(population) and (len(population) < REPORTING_FLOOR or _small(buckets))
    return {
        "status": "suppressed" if suppressed else "observed" if population else "no_evidence",
        "suppressed": suppressed,
        **{
            key: None if suppressed or not population else len(buckets.get(key, []))
            for key in names
        },
    }


_Index = dict[tuple[Any, ...], tuple[list[datetime], list[Any]]]


def _index(rows: list[Any], fields: tuple[str, ...]) -> _Index:
    groups: dict[tuple[Any, ...], list[Any]] = defaultdict(list)
    for row in rows:
        groups[tuple(getattr(row, field) for field in fields)].append(row)
    result = {}
    for key, entries in groups.items():
        entries.sort(key=lambda row: row.at)
        result[key] = ([row.at for row in entries], entries)
    return result


def _next(index: _Index, key: tuple[Any, ...], at: datetime, deadline: datetime) -> Any:
    times, rows = index.get(key, ([], []))
    position = bisect_right(times, at)
    return rows[position] if position < len(rows) and rows[position].at < deadline else None


def _previous(index: _Index, key: tuple[Any, ...], at: datetime) -> Any:
    times, rows = index.get(key, ([], []))
    position = bisect_left(times, at) - 1
    return rows[position] if position >= 0 else None


def _next_followup(
    student: UUID,
    route: str,
    concept: UUID | None,
    at: datetime,
    index: _Index,
    until: datetime,
) -> FollowUp | None:
    if concept is None:
        return None
    result: FollowUp | None = _next(
        index, (student, route, concept), at, min(until, at + timedelta(days=FOLLOW_UP_DAYS))
    )
    return result


def _affect_observations(decisions: list[Decision], activities: list[Activity]) -> list[Affect]:
    observations = []
    for decision in decisions:
        markers: dict[str, set[UUID]] = defaultdict(set)
        states: set[str] = set()
        for trigger in decision.triggers:
            if not isinstance(trigger, dict) or trigger.get("category") not in {
                "affect",
                "affective",
                "emotion",
                "emotional_state",
            }:
                continue
            state = STATE_MARKERS.get(str(trigger.get("name", "")))
            if state:
                states.add(state)
                concept = _uuid(trigger.get("conceptId"))
                if concept:
                    markers[state].add(concept)
        for state in states:
            concepts = markers[state]
            observations.append(
                Affect(
                    decision.student,
                    decision.route,
                    decision.session,
                    decision.at,
                    state,
                    "engine",
                    next(iter(concepts)) if len(concepts) == 1 else None,
                    decision.action,
                )
            )
    for activity in activities:
        state = STATE_MARKERS.get(activity.response or "")
        if activity.kind == "feeling_checkin" and state:
            observations.append(
                Affect(
                    activity.student,
                    activity.route,
                    activity.session,
                    activity.at,
                    state,
                    "learner_report",
                    activity.concept,
                    None,
                )
            )
    return observations


def _affect_report(
    observations: list[Affect],
    decisions: list[Decision],
    activities: list[Activity],
    scaffolds: list[Scaffold],
    followups: list[FollowUp],
    until: datetime,
) -> dict[str, Any]:
    followup_index = _index(followups, ("student", "route", "concept"))
    decision_index = _index(decisions, ("student", "route", "session"))
    accepted_index = _index(
        [row for row in activities if row.kind == "step_up_accepted"],
        ("student", "route", "session", "concept"),
    )
    engagement_index = _index(
        [
            row
            for row in activities
            if row.kind
            in {
                "comprehension_response",
                "calculation_step_response",
                "reading_chunk_viewed",
                "module_boundary_reached",
            }
        ],
        ("student", "route", "session", "concept"),
    )
    fading_index = _index(
        [row for row in scaffolds if INTENSITY.get(row.after, -1) > INTENSITY.get(row.before, 100)],
        ("student", "route", "concept"),
    )
    rows = []
    for state, label in STATES.items():
        selected = [row for row in observations if row.state == state]
        buckets: dict[str, list[UUID]] = defaultdict(list)
        actions: dict[str, list[UUID]] = defaultdict(list)
        for row in selected:
            buckets["decisions" if row.source == "engine" else "learnerReports"].append(row.student)
            if row.concept:
                buckets["withConcept"].append(row.student)
                followup = _next_followup(
                    row.student, row.route, row.concept, row.at, followup_index, until
                )
                if followup:
                    buckets["subsequentEvidence"].append(row.student)
                    if followup.before != "reached" and followup.after == "reached":
                        buckets["newlyReachedAfter"].append(row.student)
                elif row.at + timedelta(days=FOLLOW_UP_DAYS) > until:
                    buckets["followUpPending"].append(row.student)
                else:
                    buckets["noSubsequentEvidence"].append(row.student)
            else:
                buckets["withoutConcept"].append(row.student)
            action = row.action
            if action is None:
                later = _next(
                    decision_index,
                    (row.student, row.route, row.session),
                    row.at,
                    min(until, row.at + timedelta(minutes=RESPONSE_MINUTES)),
                )
                action = later.action if later else None
            if action:
                buckets["responseObserved"].append(row.student)
                actions[action if action in ACTIONS else "other"].append(row.student)
            else:
                buckets["withoutResponseEvidence"].append(row.student)
            if state != "boredom":
                continue
            accepted = (
                _next(
                    accepted_index,
                    (row.student, row.route, row.session, row.concept),
                    row.at,
                    min(until, row.at + timedelta(minutes=RESPONSE_MINUTES)),
                )
                if row.concept
                else None
            )
            if accepted:
                buckets["harderWork"].append(row.student)
                if _next(
                    engagement_index,
                    (row.student, row.route, row.session, row.concept),
                    accepted.at,
                    until,
                ):
                    buckets["continuedEngagement"].append(row.student)
            if row.concept and _next(
                fading_index,
                (row.student, row.route, row.concept),
                row.at,
                min(until, row.at + timedelta(days=FOLLOW_UP_DAYS)),
            ):
                buckets["sameConceptFadingLater"].append(row.student)
        names = (
            "decisions",
            "learnerReports",
            "withConcept",
            "withoutConcept",
            "responseObserved",
            "withoutResponseEvidence",
            "subsequentEvidence",
            "newlyReachedAfter",
            "followUpPending",
            "noSubsequentEvidence",
        )
        privacy = {**buckets, **{f"action:{key}": value for key, value in actions.items()}}
        metrics = _metrics(privacy, names, {row.student for row in selected})
        hidden = metrics["suppressed"] or not selected
        if not hidden and not any(row.concept for row in selected):
            for key in (
                "subsequentEvidence",
                "newlyReachedAfter",
                "followUpPending",
                "noSubsequentEvidence",
            ):
                metrics[key] = None
        if not any(row.source == "engine" for row in selected):
            metrics["decisions"] = None
        if not any(row.source == "learner_report" for row in selected):
            metrics["learnerReports"] = None
        rows.append(
            {
                "state": state,
                "label": label,
                **metrics,
                "actions": {
                    key: None if hidden else len(actions[key])
                    for key in sorted(ACTIONS | {"other"})
                },
                "boredomResponse": {
                    "scaffoldWithdrawal": None,
                    "bothObserved": None,
                    **{
                        key: None if hidden or state != "boredom" else len(buckets[key])
                        for key in ("harderWork", "continuedEngagement", "sameConceptFadingLater")
                    },
                    "basis": "same-session accepted harder work; scaffold logs lack a session link",
                },
            }
        )
    suppressed = any(row["suppressed"] for row in rows)
    if suppressed:
        for result_row in rows:
            if result_row["status"] != "no_evidence":
                result_row.update(status="suppressed", suppressed=True)
                for key in names:
                    result_row[key] = None
                result_row["actions"] = dict.fromkeys(result_row["actions"])
                result_row["boredomResponse"].update(
                    dict.fromkeys(("harderWork", "continuedEngagement", "sameConceptFadingLater"))
                )
    return {
        "status": "suppressed"
        if suppressed
        else "recorded_evidence_only"
        if any(row["status"] == "observed" for row in rows)
        else "no_evidence",
        "suppressed": suppressed,
        "states": rows,
    }


def _scaffold_report(
    logs: list[Scaffold], followups: list[FollowUp], until: datetime
) -> dict[str, Any]:
    buckets: dict[str, list[UUID]] = defaultdict(list)
    next_index = _index(followups, ("student", "route", "concept"))
    level_index = _index(followups, ("student", "route", "concept", "level"))
    for log in logs:
        buckets["observedProblems"].append(log.student)
        before, after = INTENSITY.get(log.before), INTENSITY.get(log.after)
        if before is None or after is None:
            buckets["unknownIntensity"].append(log.student)
        elif after < before:
            buckets["increasedSupport"].append(log.student)
        elif after == before:
            buckets["unchangedSupport"].append(log.student)
        else:
            buckets["fadingEvents"].append(log.student)
            followup = _next_followup(
                log.student, log.route, log.concept, log.at, next_index, until
            )
            if followup:
                buckets["followUpObserved"].append(log.student)
                if followup.after == "reached":
                    buckets["reachedAtNextObservedCheck"].append(log.student)
                if followup.level:
                    baseline = _previous(
                        level_index, (log.student, log.route, log.concept, followup.level), log.at
                    )
                else:
                    baseline = None
                if baseline is not None and baseline.after == "reached":
                    buckets["priorReachedBaselineObserved"].append(log.student)
                    key = (
                        "previouslyReachedLevelHeldAfterFading"
                        if followup.after == "reached"
                        else "previouslyReachedLevelNotHeld"
                    )
                    buckets[key].append(log.student)
                else:
                    buckets["priorReachedBaselineUnavailable"].append(log.student)
            elif log.at + timedelta(days=FOLLOW_UP_DAYS) > until:
                buckets["followUpPending"].append(log.student)
            else:
                buckets["noFollowUpObserved"].append(log.student)
    names = (
        "observedProblems",
        "fadingEvents",
        "increasedSupport",
        "unchangedSupport",
        "unknownIntensity",
        "followUpObserved",
        "reachedAtNextObservedCheck",
        "previouslyReachedLevelHeldAfterFading",
        "previouslyReachedLevelNotHeld",
        "priorReachedBaselineUnavailable",
        "priorReachedBaselineObserved",
        "followUpPending",
        "noFollowUpObserved",
    )
    metrics = _metrics(buckets, names, {row.student for row in logs})
    if not buckets["priorReachedBaselineObserved"]:
        metrics["previouslyReachedLevelHeldAfterFading"] = None
        metrics["previouslyReachedLevelNotHeld"] = None
    return {
        **metrics,
        "masteryHeldAfterFading": None,
        "basis": (
            "same-concept temporal association; held level requires a reached baseline "
            "before fading and later same-level evidence"
        ),
        "targetLevelLinked": False,
        "sessionLinked": False,
        "successRate": None,
    }


def _accommodation_report(
    changes: list[Change], active: list[Active], as_of: datetime, *, period_observed: bool = True
) -> dict[str, Any]:
    rows = []
    for accommodation in ACCOMMODATIONS:
        selected = [row for row in changes if row.accommodation == accommodation]
        current = [row for row in active if row.accommodation == accommodation]
        buckets: dict[str, list[UUID]] = defaultdict(list)
        durations, lesson_counts, active_durations = [], [], []
        for row in selected:
            buckets["added" if row.action == "added" else "removed"].append(row.student)
            if row.lessons is None:
                buckets["withoutLessonCount"].append(row.student)
            elif row.lessons >= MIN_CONFIRMING_LESSONS:
                buckets["withMultiLessonEvidence"].append(row.student)
                lesson_counts.append(row.lessons)
            else:
                buckets["belowCurrentLessonThreshold"].append(row.student)
                lesson_counts.append(row.lessons)
            if row.action == "removed":
                if row.prior_action == "added" and row.prior_at and row.prior_at < row.at:
                    durations.append((row.at - row.prior_at).total_seconds() / 86400)
                    buckets["completedDurationObserved"].append(row.student)
                else:
                    buckets["durationHistoryUnavailable"].append(row.student)
        for active_row in current:
            if active_row.ambiguous:
                buckets["currentStateUnknown"].append(active_row.student)
            else:
                buckets["activeNow"].append(active_row.student)
                active_durations.append((as_of - active_row.at).total_seconds() / 86400)
        names = (
            "added",
            "removed",
            "withMultiLessonEvidence",
            "withoutLessonCount",
            "belowCurrentLessonThreshold",
            "completedDurationObserved",
            "durationHistoryUnavailable",
            "activeNow",
            "currentStateUnknown",
        )
        population = {row.student for row in selected} | {row.student for row in current}
        metrics = _metrics(buckets, names, population)
        if not period_observed:
            for name in names:
                if name not in {"activeNow", "currentStateUnknown"}:
                    metrics[name] = None
        hidden = metrics["suppressed"] or not population
        rows.append(
            {
                "accommodation": accommodation,
                **metrics,
                "medianObservedLessons": None
                if hidden or not lesson_counts
                else median(lesson_counts),
                "medianCompletedDurationDays": None
                if hidden or not durations
                else median(durations),
                "medianActiveDurationDays": None
                if hidden or not active_durations
                else median(active_durations),
                "evidenceLinks": None,
            }
        )
    suppressed = any(row["suppressed"] for row in rows)
    if suppressed:
        for result_row in rows:
            if result_row["status"] != "no_evidence":
                result_row.update(status="suppressed", suppressed=True)
                for key in names:
                    result_row[key] = None
                for key in (
                    "medianObservedLessons",
                    "medianCompletedDurationDays",
                    "medianActiveDurationDays",
                ):
                    result_row[key] = None
    return {
        "status": "suppressed"
        if suppressed
        else "recorded_changes_and_current_state"
        if any(row["status"] == "observed" for row in rows)
        else "no_evidence",
        "suppressed": suppressed,
        "changes": rows,
        "currentAsOf": as_of.isoformat(),
        "minimumConfirmingLessons": MIN_CONFIRMING_LESSONS,
        "evidenceBasis": (
            "recorded summary lesson counts; exact supporting session IDs not retained"
        ),
    }


def assemble_report(
    decisions: list[Decision],
    activities: list[Activity],
    scaffolds: list[Scaffold],
    changes: list[Change],
    active: list[Active],
    profiles: list[ProfileChange],
    followups: list[FollowUp],
    *,
    since: datetime,
    until: datetime,
    as_of: datetime,
    route: str = "all",
) -> dict[str, Any]:
    decisions = sorted(decisions, key=lambda row: row.at)
    activities = sorted(activities, key=lambda row: row.at)
    followups = sorted(followups, key=lambda row: row.at)
    observed_until = min(until, as_of)
    observations = _affect_observations(decisions, activities)
    routes: list[dict[str, Any]] = []
    for selected in ROUTES:
        if route != "all" and route != selected:
            continue
        history = [row for row in profiles if row.route == selected]
        buckets: dict[str, list[UUID]] = defaultdict(list)
        for row in history:
            buckets["recordedChanges"].append(row.student)
            buckets[
                "withObservedEventCount" if row.event_count > 0 else "withoutObservedEventCount"
            ].append(row.student)
        routes.append(
            {
                "route": selected,
                "affect": _affect_report(
                    [row for row in observations if row.route == selected],
                    decisions,
                    activities,
                    scaffolds,
                    followups,
                    observed_until,
                ),
                "scaffolds": _scaffold_report(
                    [row for row in scaffolds if row.route == selected], followups, observed_until
                ),
                "accommodations": _accommodation_report(
                    [row for row in changes if row.route == selected],
                    [row for row in active if row.route == selected],
                    as_of,
                    period_observed=since < observed_until,
                ),
                "slowProfileHistory": {
                    **_metrics(
                        buckets,
                        ("recordedChanges", "withObservedEventCount", "withoutObservedEventCount"),
                        {row.student for row in history},
                    ),
                    "supportingSessionLinks": None,
                },
            }
        )
        if since >= observed_until:
            for section in ("affect", "scaffolds", "slowProfileHistory"):
                routes[-1][section]["status"] = "awaiting_period"
    return {
        "from": since.isoformat(),
        "until": until.isoformat(),
        "asOf": as_of.isoformat(),
        "reportingFloor": REPORTING_FLOOR,
        "followUpWindowDays": FOLLOW_UP_DAYS,
        "routes": routes,
        "coverage": {
            "periodStatus": "awaiting_period" if since >= observed_until else "observed_window",
            "cohortBasis": (
                "current membership for legacy histories; ledger route retained for follow-up"
            ),
            "namedAffectBasis": "explicit engine markers or exact learner check-in labels only",
            "responseBasis": "recorded decision or next same-session decision within ten minutes",
            "currentAccommodationBasis": (
                "latest unambiguous retained change, not recomputed inference"
            ),
            "sourceRowLimit": MAX_SOURCE_ROWS,
            "observedUntil": observed_until.isoformat(),
        },
        "limitations": [
            "Comprehension drops and under-challenge proxies are not renamed as detected affect.",
            "Learner reports and named engine evidence are separate; named capture is incomplete.",
            "Follow-up is same-learner/concept/route temporal association, not causal attribution.",
            "Scaffold logs lack session references and may reflect later supported-pass edits.",
            "Boredom's linked scaffold withdrawal and both-response completion remain unavailable.",
            "Accommodation summaries lack exact cross-session supporting evidence links.",
            "Completed durations need prior additions; ongoing durations describe current state.",
            "No route totals, identities, raw signals or mastery probabilities are exposed.",
        ],
    }


def _users(route: str, school_id: UUID | None, class_id: UUID | None) -> Any:
    label = case(
        (and_(User.account_type == "individual", User.school_id.is_(None)), "individual"),
        (and_(User.account_type == "school", User.school_id.is_not(None)), "school"),
        else_="unknown",
    ).label("route")
    statement = (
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
        statement = statement.where(label == route)
    if school_id is not None:
        statement = statement.where(User.school_id == school_id)
    if class_id is not None:
        statement = statement.where(
            User.id.in_(
                select(StudentClassEnrollment.student_id).where(
                    StudentClassEnrollment.class_id == class_id
                )
            )
        )
    return statement.subquery()


async def _rows(session: AsyncSession, statement: Select[Any]) -> list[dict[str, Any]]:
    rows = (await session.execute(statement.limit(MAX_SOURCE_ROWS + 1))).mappings().all()
    if len(rows) > MAX_SOURCE_ROWS:
        raise ValueError("report_row_limit_exceeded")
    return [dict(row) for row in rows]


async def build_affect_scaffold_report(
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
    users = _users(route, school_id, class_id)
    as_of = datetime.now(UTC)
    selected_until = until
    until = min(until, as_of)
    decisions = await _rows(
        session,
        select(
            users.c.student,
            users.c.route,
            AdaptationDecision.session_id.label("session"),
            AdaptationDecision.created_at.label("at"),
            AdaptationDecision.action,
            AdaptationDecision.trigger_signals.label("triggers"),
        )
        .join(users, users.c.student == AdaptationDecision.student_id)
        .where(
            AdaptationDecision.created_at >= since,
            AdaptationDecision.created_at < until,
        ),
    )
    activities = await _rows(
        session,
        select(
            users.c.student,
            users.c.route,
            SignalEvent.session_id.label("session"),
            SignalEvent.timestamp.label("at"),
            SignalEvent.event_type.label("kind"),
            SignalEvent.event_data["conceptId"].astext.label("concept"),
            SignalEvent.event_data["response"].astext.label("response"),
        )
        .join(users, users.c.student == SignalEvent.student_id)
        .where(
            SignalEvent.timestamp >= since,
            SignalEvent.timestamp < until,
            SignalEvent.event_type.in_(ACTIVITY_TYPES),
        ),
    )
    scaffolds = await _rows(
        session,
        select(
            users.c.student,
            users.c.route,
            ScaffoldProblemLog.concept_id.label("concept"),
            ScaffoldProblemLog.created_at.label("at"),
            ScaffoldProblemLog.scaffold_intensity.label("before"),
            ScaffoldProblemLog.next_scaffold_intensity.label("after"),
        )
        .join(users, users.c.student == ScaffoldProblemLog.student_id)
        .where(
            ScaffoldProblemLog.created_at >= since,
            ScaffoldProblemLog.created_at < until,
        ),
    )
    change = AccommodationChange
    history = (
        select(
            users.c.student,
            users.c.route,
            change.accommodation,
            change.action,
            change.occurred_at.label("at"),
            change.observed_over_lessons.label("lessons"),
            func.lag(change.action)
            .over(
                partition_by=(change.student_id, change.accommodation),
                order_by=(change.occurred_at, change.id),
            )
            .label("prior_action"),
            func.lag(change.occurred_at)
            .over(
                partition_by=(change.student_id, change.accommodation),
                order_by=(change.occurred_at, change.id),
            )
            .label("prior_at"),
        )
        .join(users, users.c.student == change.student_id)
        .where(change.occurred_at < until)
        .subquery()
    )
    changes = await _rows(session, select(history).where(history.c.at >= since))
    latest = (
        select(
            users.c.student,
            users.c.route,
            change.accommodation,
            change.action,
            change.occurred_at.label("at"),
            func.row_number()
            .over(
                partition_by=(change.student_id, change.accommodation),
                order_by=(change.occurred_at.desc(), change.id.desc()),
            )
            .label("position"),
            func.count()
            .over(partition_by=(change.student_id, change.accommodation, change.occurred_at))
            .label("same_time"),
        )
        .join(users, users.c.student == change.student_id)
        .where(change.occurred_at <= as_of)
        .subquery()
    )
    active = await _rows(
        session,
        select(latest).where(
            latest.c.position == 1, or_(latest.c.action == "added", latest.c.same_time > 1)
        ),
    )
    profiles = await _rows(
        session,
        select(
            users.c.student,
            users.c.route,
            LearnerProfileHistory.created_at.label("at"),
            LearnerProfileHistory.observed_event_count.label("event_count"),
        )
        .join(users, users.c.student == LearnerProfileHistory.learner_id)
        .where(
            LearnerProfileHistory.created_at >= since,
            LearnerProfileHistory.created_at < until,
        ),
    )
    evidence = MasteryTransitionEvidence
    followups = await _rows(
        session,
        select(
            users.c.student,
            evidence.route,
            evidence.concept_id.label("concept"),
            evidence.mastery_level.label("level"),
            evidence.occurred_at.label("at"),
            evidence.level_before["state"].astext.label("before"),
            evidence.level_after["state"].astext.label("after"),
        )
        .join(users, users.c.student == evidence.student_id)
        .where(
            evidence.occurred_at >= since,
            evidence.occurred_at < until,
            evidence.evidence_version == 1,
            evidence.level_status == "collected",
            evidence.synthetic.is_(False),
            evidence.level_after["state"].astext.in_(["reached", "working", "not"]),
        ),
    )
    prior = (
        select(
            users.c.student,
            evidence.route,
            evidence.concept_id.label("concept"),
            evidence.mastery_level.label("level"),
            evidence.occurred_at.label("at"),
            evidence.level_before["state"].astext.label("before"),
            evidence.level_after["state"].astext.label("after"),
            func.row_number()
            .over(
                partition_by=(
                    evidence.student_id,
                    evidence.route,
                    evidence.concept_id,
                    evidence.mastery_level,
                ),
                order_by=(evidence.occurred_at.desc(), evidence.id.desc()),
            )
            .label("position"),
        )
        .join(users, users.c.student == evidence.student_id)
        .where(
            evidence.occurred_at < since,
            evidence.occurred_at < until,
            evidence.evidence_version == 1,
            evidence.level_status == "collected",
            evidence.synthetic.is_(False),
            evidence.level_after["state"].astext.in_(["reached", "working", "not"]),
        )
        .subquery()
    )
    prior_rows = await _rows(session, select(prior).where(prior.c.position == 1))
    followups += [
        {key: value for key, value in row.items() if key != "position"} for row in prior_rows
    ]
    return assemble_report(
        [
            Decision(
                **{**row, "triggers": row["triggers"] if isinstance(row["triggers"], list) else []}
            )
            for row in decisions
        ],
        [
            Activity(**{**row, "kind": str(row["kind"]), "concept": _uuid(row["concept"])})
            for row in activities
        ],
        [
            Scaffold(**{**row, "before": str(row["before"]), "after": str(row["after"])})
            for row in scaffolds
        ],
        [
            Change(
                **{
                    **row,
                    "accommodation": str(row["accommodation"]),
                    "action": str(row["action"]),
                    "prior_action": str(row["prior_action"])
                    if row["prior_action"] is not None
                    else None,
                }
            )
            for row in changes
        ],
        [
            Active(
                row["student"],
                row["route"],
                str(row["accommodation"]),
                row["at"],
                row["same_time"] > 1,
            )
            for row in active
        ],
        [ProfileChange(**row) for row in profiles],
        [FollowUp(**row) for row in followups],
        since=since,
        until=selected_until,
        as_of=as_of,
        route=route,
    )
