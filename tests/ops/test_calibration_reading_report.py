"""Calibration intervals, reading inference and participant privacy remain distinct."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from nevo.ops.calibration_reading_report import MAX_SOURCE_ROWS, build_calibration_reading_report
from tests.ops.test_learning_outcomes import postgres as postgres_fixture

UNTIL = datetime(2026, 12, 24, tzinfo=UTC)
SINCE = UNTIL - timedelta(days=28)


class Result:
    def __init__(self, rows):
        self.rows = rows

    def mappings(self):
        return iter(self.rows)


class Session:
    def __init__(self, predictions=(), attempts=(), current=(), changes=()):
        self.sources = iter([predictions, attempts, current, changes])
        self.queries = []

    async def execute(self, query):
        self.queries.append(query)
        return Result(next(self.sources))


def prediction(student, day=1, expected="analysis", lesson="lesson"):
    return {
        "id": uuid4(),
        "student_id": student,
        "lesson_id": lesson,
        "predicted_at": SINCE + timedelta(days=day),
        "predicted_level": expected,
        "route": "individual",
    }


def answer(student, day=2, level="knowledge", correct=True, lesson="lesson"):
    return {
        "student_id": student,
        "lesson_id": lesson,
        "submitted_at": SINCE + timedelta(days=day),
        "level": level,
        "correct": correct,
    }


def current(
    student, *, route="individual", reading=0.4, density=0.8, practice=3, attribution="reading"
):
    return {
        "student_id": student,
        "concept_id": uuid4(),
        "route": route,
        "reading": reading,
        "max_density": density,
        "practice_count": practice,
        "attribution": attribution,
    }


def snapshot(reading=0.4, concept=0.5, practice=3, model="bkt_reading_v2"):
    return {
        "readingProbability": reading,
        "conceptProbability": concept,
        "practiceCount": practice,
        "modelVersion": model,
    }


def change(student, *, before=None, after=None, seeded=False, version=1, route="individual"):
    return {
        "student_id": student,
        "route": route,
        "version": version,
        "started_from_seed": seeded,
        "before": before if before is not None else snapshot(),
        "after": after if after is not None else snapshot(reading=0.5, concept=0.4, practice=4),
    }


async def report(session, **kwargs):
    return await build_calibration_reading_report(session, since=SINCE, until=UNTIL, **kwargs)


def individual(body):
    return next(row for row in body["routes"] if row["route"] == "individual")


async def test_prediction_intervals_exclude_earlier_answers_and_match_existing_calibration():
    predictions = [prediction(f"private-{i}") for i in range(5)]
    attempts = [answer(f"private-{i}", day=0, level="analysis") for i in range(5)]
    attempts += [answer(f"private-{i}") for i in range(5)]
    body = await report(Session(predictions, attempts))
    calibration = individual(body)["calibration"]
    assert calibration["gaps"]["over_by_two"] == 5
    assert calibration["answeredPredictions"] == 5
    assert calibration["meanAbsoluteGap"] == 2
    assert "private-" not in json.dumps(body)
    assert "probability" not in json.dumps(body).lower()


async def test_next_prediction_owns_boundary_answer_and_paired_trend_uses_same_learners():
    predictions, attempts = [], []
    for i in range(5):
        predictions += [prediction(str(i)), prediction(str(i), day=17, expected="knowledge")]
        attempts += [answer(str(i)), answer(str(i), day=17)]
    calibration = individual(await report(Session(predictions, attempts)))["calibration"]
    assert calibration["gaps"]["over_by_two"] == 5
    assert calibration["gaps"]["matched"] == 5
    assert calibration["pairedTrend"]["pairedLearners"] == 5
    assert calibration["pairedTrend"]["gapNarrowed"] == 5
    assert calibration["pairedTrend"]["gapWidened"] == 0
    assert calibration["predictions"] == 10


async def test_unanswered_and_answered_without_reaching_a_level_are_not_conflated():
    predictions = [prediction(str(i)) for i in range(10)]
    attempts = [answer(str(i), correct=False) for i in range(5)]
    calibration = individual(await report(Session(predictions, attempts)))["calibration"]
    assert calibration["answeredPredictions"] == 5
    assert calibration["unansweredPredictions"] == 5
    assert calibration["gaps"]["over_by_three"] == 5
    assert calibration["meanAbsoluteGap"] == 3


async def test_tied_prediction_timestamps_remain_ambiguous_instead_of_arbitrarily_attributed():
    predictions, attempts = [], []
    for i in range(5):
        predictions += [prediction(str(i)), prediction(str(i), expected="knowledge")]
        attempts.append(answer(str(i)))
    calibration = individual(await report(Session(predictions, attempts)))["calibration"]
    assert calibration["ambiguousPredictions"] == 10
    assert calibration["answeredPredictions"] == 0
    assert calibration["unansweredPredictions"] == 0
    assert calibration["meanAbsoluteGap"] is None


async def test_missing_grading_remains_pending_not_a_failed_or_overconfident_outcome():
    predictions = [prediction(str(i)) for i in range(5)]
    attempts = [answer(str(i), correct=None) for i in range(5)]
    calibration = individual(await report(Session(predictions, attempts)))["calibration"]
    assert calibration["pendingPredictions"] == 5
    assert calibration["answeredPredictions"] == 0
    assert calibration["unansweredPredictions"] == 0
    assert calibration["gaps"]["over_by_three"] == 0
    assert calibration["meanAbsoluteGap"] is None


async def test_small_gap_cell_suppresses_related_totals_and_time_trends():
    predictions = [
        prediction(str(i), expected="knowledge" if i < 5 else "analysis") for i in range(6)
    ]
    attempts = [answer(str(i)) for i in range(6)]
    calibration = individual(await report(Session(predictions, attempts)))["calibration"]
    assert calibration["suppressed"] is True
    assert calibration["predictions"] is None and calibration["gaps"] is None
    assert all(row["predictions"] is None for row in calibration["trends"])


async def test_small_weekly_cohort_cannot_be_recovered_from_a_large_overall_total():
    predictions = [
        prediction(str(i), day=1 if i < 4 else 9, expected="knowledge") for i in range(9)
    ]
    attempts = [answer(str(i), day=2 if i < 4 else 10) for i in range(9)]
    calibration = individual(await report(Session(predictions, attempts)))["calibration"]
    assert calibration["status"] == "suppressed"
    assert calibration["meanAbsoluteGap"] is None


async def test_current_reading_uses_shared_low_text_demand_rule():
    records = [current(str(i), reading=0.2, density=0.1) for i in range(5)]
    reading = individual(await report(Session(current=records)))["reading"]["current"]
    assert reading["states"] == {"at": 0, "support": 0, "none": 5, "no_evidence": 0}
    assert reading["lastAttribution"]["reading"] == 5


async def test_current_attribution_and_reading_partitions_suppress_small_contributors():
    records = [current(str(i), attribution="reading" if i < 5 else "mixed") for i in range(6)]
    reading = individual(await report(Session(current=records)))["reading"]["current"]
    assert reading["suppressed"] is True
    assert reading["states"] is None and reading["lastAttribution"] is None


async def test_versioned_changes_compare_estimates_separately_and_exclude_seed_baselines():
    records = [change(str(i)) for i in range(5)]
    records += [change(str(i), seeded=True) for i in range(5, 10)]
    reading = individual(await report(Session(changes=records)))["reading"]["changes"]
    assert reading["recordedUpdates"] == 10
    assert reading["comparableUpdates"] == 5
    assert reading["baselineUnavailableUpdates"] == 5
    assert reading["readingEstimateIncreased"] == 5
    assert reading["conceptEstimateDecreased"] == 5
    assert reading["supportStateTransitions"] is None


async def test_incompatible_versions_and_invalid_snapshots_are_not_counted_as_progress():
    records = [change(str(i), version=2) for i in range(5)]
    records += [change(str(i), after=snapshot(model="other")) for i in range(5, 10)]
    records += [change(str(i), after={}) for i in range(10, 15)]
    reading = individual(await report(Session(changes=records)))["reading"]["changes"]
    assert reading["unsupportedVersionUpdates"] == 5
    assert reading["incomparableVersionUpdates"] == 5
    assert reading["invalidSnapshotUpdates"] == 5
    assert reading["comparableUpdates"] == 0


async def test_many_updates_from_one_learner_do_not_satisfy_the_privacy_floor():
    reading = individual(await report(Session(changes=[change("one") for _ in range(20)])))[
        "reading"
    ]
    assert reading["changes"]["suppressed"] is True
    assert reading["changes"]["recordedUpdates"] is None


async def test_school_calibration_is_unavailable_rather_than_zero():
    body = await report(Session(), route="school")
    assert len(body["routes"]) == 1
    assert body["routes"][0]["calibration"]["status"] == "unavailable"
    assert body["routes"][0]["calibration"]["predictions"] is None
    assert body["routes"][0]["reading"]["current"]["status"] == "no_evidence"


async def test_future_period_is_awaiting_evidence_and_has_no_future_trend_bins():
    since = datetime.now(UTC) + timedelta(days=30)
    body = await build_calibration_reading_report(
        Session(), since=since, until=since + timedelta(days=28)
    )
    assert body["coverage"]["periodStatus"] == "awaiting_period"
    calibration = individual(body)["calibration"]
    assert calibration["status"] == "awaiting_period"
    assert calibration["predictions"] is None
    assert calibration["trends"] == []
    assert individual(body)["reading"]["changes"]["status"] == "awaiting_period"
    assert datetime.fromisoformat(body["observedUntil"]) < since


async def test_future_term_end_is_clipped_to_actual_observation_time():
    future_end = datetime.now(UTC) + timedelta(days=28)
    body = await build_calibration_reading_report(Session(), since=SINCE, until=future_end)
    assert body["until"] == future_end.isoformat()
    assert body["coverage"]["periodStatus"] == "partly_elapsed_period"
    cutoff = datetime.fromisoformat(body["observedUntil"])
    assert cutoff == datetime.fromisoformat(body["snapshotAsOf"])
    assert all(
        datetime.fromisoformat(row["until"]) <= cutoff
        for row in individual(body)["calibration"]["trends"]
    )


@pytest.mark.parametrize("which", range(4))
async def test_every_source_limit_fails_without_partial_data(which):
    sources = [[], [], [], []]
    sources[which] = [{}] * (MAX_SOURCE_ROWS + 1)
    with pytest.raises(ValueError, match="report_row_limit_exceeded"):
        await report(Session(*sources))


@pytest.mark.parametrize(
    "since,until,route",
    [(UNTIL, SINCE, "all"), (SINCE.replace(tzinfo=None), UNTIL, "all"), (SINCE, UNTIL, "other")],
)
async def test_invalid_windows_and_routes_are_refused(since, until, route):
    with pytest.raises(ValueError):
        await build_calibration_reading_report(Session(), since=since, until=until, route=route)


@pytest.fixture(name="postgres")
def isolated_postgres():
    yield from postgres_fixture.__wrapped__()


@pytest.mark.integration
def test_real_queries_scope_reading_and_individual_predictions_and_exclude_synthetic(postgres):
    async def scenario():
        from nevo.db.models.account import Class, School, StudentClassEnrollment, User
        from nevo.db.models.content import Lesson
        from nevo.db.models.frontend_support import Concept
        from nevo.db.models.mastery import StudentConceptMastery
        from nevo.db.models.me import MeCheckPrediction
        from nevo.db.models.product import LessonQuestionAttempt
        from nevo.db.models.signal_event import LessonSession

        async with postgres.begin() as session:
            school = School(
                name="Private school", school_code=uuid4().hex[:8], school_url_slug=uuid4().hex
            )
            session.add(school)
            await session.flush()
            group = Class(school_id=school.id, name="Private class")
            session.add(group)
            await session.flush()
            private_ids = []
            for route in ("individual", "school"):
                for i in range(6):
                    user = User(
                        role="student",
                        account_type=route,
                        school_id=school.id if route == "school" else None,
                        auth_method="email_password",
                        first_name="Private learner",
                        status="active",
                        synthetic=i == 5,
                    )
                    session.add(user)
                    await session.flush()
                    private_ids.append(str(user.id))
                    if route == "school":
                        session.add(StudentClassEnrollment(student_id=user.id, class_id=group.id))
                    lesson = Lesson(
                        school_id=user.school_id,
                        created_by_user_id=user.id,
                        title="Private lesson",
                        source_type="text",
                        status="completed",
                    )
                    session.add(lesson)
                    await session.flush()
                    concept = Concept(
                        school_id=user.school_id, lesson_id=lesson.id, name="Private concept"
                    )
                    session.add(concept)
                    await session.flush()
                    session.add(
                        StudentConceptMastery(
                            student_id=user.id,
                            concept_id=concept.id,
                            mastery_probability_concept=0.5,
                            mastery_probability_reading=0.4,
                            practice_count=3,
                            last_failure_attribution="reading",
                        )
                    )
                    if route == "individual":
                        session.add(
                            MeCheckPrediction(
                                learner_id=user.id,
                                lesson_id=lesson.id,
                                predicted_level="analysis",
                                predicted_at=SINCE + timedelta(days=1),
                            )
                        )
                        sitting = LessonSession(
                            id=uuid4(), student_id=user.id, lesson_id=lesson.id, started_at=SINCE
                        )
                        session.add(sitting)
                        await session.flush()
                        session.add(
                            LessonQuestionAttempt(
                                student_id=user.id,
                                lesson_id=lesson.id,
                                session_id=sitting.id,
                                question_id="q1",
                                source="checkpoint",
                                attempt_number=1,
                                question_snapshot={
                                    "conceptId": str(concept.id),
                                    "masteryLevel": "knowledge",
                                    "textDensity": 0.1,
                                },
                                answer="Private answer",
                                correct=True,
                                submitted_at=SINCE + timedelta(days=2),
                            )
                        )
            school_id, class_id = school.id, group.id
        async with postgres() as session:
            body = await report(session)
            school_report = await report(
                session, school_id=school_id, class_id=class_id, route="school"
            )
            empty = await report(session, school_id=school_id, class_id=uuid4(), route="school")
        assert individual(body)["calibration"]["gaps"]["over_by_two"] == 5
        assert individual(body)["reading"]["current"]["states"]["none"] == 5
        assert school_report["routes"][0]["reading"]["current"]["states"]["support"] == 5
        assert empty["routes"][0]["reading"]["current"]["status"] == "no_evidence"
        serialized = json.dumps(body)
        assert "Private" not in serialized and all(value not in serialized for value in private_ids)

    asyncio.run(scenario())
