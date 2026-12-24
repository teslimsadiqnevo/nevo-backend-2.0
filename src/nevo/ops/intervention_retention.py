"""Aggregate observations about interventions and later recall, never causal claims.

Legacy sources have no common intervention lifecycle ID. Counts remain recorded
signals/decisions and any follow-up is an explicitly temporal association on the
same learner and concept. Missing history is never reconstructed from current
state. No identities or raw questions/answers leave this module.
"""

from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import Select, case, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from nevo.db.models.account import School, StudentClassEnrollment, User
from nevo.db.models.ask_nevo import AskNevoInteraction
from nevo.db.models.mastery import StudentConceptScheduling
from nevo.db.models.mastery_evidence import MasteryTransitionEvidence
from nevo.db.models.review_evidence import ConceptReviewEvidence
from nevo.db.models.signal_event import AdaptationDecision, LessonSession, SignalEvent
from nevo.transformation_metrics.service import REPORTING_FLOOR

MAX_ROWS = 20_000
FOLLOW_UP_DAYS = 7
# Descriptive elapsed-delay bins, not a claim of an agreed review deadline.
RETURN_WINDOWS = {"week": (6, 9), "month": (27, 34)}
ROUTES = ("individual", "school", "unknown")
MECHANICS = {
    "reteach": "Re-teaching session snapshots",
    "picture": "Picture format signals",
    "listen": "Audio format signals",
    "try": "Interactive format signals",
    "simpler": "Simpler presentation signals",
    "stepwise": "Stepwise support decisions",
    "talk": "Guided talk-through signals",
    "simplify": "Simplify control and decisions",
    "expand": "Expand control and decisions",
    "slower": "Slower control and decisions",
    "format_learner": "Learner format switches",
    "format_engine": "Engine format suggestions",
    "harder_question": "Harder-question offers and responses",
    "ask_nevo": "Learner Ask Nevo interactions",
}
SIGNALS: dict[str, tuple[str, str]] = {
    "simplify_trigger": ("simplify", "taken"),
    "expand_trigger": ("expand", "taken"),
    "slower_trigger": ("slower", "taken"),
    "modality_suggestion_shown": ("format_engine", "offered"),
    "modality_suggestion_accepted": ("format_engine", "taken"),
    "modality_suggestion_declined": ("format_engine", "declined"),
    "modality_switch_outcome": ("format_engine", "feedback"),
    "modality_manual_switch": ("format_learner", "taken"),
    "step_up_offered": ("harder_question", "offered"),
    "step_up_accepted": ("harder_question", "taken"),
    "step_up_declined": ("harder_question", "declined"),
    "guided_question_shown": ("talk", "offered"),
    "guided_question_answered": ("talk", "taken"),
}
DECISIONS = {
    "simplify": "simplify",
    "expand": "expand",
    "slower": "slower",
    "rechunk": "stepwise",
    "calculation_scaffold": "stepwise",
    "show_socratic_panel": "talk",
    "offer_modality_shift": "format_engine",
    "modality_suggestion": "format_engine",
}
COUNTS = (
    "observedSignals",
    "offeredSignals",
    "takenSignals",
    "declinedSignals",
    "feedbackSignals",
    "completedSignals",
    "engineDecisions",
    "sessionSnapshots",
    "withoutConceptContext",
    "subsequentEvidenceAssociations",
    "newlyReachedAfter",
    "followUpPending",
    "noSubsequentEvidence",
)


@dataclass(frozen=True)
class Observation:
    student: UUID
    route: str
    mechanic: str
    stage: str
    at: datetime
    concept: UUID | None = None


@dataclass(frozen=True)
class FollowUp:
    student: UUID
    route: str
    concept: UUID
    at: datetime
    newly_reached: bool


@dataclass(frozen=True)
class Review:
    student: UUID
    route: str
    at: datetime
    prior_at: datetime | None
    outcome: str
    review_count: int | None
    applied: bool


@dataclass(frozen=True)
class Schedule:
    student: UUID
    route: str
    due: datetime


def _uuid(value: object) -> UUID | None:
    try:
        return UUID(str(value)) if value else None
    except (ValueError, TypeError, AttributeError):
        return None


def _time(value: object) -> datetime | None:
    try:
        result = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
        return result.astimezone(UTC) if result.tzinfo else None
    except (ValueError, TypeError):
        return None


def _sensitive(buckets: list[set[UUID]]) -> bool:
    """Suppress the whole partition, including totals, if a nonempty cell is small."""
    return any(0 < len(bucket) < REPORTING_FLOOR for bucket in buckets)


def _mechanic_report(
    key: str, observations: list[Observation], followups: list[FollowUp], until: datetime
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "key": key,
        "label": MECHANICS[key],
        "status": "no_evidence",
        "suppressed": False,
        **dict.fromkeys(COUNTS),
        "successRate": None,
        "limitations": [
            "No common lifecycle ID: stage counts cannot establish uptake or success rates.",
            "Recorded signals can include redelivery; they are not distinct interventions.",
            "Later evidence is a temporal association, not an attributed or causal effect.",
        ],
    }
    if not observations:
        return result
    buckets: dict[str, list[UUID]] = defaultdict(list)
    lookup: dict[tuple[UUID, UUID, str], list[FollowUp]] = defaultdict(list)
    for followup in followups:
        lookup[(followup.student, followup.concept, followup.route)].append(followup)
    times = {key: [row.at for row in rows] for key, rows in lookup.items()}
    for observation in observations:
        student = observation.student
        if observation.stage == "decision":
            buckets["engineDecisions"].append(student)
        elif observation.stage == "snapshot":
            buckets["sessionSnapshots"].append(student)
        else:
            buckets["observedSignals"].append(student)
            stage = {
                "offered": "offeredSignals",
                "taken": "takenSignals",
                "interaction": "takenSignals",
                "declined": "declinedSignals",
                "feedback": "feedbackSignals",
            }.get(observation.stage)
            if stage:
                buckets[stage].append(student)
        if observation.stage not in {"taken", "interaction"}:
            continue
        if observation.concept is None:
            buckets["withoutConceptContext"].append(student)
            continue
        match_key = (student, observation.concept, observation.route)
        rows = lookup.get(match_key, [])
        position = bisect_right(times.get(match_key, []), observation.at)
        deadline = min(until, observation.at + timedelta(days=FOLLOW_UP_DAYS))
        match = rows[position] if position < len(rows) else None
        if match is not None and match.at < deadline:
            buckets["subsequentEvidenceAssociations"].append(student)
            if match.newly_reached:
                buckets["newlyReachedAfter"].append(student)
        elif observation.at + timedelta(days=FOLLOW_UP_DAYS) > until:
            buckets["followUpPending"].append(student)
        else:
            buckets["noSubsequentEvidence"].append(student)
    population = {row.student for row in observations}
    if len(population) < REPORTING_FLOOR or _sensitive([set(v) for v in buckets.values()]):
        return {**result, "status": "suppressed", "suppressed": True}
    result.update(status="observed")
    for name in COUNTS:
        if name != "completedSignals":
            result[name] = len(buckets[name])
    # An absence of stage capture is not a measured zero or a lifecycle completion.
    if not any(row.stage == "offered" for row in observations):
        result["offeredSignals"] = None
    if not any(row.stage in {"taken", "interaction"} for row in observations):
        for name in (
            "takenSignals",
            "withoutConceptContext",
            "subsequentEvidenceAssociations",
            "newlyReachedAfter",
            "followUpPending",
            "noSubsequentEvidence",
        ):
            result[name] = None
    if result["withoutConceptContext"]:
        result["limitations"].append("Some taken signals lack an exact concept reference.")
    if key in {"picture", "listen", "try", "simpler"}:
        result["limitations"].append(
            "These signals do not establish that a switch followed a miss."
        )
    if key == "reteach":
        result["limitations"].append(
            "Mutable session snapshots are not a dated history of re-teach offers or completion."
        )
    return result


def _retention_report(
    reviews: list[Review], schedules: list[Schedule], as_of: datetime
) -> dict[str, Any]:
    names = (
        "initialEvidence",
        "returnsObserved",
        "historyUnavailable",
        "independentRecall",
        "supportedRecall",
        "notRecalled",
        "unknownOutcome",
    )
    buckets: dict[str, list[UUID]] = defaultdict(list)
    windows: dict[str, dict[str, list[UUID]]] = {name: defaultdict(list) for name in RETURN_WINDOWS}
    for review in reviews:
        if not review.applied:
            buckets["historyUnavailable"].append(review.student)
        elif review.prior_at is None:
            name = "initialEvidence" if review.review_count == 1 else "historyUnavailable"
            buckets[name].append(review.student)
        elif review.prior_at >= review.at:
            buckets["historyUnavailable"].append(review.student)
        else:
            buckets["returnsObserved"].append(review.student)
            outcome = {
                "first_time": "independentRecall",
                "after_hint": "supportedRecall",
                "second_attempt": "supportedRecall",
                "not_recalled": "notRecalled",
            }.get(review.outcome, "unknownOutcome")
            buckets[outcome].append(review.student)
            delay = (review.at - review.prior_at).total_seconds() / 86400
            for window, (minimum, maximum) in RETURN_WINDOWS.items():
                if minimum <= delay < maximum:
                    windows[window]["returnsObserved"].append(review.student)
                    windows[window][outcome].append(review.student)
    privacy_sets = [set(v) for v in buckets.values()]
    privacy_sets.extend(set(v) for bucket in windows.values() for v in bucket.values())
    suppressed = bool(reviews) and (
        len({row.student for row in reviews}) < REPORTING_FLOOR or _sensitive(privacy_sets)
    )
    result: dict[str, Any] = {
        "status": "suppressed" if suppressed else "observed" if reviews else "no_evidence",
        "suppressed": suppressed,
        **{name: None if suppressed or not reviews else len(buckets[name]) for name in names},
        "historicalScheduled": None,
        "historicalDue": None,
        "historicalMissed": None,
        "limitations": [
            "Only retained, applied review evidence can establish an observed return.",
            "Initial schedule evidence is not a spaced-return outcome.",
            "Supported recall includes hints and repeated attempts.",
            "Week/month bins describe delay since prior recorded review; no causal claim is made.",
            "Historical scheduled/due/missed opportunities need the missing lifecycle ledger.",
        ],
    }
    for window, (minimum, maximum) in RETURN_WINDOWS.items():
        result[f"{window}Returns"] = {
            "minimumDaysInclusive": minimum,
            "maximumDaysExclusive": maximum,
            **{
                name: None if suppressed or not reviews else len(windows[window][name])
                for name in names
                if name not in {"initialEvidence", "historyUnavailable"}
            },
        }
    schedule_sets = {
        "scheduled": {row.student for row in schedules},
        "due": {row.student for row in schedules if row.due <= as_of},
        "notDue": {row.student for row in schedules if row.due > as_of},
    }
    hide_schedule = bool(schedules) and _sensitive(list(schedule_sets.values()))
    result["currentSchedule"] = {
        "asOf": as_of.isoformat(),
        "status": "suppressed" if hide_schedule else "observed" if schedules else "no_evidence",
        "basis": "Current schedule state, independent of the selected historical reporting period.",
        "scheduled": None if hide_schedule or not schedules else len(schedules),
        "due": None
        if hide_schedule or not schedules
        else sum(row.due <= as_of for row in schedules),
        "notDue": None
        if hide_schedule or not schedules
        else sum(row.due > as_of for row in schedules),
    }
    return result


def _interventions_report(
    observations: list[Observation], followups: list[FollowUp], until: datetime
) -> dict[str, Any]:
    mechanics = [
        _mechanic_report(
            key, [row for row in observations if row.mechanic == key], followups, until
        )
        for key in MECHANICS
    ]
    suppressed = any(row["suppressed"] for row in mechanics)
    if suppressed:
        # Destination rows overlap the engine/manual format totals, and the
        # simpler presentation row overlaps the Simplify control row. Hide
        # the entire intervention family so another row cannot reveal a
        # withheld complementary count through subtraction.
        for row in mechanics:
            if row["status"] != "no_evidence":
                row.update(status="suppressed", suppressed=True)
                row.update(dict.fromkeys(COUNTS))
    return {
        "status": "suppressed" if suppressed else "observed_signals_only",
        "suppressed": suppressed,
        "mechanics": mechanics,
    }


def _assemble_report(
    observations: list[Observation],
    followups: list[FollowUp],
    reviews: list[Review],
    schedules: list[Schedule],
    *,
    since: datetime,
    until: datetime,
    as_of: datetime,
    route: str,
) -> dict[str, Any]:
    followups = sorted(followups, key=lambda row: row.at)
    return {
        "from": since.isoformat(),
        "until": until.isoformat(),
        "asOf": as_of.isoformat(),
        "reportingFloor": REPORTING_FLOOR,
        "followUpWindowDays": FOLLOW_UP_DAYS,
        "cohortBasis": (
            "Current membership for legacy signals/reviews; no historical cohort inferred."
        ),
        "routes": [
            {
                "route": selected,
                "interventions": _interventions_report(
                    [row for row in observations if row.route == selected], followups, until
                ),
                "retention": _retention_report(
                    [row for row in reviews if row.route == selected],
                    [row for row in schedules if row.route == selected],
                    as_of,
                ),
            }
            for selected in ROUTES
            if route == "all" or route == selected
        ],
        "limitations": [
            "Route buckets have no combined total to reveal a suppressed complementary route.",
            "No learner identities, raw prompts, answers or mastery probabilities are exposed.",
            "Intervention lifecycle capture and historical review opportunities remain incomplete.",
        ],
    }


def _scope(route: str, school_id: UUID | None, class_id: UUID | None) -> Any:
    label = case(
        (User.account_type == "individual", "individual"),
        (User.account_type == "school", "school"),
        else_="unknown",
    ).label("route")
    statement = (
        select(User.id.label("student"), label)
        .outerjoin(School, School.id == User.school_id)
        .where(
            User.role == "student",
            User.synthetic.is_(False),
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
    rows = (await session.execute(statement.limit(MAX_ROWS + 1))).mappings().all()
    if len(rows) > MAX_ROWS:
        raise ValueError("report_row_limit_exceeded")
    return [dict(row) for row in rows]


async def build_intervention_retention_report(
    session: AsyncSession,
    *,
    since: datetime,
    until: datetime,
    route: str = "all",
    school_id: UUID | None = None,
    class_id: UUID | None = None,
) -> dict[str, Any]:
    """Read bounded evidence; callers retain ops authorization and period validation."""
    if route not in {"all", *ROUTES}:
        raise ValueError("invalid_report_route")
    if since.tzinfo is None or until.tzinfo is None or since >= until:
        raise ValueError("invalid_report_period")
    users = _scope(route, school_id, class_id)
    observations: list[Observation] = []
    signal_rows = await _rows(
        session,
        select(
            users.c.student,
            users.c.route,
            SignalEvent.event_type.label("kind"),
            SignalEvent.timestamp.label("at"),
            SignalEvent.event_data["conceptId"].astext.label("concept"),
            SignalEvent.event_data["to"].astext.label("destination"),
            SignalEvent.event_data["modality"].astext.label("modality"),
        )
        .join(users, users.c.student == SignalEvent.student_id)
        .where(
            SignalEvent.timestamp >= since,
            SignalEvent.timestamp < until,
            SignalEvent.event_type.in_(list(SIGNALS)),
        )
        .order_by(SignalEvent.timestamp, SignalEvent.id),
    )
    for row in signal_rows:
        mechanic, stage = SIGNALS[str(row["kind"])]
        entry = Observation(
            row["student"], row["route"], mechanic, stage, row["at"], _uuid(row["concept"])
        )
        observations.append(entry)
        alternative = {"visual": "picture", "audio": "listen", "interactive": "try"}.get(
            row["destination"] or row["modality"]
        )
        if mechanic in {"format_engine", "format_learner"} and alternative:
            observations.append(
                Observation(entry.student, entry.route, alternative, stage, entry.at, entry.concept)
            )
        if mechanic == "simplify":
            observations.append(
                Observation(entry.student, entry.route, "simpler", stage, entry.at, entry.concept)
            )
    decisions = await _rows(
        session,
        select(
            users.c.student,
            users.c.route,
            AdaptationDecision.action,
            AdaptationDecision.created_at.label("at"),
        )
        .join(users, users.c.student == AdaptationDecision.student_id)
        .where(
            AdaptationDecision.created_at >= since,
            AdaptationDecision.created_at < until,
            AdaptationDecision.action.in_(list(DECISIONS)),
        )
        .order_by(AdaptationDecision.created_at, AdaptationDecision.id),
    )
    observations.extend(
        Observation(row["student"], row["route"], DECISIONS[row["action"]], "decision", row["at"])
        for row in decisions
    )
    sessions = await _rows(
        session,
        select(
            users.c.student,
            users.c.route,
            LessonSession.started_at.label("at"),
            LessonSession.delivery_state["reteaching"].label("reteaching"),
        )
        .join(users, users.c.student == LessonSession.student_id)
        .where(LessonSession.started_at >= since, LessonSession.started_at < until)
        .order_by(LessonSession.started_at, LessonSession.id),
    )
    observations.extend(
        Observation(row["student"], row["route"], "reteach", "snapshot", row["at"])
        for row in sessions
        if isinstance(row["reteaching"], dict) and row["reteaching"]
    )
    asks = await _rows(
        session,
        select(users.c.student, users.c.route, AskNevoInteraction.created_at.label("at"))
        .join(users, users.c.student == AskNevoInteraction.actor_user_id)
        .where(
            AskNevoInteraction.created_at >= since,
            AskNevoInteraction.created_at < until,
            AskNevoInteraction.role == "student",
        )
        .order_by(AskNevoInteraction.created_at, AskNevoInteraction.id),
    )
    # Ask Nevo's accepted context has lesson/segment references, not an exact
    # concept. Do not retroactively guess one from mutable lesson content.
    observations.extend(
        Observation(row["student"], row["route"], "ask_nevo", "interaction", row["at"])
        for row in asks
    )
    ledger = await _rows(
        session,
        select(
            users.c.student,
            MasteryTransitionEvidence.route,
            MasteryTransitionEvidence.concept_id.label("concept"),
            MasteryTransitionEvidence.occurred_at.label("at"),
            MasteryTransitionEvidence.level_before["state"].astext.label("before"),
            MasteryTransitionEvidence.level_after["state"].astext.label("after"),
        )
        .join(users, users.c.student == MasteryTransitionEvidence.student_id)
        .where(
            MasteryTransitionEvidence.occurred_at >= since,
            MasteryTransitionEvidence.occurred_at < until,
            MasteryTransitionEvidence.evidence_version == 1,
            MasteryTransitionEvidence.level_status == "collected",
            MasteryTransitionEvidence.level_after["state"].astext.in_(
                ["reached", "working", "not"]
            ),
            MasteryTransitionEvidence.synthetic.is_(False),
        )
        .order_by(MasteryTransitionEvidence.occurred_at, MasteryTransitionEvidence.id),
    )
    followups = [
        FollowUp(
            row["student"],
            row["route"],
            row["concept"],
            row["at"],
            row["after"] == "reached" and row["before"] != "reached",
        )
        for row in ledger
    ]
    prior = aliased(ConceptReviewEvidence)
    prior_snapshot = (
        select(prior.schedule_snapshot["lastReview"].astext)
        .where(
            prior.student_id == ConceptReviewEvidence.student_id,
            prior.concept_id == ConceptReviewEvidence.concept_id,
            prior.recorded_at < ConceptReviewEvidence.recorded_at,
            prior.schedule_snapshot["applied"].astext == "true",
        )
        .order_by(prior.recorded_at.desc(), prior.id.desc())
        .limit(1)
        .correlate(ConceptReviewEvidence)
        .scalar_subquery()
    )
    review_rows = await _rows(
        session,
        select(
            users.c.student,
            users.c.route,
            ConceptReviewEvidence.outcome,
            ConceptReviewEvidence.recorded_at.label("recorded_at"),
            ConceptReviewEvidence.schedule_snapshot["lastReview"].astext.label("at"),
            ConceptReviewEvidence.schedule_snapshot["reviewCount"].label("review_count"),
            ConceptReviewEvidence.schedule_snapshot["applied"].label("applied"),
            prior_snapshot.label("prior_at"),
        )
        .join(users, users.c.student == ConceptReviewEvidence.student_id)
        .where(
            ConceptReviewEvidence.recorded_at >= since,
            ConceptReviewEvidence.recorded_at < until,
        )
        .order_by(ConceptReviewEvidence.recorded_at, ConceptReviewEvidence.id),
    )
    reviews = [
        Review(
            row["student"],
            row["route"],
            _time(row["at"]) or row["recorded_at"],
            _time(row["prior_at"]),
            row["outcome"],
            row["review_count"] if type(row["review_count"]) is int else None,
            row["applied"] is True and _time(row["at"]) is not None,
        )
        for row in review_rows
    ]
    schedule_rows = await _rows(
        session,
        select(
            users.c.student, users.c.route, StudentConceptScheduling.next_review_due.label("due")
        )
        .join(users, users.c.student == StudentConceptScheduling.student_id)
        .order_by(StudentConceptScheduling.next_review_due, StudentConceptScheduling.id),
    )
    return _assemble_report(
        observations,
        followups,
        reviews,
        [Schedule(row["student"], row["route"], row["due"]) for row in schedule_rows],
        since=since,
        until=until,
        as_of=datetime.now(UTC),
        route=route,
    )
