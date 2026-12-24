"""Calibration and reading evidence, with separate current and historical boundaries.

Prediction outcomes match the individual calibration contract, bounded as of
the report end. Reading support is an engine inference, never a diagnosis.
"""

from bisect import bisect_right
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from statistics import mean
from typing import Any, cast
from uuid import UUID

from sqlalchemy import Text, and_, case, exists, func, select
from sqlalchemy import cast as sql_cast
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.db.models.account import School, StudentClassEnrollment, User
from nevo.db.models.frontend_support import Concept
from nevo.db.models.mastery import StudentConceptMastery
from nevo.db.models.mastery_evidence import MasteryTransitionEvidence
from nevo.db.models.me import MeCheckPrediction
from nevo.db.models.product import LessonQuestionAttempt
from nevo.domain.mastery.vocabulary import FailureAttribution
from nevo.mastery.read import UNSTATED_DENSITY, reading_state
from nevo.me.calibration import LEVELS, Gap, Level, gap_between
from nevo.transformation_metrics.service import REPORTING_FLOOR

MAX_SOURCE_ROWS = 20_000
ROUTES = ("individual", "school", "unknown")
GAPS = ("matched", "over_by_one", "over_by_two", "over_by_three", "under_by_one", "under_by_two")
GAP_SIZE = {
    "matched": 0,
    "over_by_one": 1,
    "over_by_two": 2,
    "over_by_three": 3,
    "under_by_one": 1,
    "under_by_two": 2,
}
READING_STATES = ("at", "support", "none", "no_evidence")


def _route(account: Any, school: Any) -> Any:
    return case(
        (and_(account == "individual", school.is_(None)), "individual"),
        (and_(account == "school", school.is_not(None)), "school"),
        else_="unknown",
    )


def _scope(
    route: str, school_id: UUID | None, class_id: UUID | None, *, history: bool = False
) -> list[Any]:
    event = MasteryTransitionEvidence
    school = event.school_id if history else User.school_id
    account = event.route if history else User.account_type
    conditions = [
        User.role == "student",
        User.synthetic.is_(False),
        User.retention_purged_at.is_(None),
        ~exists().where(School.id == User.school_id, School.synthetic.is_(True)),
    ]
    if history:
        conditions += [
            event.synthetic.is_(False),
            ~exists().where(School.id == event.school_id, School.synthetic.is_(True)),
        ]
    if route != "all":
        conditions.append(_route(account, school) == route)
    if school_id is not None:
        conditions.append(school == school_id)
    if class_id is not None:
        conditions.append(
            event.class_ids.contains([str(class_id)])
            if history
            else exists().where(
                StudentClassEnrollment.student_id == User.id,
                StudentClassEnrollment.class_id == class_id,
            )
        )
    return conditions


def _sensitive(groups: list[set[Any]]) -> bool:
    return any(0 < len(group) < REPORTING_FLOOR for group in groups)


def _outcomes(
    predictions: list[dict[str, Any]], attempts: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    by_lesson: dict[tuple[Any, Any], list[dict[str, Any]]] = defaultdict(list)
    attempts_by_lesson: dict[tuple[Any, Any], list[dict[str, Any]]] = defaultdict(list)
    for attempt in attempts:
        attempts_by_lesson[attempt["student_id"], attempt["lesson_id"]].append(attempt)
    for prediction in predictions:
        by_lesson[prediction["student_id"], prediction["lesson_id"]].append(prediction)
    result = []
    for (student, lesson), records in by_lesson.items():
        ordered = sorted(records, key=lambda row: (row["predicted_at"], str(row["id"])))
        times = [row["predicted_at"] for row in ordered]
        duplicates = Counter(times)
        interval_attempts: dict[int, list[dict[str, Any]]] = defaultdict(list)
        for attempt in attempts_by_lesson[student, lesson]:
            index = bisect_right(times, attempt["submitted_at"]) - 1
            if index >= 0:
                interval_attempts[index].append(attempt)
        for index, prediction in enumerate(ordered):
            expected = prediction["predicted_level"]
            ambiguous = duplicates[prediction["predicted_at"]] > 1 or expected not in LEVELS
            answers = [row for row in interval_attempts[index] if row["level"] in LEVELS]
            pending = bool(answers) and any(row["correct"] is None for row in answers)
            reached = [LEVELS.index(row["level"]) for row in answers if row["correct"]]
            gap: Gap | None = None
            if not ambiguous and answers and not pending:
                level = cast(Level, expected)
                gap = (
                    gap_between(level, LEVELS[max(reached)])
                    if reached
                    else ("over_by_one", "over_by_two", "over_by_three")[LEVELS.index(level)]
                )
            result.append(
                {
                    "student_id": student,
                    "at": prediction["predicted_at"],
                    "route": prediction["route"],
                    "ambiguous": ambiguous,
                    "answered": bool(answers) and not ambiguous and not pending,
                    "pending": pending and not ambiguous,
                    "gap": gap,
                }
            )
    return result


def _calibration_part(rows: list[dict[str, Any]]) -> tuple[dict[str, Any], list[set[Any]]]:
    groups: dict[str, list[dict[str, Any]]] = {
        key: [] for key in (*GAPS, "unanswered", "ambiguous", "pending")
    }
    for row in rows:
        key = (
            "ambiguous"
            if row["ambiguous"]
            else "pending"
            if row["pending"]
            else row["gap"] or "unanswered"
        )
        groups[key].append(row)
    answered = [row for row in rows if row["answered"]]
    sets = [{row["student_id"] for row in rows}]
    sets += [{row["student_id"] for row in values} for values in groups.values()]
    result: dict[str, Any] = {
        "status": "observed" if rows else "no_evidence",
        "suppressed": False,
        "predictions": len(rows) if rows else None,
        "answeredPredictions": len(answered) if rows else None,
        "unansweredPredictions": len(groups["unanswered"]) if rows else None,
        "ambiguousPredictions": len(groups["ambiguous"]) if rows else None,
        "pendingPredictions": len(groups["pending"]) if rows else None,
        "gaps": {key: len(groups[key]) for key in GAPS} if rows else None,
        "meanAbsoluteGap": mean(GAP_SIZE[row["gap"]] for row in answered) if answered else None,
    }
    return result, sets


def _calibration(
    rows: list[dict[str, Any]], since: datetime, until: datetime, route: str
) -> dict[str, Any]:
    if route != "individual":
        return {
            "status": "unavailable",
            "suppressed": False,
            "predictions": None,
            "answeredPredictions": None,
            "unansweredPredictions": None,
            "ambiguousPredictions": None,
            "pendingPredictions": None,
            "gaps": None,
            "meanAbsoluteGap": None,
            "trends": [],
            "pairedTrend": None,
            "reason": "No school/unknown-route prediction capture exists in this source.",
        }
    result, sets = _calibration_part(rows)
    trends = []
    at = since
    while at < until:
        end = min(at + timedelta(days=7), until)
        part, groups = _calibration_part([row for row in rows if at <= row["at"] < end])
        sets += groups
        trends.append({"from": at.isoformat(), "until": end.isoformat(), **part})
        at = end
    middle = since + (until - since) / 2
    early: dict[Any, list[int]] = defaultdict(list)
    late: dict[Any, list[int]] = defaultdict(list)
    for row in rows:
        if row["answered"]:
            target = early if row["at"] < middle else late
            target[row["student_id"]].append(GAP_SIZE[row["gap"]])
    paired = set(early) & set(late)
    directions: dict[str, set[Any]] = {
        key: set() for key in ("gapNarrowed", "gapWidened", "unchanged")
    }
    for student in paired:
        difference = mean(late[student]) - mean(early[student])
        key = "gapNarrowed" if difference < 0 else "gapWidened" if difference > 0 else "unchanged"
        directions[key].add(student)
    sets += [paired, *directions.values()]
    pair: dict[str, Any] = {
        "status": "observed" if paired else "no_paired_evidence",
        "pairedLearners": len(paired) if paired else None,
        **{key: len(group) if paired else None for key, group in directions.items()},
        "basis": "Same learners with answers in both observed halves; "
        "per-learner mean absolute gap.",
    }
    if _sensitive(sets):
        result = {key: None for key in result if key not in {"status", "suppressed"}}
        result.update(status="suppressed", suppressed=True)
        trends = [
            {
                "from": item["from"],
                "until": item["until"],
                "status": "suppressed",
                "suppressed": True,
                "predictions": None,
                "answeredPredictions": None,
                "unansweredPredictions": None,
                "ambiguousPredictions": None,
                "pendingPredictions": None,
                "gaps": None,
                "meanAbsoluteGap": None,
            }
            for item in trends
        ]
        pair = {
            "status": "suppressed",
            "pairedLearners": None,
            "gapNarrowed": None,
            "gapWidened": None,
            "unchanged": None,
        }
    return {
        **result,
        "trends": trends,
        "pairedTrend": pair,
        "basis": "Predictions in period; attempts stop at next prediction/report end. "
        "This is check performance, not sustained mastery.",
    }


def _current_reading(rows: list[dict[str, Any]]) -> dict[str, Any]:
    states: dict[str, list[Any]] = {key: [] for key in READING_STATES}
    attributions: dict[str, list[Any]] = {key.value: [] for key in FailureAttribution}
    for item in rows:
        attribution = FailureAttribution(item["attribution"])
        record = StudentConceptMastery(
            practice_count=item["practice_count"],
            mastery_probability_reading=item["reading"],
            last_failure_attribution=attribution,
        )
        state = reading_state(record, max_text_density=item["max_density"]) or "no_evidence"
        states[state].append(item["student_id"])
        attributions[attribution.value].append(item["student_id"])
    hidden = _sensitive([set(values) for values in (*states.values(), *attributions.values())])
    return {
        "status": "suppressed" if hidden else "observed" if rows else "no_evidence",
        "suppressed": hidden,
        "learnerConcepts": None if hidden or not rows else len(rows),
        "states": {key: len(values) for key, values in states.items()}
        if rows and not hidden
        else None,
        "lastAttribution": {key: len(values) for key, values in attributions.items()}
        if rows and not hidden
        else None,
        "basis": "Current retained concept rows and maximum recorded text density; "
        "not the selected end-date snapshot.",
    }


def _numeric(snapshot: Any) -> bool:
    return (
        isinstance(snapshot, dict)
        and all(
            type(snapshot.get(key)) in {int, float} and 0 <= snapshot[key] <= 1
            for key in ("readingProbability", "conceptProbability")
        )
        and type(snapshot.get("practiceCount")) is int
        and snapshot["practiceCount"] >= 0
    )


def _reading_changes(rows: list[dict[str, Any]]) -> dict[str, Any]:
    names = (
        "comparableUpdates",
        "baselineUnavailableUpdates",
        "unsupportedVersionUpdates",
        "incomparableVersionUpdates",
        "invalidSnapshotUpdates",
        "readingEstimateIncreased",
        "readingEstimateDecreased",
        "readingEstimateUnchanged",
        "conceptEstimateIncreased",
        "conceptEstimateDecreased",
        "conceptEstimateUnchanged",
    )
    buckets: dict[str, list[Any]] = {key: [] for key in names}
    for row in rows:
        before, after = row["before"], row["after"]
        student = row["student_id"]
        if row["version"] != 1:
            buckets["unsupportedVersionUpdates"].append(student)
        elif not _numeric(before) or not _numeric(after):
            buckets["invalidSnapshotUpdates"].append(student)
        elif not before.get("modelVersion") or before.get("modelVersion") != after.get(
            "modelVersion"
        ):
            buckets["incomparableVersionUpdates"].append(student)
        elif (
            row["started_from_seed"] or before["practiceCount"] <= 0 or after["practiceCount"] <= 0
        ):
            buckets["baselineUnavailableUpdates"].append(student)
        else:
            buckets["comparableUpdates"].append(student)
            for key, field in (
                ("reading", "readingProbability"),
                ("concept", "conceptProbability"),
            ):
                delta = after[field] - before[field]
                direction = "Increased" if delta > 0 else "Decreased" if delta < 0 else "Unchanged"
                buckets[f"{key}Estimate{direction}"].append(student)
    hidden = _sensitive([set(group) for group in buckets.values()])
    return {
        "status": "suppressed" if hidden else "observed" if rows else "no_evidence",
        "suppressed": hidden,
        "recordedUpdates": None if hidden or not rows else len(rows),
        **{key: len(values) if rows and not hidden else None for key, values in buckets.items()},
        "supportStateTransitions": None,
        "basis": "Version-compatible recorded estimate directions; seeds excluded. "
        "No probabilities exposed.",
        "supportTransitionLimitation": "Historical maximum reading-demand context was not saved; "
        "support-state transitions cannot be reconstructed.",
    }


async def build_calibration_reading_report(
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
        raise ValueError("Use valid route and timezone-aware dates spanning at most 366 days")
    as_of = datetime.now(UTC)
    observed_until = min(until, as_of)
    prediction = MeCheckPrediction
    attempt = LessonQuestionAttempt
    calibration_users = [User.account_type == "individual", User.school_id.is_(None)]
    prediction_query = (
        select(
            prediction.id,
            prediction.learner_id.label("student_id"),
            prediction.lesson_id,
            prediction.predicted_at,
            prediction.predicted_level,
            _route(User.account_type, User.school_id).label("route"),
        )
        .join(User, User.id == prediction.learner_id)
        .where(
            prediction.predicted_at >= since,
            prediction.predicted_at < observed_until,
            *calibration_users,
            *_scope(route, school_id, class_id),
        )
    )
    attempt_query = (
        select(
            attempt.student_id,
            attempt.lesson_id,
            attempt.submitted_at,
            attempt.correct,
            attempt.question_snapshot["masteryLevel"].as_string().label("level"),
        )
        .join(User, User.id == attempt.student_id)
        .where(
            attempt.submitted_at >= since,
            attempt.submitted_at < observed_until,
            *calibration_users,
            *_scope(route, school_id, class_id),
            exists().where(
                prediction.learner_id == attempt.student_id,
                prediction.lesson_id == attempt.lesson_id,
                prediction.predicted_at >= since,
                prediction.predicted_at < observed_until,
            ),
        )
    )
    concept_key = attempt.question_snapshot["conceptId"].as_string()
    density_query = select(
        attempt.student_id,
        concept_key.label("concept_key"),
        func.max(
            func.coalesce(attempt.question_snapshot["textDensity"].as_float(), UNSTATED_DENSITY)
        ).label("max_density"),
    )
    density = (
        density_query.join(User, User.id == attempt.student_id)
        .where(concept_key.is_not(None), *_scope(route, school_id, class_id))
        .group_by(attempt.student_id, concept_key)
        .subquery()
    )
    mastery = StudentConceptMastery
    current_query = (
        select(
            mastery.student_id,
            mastery.concept_id,
            mastery.practice_count,
            mastery.mastery_probability_reading.label("reading"),
            mastery.last_failure_attribution.label("attribution"),
            density.c.max_density,
            _route(User.account_type, User.school_id).label("route"),
        )
        .join(User, User.id == mastery.student_id)
        .join(Concept, Concept.id == mastery.concept_id)
    )
    current_query = current_query.outerjoin(
        density,
        and_(
            density.c.student_id == mastery.student_id,
            density.c.concept_key == sql_cast(mastery.concept_id, Text),
        ),
    ).where(*_scope(route, school_id, class_id))
    evidence = MasteryTransitionEvidence
    change_query = (
        select(
            evidence.student_id,
            evidence.mastery_before.label("before"),
            evidence.mastery_after.label("after"),
            evidence.evidence_version.label("version"),
            evidence.started_from_seed,
            _route(evidence.route, evidence.school_id).label("route"),
        )
        .join(User, User.id == evidence.student_id)
        .where(
            evidence.occurred_at >= since,
            evidence.occurred_at < observed_until,
            *_scope(route, school_id, class_id, history=True),
        )
    )
    sources = []
    for query in (prediction_query, attempt_query, current_query, change_query):
        records = [
            dict(row)
            for row in (await session.execute(query.limit(MAX_SOURCE_ROWS + 1))).mappings()
        ]
        if len(records) > MAX_SOURCE_ROWS:
            raise ValueError("report_row_limit_exceeded")
        sources.append(records)
    predictions, attempts, current, changes = sources
    outcomes = _outcomes(predictions, attempts)
    routes: list[dict[str, Any]] = [
        {
            "route": name,
            "calibration": _calibration(
                [row for row in outcomes if row["route"] == name], since, observed_until, name
            ),
            "reading": {
                "current": _current_reading([row for row in current if row["route"] == name]),
                "changes": _reading_changes([row for row in changes if row["route"] == name]),
            },
        }
        for name in ROUTES
        if route == "all" or name == route
    ]
    if observed_until <= since:
        for section in routes:
            if section["route"] == "individual":
                section["calibration"]["status"] = "awaiting_period"
            section["reading"]["changes"]["status"] = "awaiting_period"
    return {
        "from": since.isoformat(),
        "until": until.isoformat(),
        "snapshotAsOf": as_of.isoformat(),
        "observedUntil": observed_until.isoformat(),
        "reportingFloor": REPORTING_FLOOR,
        "routes": routes,
        "coverage": {
            "periodStatus": "awaiting_period"
            if observed_until <= since
            else "complete_elapsed_period"
            if until <= as_of
            else "partly_elapsed_period",
            "followUpCutoff": observed_until.isoformat(),
            "unansweredResolution": "No recorded answer by the observed cutoff; "
            "not failed learning.",
            "calibrationSource": "Individual predictions only; school capture unavailable.",
            "calibrationOutcome": "Highest correctly answered level in prediction interval, "
            "bounded at report end.",
            "trendBasis": "Seven-day bins from report start; paired trend compares "
            "the same learners in both halves.",
            "readingCurrentCohort": "Current school/class membership.",
            "readingHistoryCohort": "Saved processing-time route/school/class context.",
            "historyReconstructed": False,
        },
        "limitations": [
            "Unanswered predictions are not failed learning outcomes.",
            "Ungraded attempts remain pending rather than becoming an overconfidence gap.",
            "Cohort trend composition can change; only pairedTrend compares the same learners.",
            "Calibration outcomes are not independent-pass sustained mastery.",
            "Reading support and failure attribution are engine inferences, not diagnoses.",
            "Missing historical reading-demand context prevents support-state reconstruction.",
            "Small participant cells suppress complete related partitions, including time trends.",
        ],
    }
