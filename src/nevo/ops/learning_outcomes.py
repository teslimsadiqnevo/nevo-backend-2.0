"""Privacy-preserving current mastery and explicitly observed outcome reporting.

Current state is never presented as a historical snapshot. Period movement
comes only from the new immutable ledger; earlier history is left censored.
"""

from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from statistics import median
from typing import Any
from uuid import UUID

from sqlalchemy import Text, and_, case, cast, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.core.config import get_settings
from nevo.db.models.account import School, StudentClassEnrollment, User
from nevo.db.models.mastery import StudentConceptLevelMastery, StudentConceptMastery
from nevo.db.models.mastery_evidence import MasteryTransitionEvidence
from nevo.db.models.product import LessonQuestionAttempt
from nevo.intelligence.learning_runtime import MASTERY_THRESHOLD
from nevo.intelligence.progression import LEVEL_INDEPENDENT_PASSES
from nevo.mastery.read import level_from_engine
from nevo.transformation_metrics.service import REPORTING_FLOOR

ROUTES = ("individual", "school", "unknown")
LEVELS = ("knowledge", "application", "analysis")
STATES = ("reached", "working", "not_yet", "no_evidence")
MAX_SOURCE_ROWS = 20_000
MAX_STEP_GROUPS = 200


def _route(account: Any, school: Any) -> Any:
    return case(
        (and_(account == "individual", school.is_(None)), "individual"),
        (and_(account == "school", school.is_not(None)), "school"),
        else_="unknown",
    )


def _users() -> list[Any]:
    return [
        User.role == "student",
        User.synthetic.is_(False),
        User.retention_purged_at.is_(None),
        ~exists().where(School.id == User.school_id, School.synthetic.is_(True)),
    ]


def _scope(
    route: str, school_id: UUID | None, class_id: UUID | None, *, history: bool = False
) -> list[Any]:
    event = MasteryTransitionEvidence
    account = event.route if history else User.account_type
    school = event.school_id if history else User.school_id
    conditions = _users()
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


def _mask_cells(counts: dict[str, int]) -> tuple[dict[str, int | None], list[str]]:
    """Mask small nonzero cells and a complement, so their total cannot recover one."""
    hidden = {key for key, value in counts.items() if 0 < value < REPORTING_FLOOR}
    if hidden and len(hidden) == 1:
        other = [key for key, value in counts.items() if value > 0 and key not in hidden]
        if other:
            hidden.add(max(other, key=lambda key: counts[key]))
    return {key: None if key in hidden else value for key, value in counts.items()}, sorted(hidden)


def _empty(status: str = "no_data") -> dict[str, Any]:
    return {
        "status": status,
        "suppressed": status == "suppressed",
        "learnerCount": None,
        "current": None,
        "movement": None,
        "eligibility": None,
    }


def _has_mask(value: Any) -> bool:
    return any(bool(item) for item in value.values()) if isinstance(value, dict) else bool(value)


def _eligibility(row: dict[str, Any]) -> str:
    if row["evidence_version"] != 1:
        return "unsupported_evidence_version"
    if row["level_status"] != "collected":
        return str(row["level_status"])
    states = {"reached", "working", "not", "no_evidence"}
    before, after = row["level_before"], row["level_after"]
    if (
        row["mastery_level"] not in LEVELS
        or not isinstance(after, dict)
        or after.get("state") not in states
        or (
            before is not None
            and (not isinstance(before, dict) or before.get("state") not in states)
        )
    ):
        return "invalid_level_snapshot"
    return "collected"


def _state(row: dict[str, Any]) -> str:
    if not row["level"] or (row["practice_count"] or 0) <= 0:
        return "no_evidence"
    if row["probability"] >= MASTERY_THRESHOLD and row["independent"] >= LEVEL_INDEPENDENT_PASSES:
        return "reached"
    return "working" if row["independent"] + row["supported"] > 0 else "not_yet"


def _summary(current: list[dict[str, Any]], events: list[dict[str, Any]]) -> dict[str, Any]:
    learners = {row["student_id"] for row in [*current, *events]}
    if not learners:
        return _empty()
    if len(learners) < REPORTING_FLOOR:
        return _empty("suppressed")
    result = {**_empty("available"), "learnerCount": len(learners)}
    current_learners = {row["student_id"] for row in current}
    if current and len(current_learners) >= REPORTING_FLOOR:
        concepts: dict[tuple[Any, Any], dict[str, str]] = defaultdict(dict)
        for row in current:
            if row["level"]:
                concepts[row["student_id"], row["concept_id"]][row["level"]] = _state(row)
            else:
                concepts[row["student_id"], row["concept_id"]]
        counts = {level: dict.fromkeys(STATES, 0) for level in LEVELS}
        for observed in concepts.values():
            for level in LEVELS:
                counts[level][observed.get(level, "no_evidence")] += 1
        distributions = {}
        current_masks = {}
        for level in LEVELS:
            name = level_from_engine(level)
            distributions[name], current_masks[name] = _mask_cells(counts[level])
        result["current"] = {
            "status": "available",
            "learnerCount": len(current_learners),
            "levels": distributions,
            "suppressedCells": current_masks,
            "populationBasis": "observed learner-concept pairs; unobserved levels included",
        }
    elif current:
        result["current"] = {"status": "suppressed", "learnerCount": None, "levels": None}

    if not events:
        return result
    event_learners = {row["student_id"] for row in events}
    if len(event_learners) < REPORTING_FLOOR:
        result["movement"] = {"status": "suppressed", "learnerCount": None}
        return result
    eligibility = Counter(_eligibility(row) for row in events)
    cells, masks = _mask_cells(dict(eligibility))
    result["eligibility"] = {"counts": cells, "suppressedCells": masks}
    eligible = [row for row in events if _eligibility(row) == "collected"]
    level_learners = {row["student_id"] for row in eligible}
    if len(level_learners) < REPORTING_FLOOR:
        result["movement"] = {"status": "suppressed" if eligible else "no_level_evidence"}
        return result
    outcomes: Counter[str] = Counter(
        dict.fromkeys(("newlyReached", "regressions", "otherStateChanges", "unchanged"), 0)
    )
    histories: dict[tuple[Any, Any, Any], list[dict[str, Any]]] = defaultdict(list)
    for row in eligible:
        before = (row["level_before"] or {}).get("state", "no_evidence")
        after = (row["level_after"] or {}).get("state", "no_evidence")
        if before != "reached" and after == "reached":
            outcomes["newlyReached"] += 1
        elif before == "reached" and after != "reached":
            outcomes["regressions"] += 1
        elif before != after:
            outcomes["otherStateChanges"] += 1
        else:
            outcomes["unchanged"] += 1
        histories[row["student_id"], row["concept_id"], row["mastery_level"]].append(row)
    durations, duration_learners = [], set()
    censored = 0
    for history in histories.values():
        ordered = sorted(history, key=lambda row: row["occurred_at"])
        first = ordered[0]
        if first["level_before"] is not None:
            censored += 1
            continue
        first_evidence = next(
            (
                row
                for row in ordered
                if (row["level_after"] or {}).get("state") in {"not", "working", "reached"}
            ),
            None,
        )
        reached = next(
            (row for row in ordered if (row["level_after"] or {}).get("state") == "reached"), None
        )
        if reached is not None and first_evidence is not None:
            durations.append(
                (reached["occurred_at"] - first_evidence["occurred_at"]).total_seconds()
            )
            duration_learners.add(first["student_id"])
    cells, masks = _mask_cells(dict(outcomes))
    censor_cells, censor_masks = _mask_cells(
        {"censored": censored, "fullyObservedStart": len(histories) - censored}
    )
    result["movement"] = {
        "status": "available",
        "learnerCount": len(level_learners),
        **cells,
        "stateChanges": None
        if masks
        else outcomes["newlyReached"] + outcomes["regressions"] + outcomes["otherStateChanges"],
        "updates": len(eligible),
        "suppressedCells": masks,
        "historyCoverage": censor_cells,
        "historyCoverageSuppressedCells": censor_masks,
        "timeToReachSeconds": {
            "status": "available" if len(duration_learners) >= REPORTING_FLOOR else "suppressed",
            "count": len(durations) if len(duration_learners) >= REPORTING_FLOOR else None,
            "median": median(durations) if len(duration_learners) >= REPORTING_FLOOR else None,
            "basis": (
                "server-recorded time from observed level evidence to reached; "
                "preexisting and unreached histories excluded"
            ),
        },
        "movementBasis": (
            "observed target-level state transitions; newlyReached includes re-attainment, "
            "not first-ever mastery or highest-level advancement"
        ),
    }
    return result


def _step_report(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    groups: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        groups[
            row["route"], row["lesson_id"], row["segment_id"], row["question_id"], row["version"]
        ].append(row)
    result = []
    for (route, lesson, segment, question, version), attempts in groups.items():
        item: dict[str, Any] = {
            "route": route,
            "lessonId": str(lesson),
            "segmentId": str(segment) if segment else None,
            "questionId": question,
            "version": version,
            "conceptId": attempts[0]["concept_id"],
            "kind": "mini_step" if attempts[0]["mini_step"] else "calculation_step",
        }
        learners = {row["student_id"] for row in attempts}
        if len(learners) < REPORTING_FLOOR:
            result.append({**item, "status": "suppressed", "learnerCount": None})
            continue
        journeys: dict[tuple[Any, Any], list[dict[str, Any]]] = defaultdict(list)
        for row in attempts:
            journeys[row["student_id"], row["session_id"]].append(row)
        firsts = []
        corrected, not_correct = 0, 0
        for journey in journeys.values():
            first = min(journey, key=lambda row: row["attempt_number"])
            if first["attempt_number"] != 1:
                continue
            firsts.append(first)
            if not first["correct"]:
                if any(row["correct"] for row in journey):
                    corrected += 1
                else:
                    not_correct += 1
        first_learners = {row["student_id"] for row in firsts}
        counts, hidden = _mask_cells(
            {
                "correctFirst": sum(bool(row["correct"]) for row in firsts),
                "wrongFirstThenCorrect": corrected,
                "wrongFirstNotCorrectWithinWindow": not_correct,
            }
        )
        available = len(first_learners) >= REPORTING_FLOOR
        wrong = sum(not row["correct"] for row in firsts)
        result.append(
            {
                **item,
                "status": "available",
                "learnerCount": len(learners),
                "attempts": len(attempts),
                "journeys": len(journeys),
                "firstAttemptOutcomes": counts if available else None,
                "firstAttemptSuppressedCells": hidden if available else [],
                "firstAttemptCoverage": "available" if available else "suppressed",
                "firstAttemptJourneys": len(firsts)
                if available and len(firsts) == len(journeys)
                else None,
                "wrongFirstRate": wrong / len(firsts)
                if available and firsts and not hidden
                else None,
                "interpretation": "insufficient_sample"
                if len(first_learners) < 10
                else "widespread_errors"
                if wrong * 2 >= len(firsts)
                else "errors_in_subset"
                if wrong
                else "no_wrong_first_observed",
            }
        )
    result.sort(
        key=lambda row: (
            row["status"] != "available",
            -(row.get("wrongFirstRate") or 0),
            row["route"],
            row["lessonId"],
            row["questionId"],
        )
    )
    return result[:MAX_STEP_GROUPS], {
        "groupLimitReached": len(result) > MAX_STEP_GROUPS,
        "scopeBasis": (
            "current account and class enrollment; historical step membership unavailable"
        ),
        "outcomeBasis": "first numbered attempt and subsequent answers within selected period",
        "materialDiagnosis": "observational ranking; errors alone do not establish poor material",
    }


async def build_mastery_report(
    session: AsyncSession,
    *,
    since: datetime,
    until: datetime,
    route: str = "all",
    school_id: UUID | None = None,
    class_id: UUID | None = None,
) -> dict[str, Any]:
    if route not in {"all", *ROUTES}:
        raise ValueError("Unknown learning route")
    if (
        since.tzinfo is None
        or until.tzinfo is None
        or not since < until
        or until - since > timedelta(days=366)
    ):
        raise ValueError("Use timezone-aware dates spanning at most 366 days")
    levels = StudentConceptLevelMastery
    mastery = StudentConceptMastery
    scoped_users = select(User.id).where(*_scope(route, school_id, class_id)).correlate(None)
    observed = (
        select(mastery.student_id, mastery.concept_id)
        .where(mastery.practice_count > 0, mastery.student_id.in_(scoped_users))
        .union(
            select(levels.student_id, levels.concept_id).where(
                or_(
                    levels.practice_count > 0,
                    levels.independent_pass_count > 0,
                    levels.supported_pass_count > 0,
                ),
                levels.student_id.in_(scoped_users),
            )
        )
        .subquery()
    )
    current_query = (
        select(
            observed.c.student_id,
            observed.c.concept_id,
            _route(User.account_type, User.school_id).label("route"),
            levels.mastery_level.label("level"),
            levels.mastery_probability.label("probability"),
            levels.practice_count,
            levels.independent_pass_count.label("independent"),
            levels.supported_pass_count.label("supported"),
        )
        .select_from(observed)
        .join(User, User.id == observed.c.student_id)
        .outerjoin(
            levels,
            and_(
                levels.student_id == observed.c.student_id,
                levels.concept_id == observed.c.concept_id,
            ),
        )
        .where(*_scope(route, school_id, class_id))
    )
    evidence = MasteryTransitionEvidence
    evidence_query = (
        select(
            evidence.student_id,
            evidence.concept_id,
            evidence.mastery_level,
            evidence.level_status,
            evidence.evidence_version,
            evidence.level_before,
            evidence.level_after,
            evidence.occurred_at,
            _route(evidence.route, evidence.school_id).label("route"),
        )
        .select_from(evidence)
        .join(User, User.id == evidence.student_id)
        .where(
            evidence.synthetic.is_(False),
            evidence.occurred_at >= since,
            evidence.occurred_at < until,
            *_scope(route, school_id, class_id, history=True),
        )
    )
    attempt = LessonQuestionAttempt
    step_query = (
        select(
            attempt.student_id,
            attempt.session_id,
            attempt.lesson_id,
            attempt.segment_id,
            attempt.question_id,
            attempt.attempt_number,
            attempt.correct,
            attempt.question_snapshot["conceptId"].as_string().label("concept_id"),
            attempt.question_snapshot["isMiniStep"].as_boolean().label("mini_step"),
            case(
                (
                    attempt.marking_key_version.is_not(None),
                    func.concat("key:", attempt.marking_key_version),
                ),
                else_=func.concat(
                    "snapshot:",
                    func.md5(cast(attempt.question_snapshot.op("-")("supportStatus"), Text)),
                ),
            ).label("version"),
            _route(User.account_type, User.school_id).label("route"),
        )
        .select_from(attempt)
        .join(User, User.id == attempt.student_id)
        .where(
            attempt.submitted_at >= since,
            attempt.submitted_at < until,
            attempt.correct.is_not(None),
            or_(
                attempt.source == "calculation",
                attempt.question_snapshot["isMiniStep"].as_boolean().is_(True),
            ),
            *_scope(route, school_id, class_id),
        )
    )
    sources = []
    for query in (current_query, evidence_query, step_query):
        result = await session.execute(query.limit(MAX_SOURCE_ROWS + 1))
        sources.append([dict(row) for row in result.mappings()])
    current, events, steps = sources
    limited = [
        name
        for name, rows in zip(("current", "movement", "steps"), sources, strict=True)
        if len(rows) > MAX_SOURCE_ROWS
    ]
    report: dict[str, Any] = {
        "period": {"since": since.isoformat(), "until": until.isoformat()},
        "snapshotAsOf": datetime.now(UTC).isoformat(),
        "populationBasis": "non-synthetic retained learners with observed concepts",
        "scope": {
            "route": route,
            "schoolId": str(school_id) if school_id else None,
            "classId": str(class_id) if class_id else None,
        },
        "coverage": {
            "status": "source_limit_reached" if limited else "available",
            "limitedSources": limited,
            "sourceRowLimit": MAX_SOURCE_ROWS,
            "historicalSnapshotsAvailable": False,
            "currentStatePeriod": "now; date filter applies only to movement and attempts",
            "historyBasis": "observed transitions since capture; older states not reconstructed",
            "noEvidenceBasis": "unobserved levels among observed concepts, not all assigned work",
            "learnerCountBasis": "distinct per source/route; route participant counts may overlap",
            "levelCollection": {
                name: get_settings().collects_level_mastery_for(individual=name == "individual")
                for name in ("individual", "school")
            },
        },
    }
    if limited:
        return {
            **report,
            "total": _empty("unavailable"),
            "routes": {name: _empty("unavailable") for name in ROUTES},
            "steps": [],
            "stepCoverage": {"status": "unavailable"},
        }
    reports = {
        name: _summary(
            [row for row in current if row["route"] == name],
            [row for row in events if row["route"] == name],
        )
        for name in ROUTES
    }
    total = (
        _empty("suppressed")
        if any(item["suppressed"] for item in reports.values())
        else _summary(current, events)
    )
    if not total["suppressed"]:
        for name in ("current", "movement", "eligibility"):
            parts = [item.get(name) for item in reports.values()]
            if any(
                part
                and (
                    part.get("status") == "suppressed"
                    or _has_mask(part.get("suppressedCells"))
                    or _has_mask(part.get("historyCoverageSuppressedCells"))
                )
                for part in parts
            ):
                total[name] = {"status": "suppressed", "reason": "complementary_route_suppression"}
        if any(
            0 < len({row["student_id"] for row in events if row["route"] == name}) < REPORTING_FLOOR
            for name in ROUTES
        ):
            for name in ("movement", "eligibility"):
                total[name] = {
                    "status": "suppressed",
                    "reason": "complementary_route_suppression",
                }
        if (total.get("movement") or {}).get("timeToReachSeconds") and any(
            (item.get("movement") or {}).get("timeToReachSeconds", {}).get("status") == "suppressed"
            for item in reports.values()
        ):
            total["movement"]["timeToReachSeconds"] = {
                "status": "suppressed",
                "count": None,
                "median": None,
                "reason": "complementary_route_suppression",
            }
    step_rows, step_coverage = _step_report(steps)
    return {
        **report,
        "total": total,
        "routes": reports,
        "steps": step_rows,
        "stepCoverage": step_coverage,
    }
