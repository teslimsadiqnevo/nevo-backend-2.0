"""Outcome reports distinguish evidence gaps and protect small complementary cells."""

import json
import os
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from nevo.db.models.account import User
from nevo.ops import intervention_retention as report

SINCE = datetime(2026, 12, 1, tzinfo=UTC)
UNTIL = datetime(2026, 12, 23, tzinfo=UTC)
AS_OF = datetime(2026, 12, 24, tzinfo=UTC)


def assembled(observations=(), followups=(), reviews=(), schedules=(), route="all"):
    return report._assemble_report(
        list(observations),
        list(followups),
        list(reviews),
        list(schedules),
        since=SINCE,
        until=UNTIL,
        as_of=AS_OF,
        route=route,
    )


def school(result):
    return next(row for row in result["routes"] if row["route"] == "school")


def mechanic(result, key="simplify"):
    return next(row for row in school(result)["interventions"]["mechanics"] if row["key"] == key)


def test_empty_capture_is_not_a_measured_success_or_missed_review_count():
    result = assembled()
    assert [row["route"] for row in result["routes"]] == ["individual", "school", "unknown"]
    assert mechanic(result)["status"] == "no_evidence"
    assert mechanic(result)["takenSignals"] is None
    assert mechanic(result)["successRate"] is None
    assert school(result)["retention"]["historicalMissed"] is None
    assert school(result)["retention"]["currentSchedule"]["scheduled"] is None
    assert "total" not in result


def test_many_events_from_four_learners_do_not_clear_the_floor():
    people = [uuid4() for _ in range(4)]
    concept = uuid4()
    observations = [
        report.Observation(person, "school", "simplify", "taken", SINCE, concept)
        for person in people
        for _ in range(10)
    ]
    row = mechanic(assembled(observations))
    assert row["suppressed"] is True
    assert all(row[name] is None for name in report.COUNTS)
    assert "learners" not in row


def test_small_uptake_cell_hides_offer_total_and_complement():
    people = [uuid4() for _ in range(6)]
    observations = [
        report.Observation(person, "school", "harder_question", "offered", SINCE)
        for person in people
    ]
    observations.append(report.Observation(people[0], "school", "harder_question", "taken", SINCE))
    row = mechanic(assembled(observations), "harder_question")
    assert row["status"] == "suppressed"
    assert row["offeredSignals"] is None
    assert row["takenSignals"] is None


def test_followup_is_exact_concept_and_strictly_later_and_never_a_success_rate():
    people = [uuid4() for _ in range(5)]
    concept = uuid4()
    observations = [
        report.Observation(person, "school", "simplify", "taken", SINCE, concept)
        for person in people
    ]
    followups = [
        report.FollowUp(person, "school", concept, SINCE + timedelta(days=1), True)
        for person in people
    ]
    # Earlier/equal evidence and another concept cannot replace the later match.
    followups += [report.FollowUp(person, "school", concept, SINCE, False) for person in people]
    followups += [
        report.FollowUp(person, "school", uuid4(), SINCE + timedelta(hours=1), False)
        for person in people
    ]
    row = mechanic(assembled(observations, followups))
    assert row["takenSignals"] == 5
    assert row["subsequentEvidenceAssociations"] == 5
    assert row["newlyReachedAfter"] == 5
    assert row["successRate"] is None
    assert row["completedSignals"] is None
    assert row["offeredSignals"] is None


def test_small_followup_outcome_hides_the_whole_partition():
    people = [uuid4() for _ in range(6)]
    concept = uuid4()
    observations = [
        report.Observation(person, "school", "simplify", "taken", SINCE, concept)
        for person in people
    ]
    followups = [
        report.FollowUp(person, "school", concept, SINCE + timedelta(days=1), index == 0)
        for index, person in enumerate(people)
    ]
    row = mechanic(assembled(observations, followups))
    assert row["suppressed"] is True
    assert row["takenSignals"] is None
    assert row["newlyReachedAfter"] is None


def test_right_censored_followup_and_missing_concept_are_not_failed_interventions():
    people = [uuid4() for _ in range(5)]
    concept = uuid4()
    pending = [
        report.Observation(person, "school", "expand", "taken", UNTIL - timedelta(days=1), concept)
        for person in people
    ]
    missing = [
        report.Observation(person, "school", "ask_nevo", "interaction", SINCE) for person in people
    ]
    result = assembled(pending + missing)
    assert mechanic(result, "expand")["followUpPending"] == 5
    assert mechanic(result, "expand")["newlyReachedAfter"] == 0
    asks = mechanic(result, "ask_nevo")
    assert asks["withoutConceptContext"] == 5
    assert asks["successRate"] is None


def test_followup_cannot_cross_a_route_or_the_reporting_end():
    people = [uuid4() for _ in range(5)]
    concept = uuid4()
    observations = [
        report.Observation(
            person, "school", "simplify", "taken", UNTIL - timedelta(days=1), concept
        )
        for person in people
    ]
    followups = [report.FollowUp(person, "school", concept, UNTIL, True) for person in people]
    followups += [
        report.FollowUp(person, "individual", concept, UNTIL - timedelta(hours=1), True)
        for person in people
    ]
    row = mechanic(assembled(observations, followups))
    assert row["subsequentEvidenceAssociations"] == 0
    assert row["followUpPending"] == 5


def test_snapshot_and_decision_are_not_taken_or_completed_counts():
    people = [uuid4() for _ in range(5)]
    snapshots = [
        report.Observation(person, "school", "reteach", "snapshot", SINCE) for person in people
    ]
    decisions = [
        report.Observation(person, "school", "stepwise", "decision", SINCE) for person in people
    ]
    result = assembled(snapshots + decisions)
    assert mechanic(result, "reteach")["sessionSnapshots"] == 5
    assert mechanic(result, "reteach")["takenSignals"] is None
    assert mechanic(result, "stepwise")["engineDecisions"] == 5
    assert mechanic(result, "stepwise")["subsequentEvidenceAssociations"] is None


def test_initial_stale_and_missing_prior_review_history_stay_separate():
    people = [uuid4() for _ in range(5)]
    reviews = [
        report.Review(person, "school", SINCE, None, "first_time", 1, True) for person in people
    ]
    reviews += [
        report.Review(person, "school", SINCE, None, "first_time", 4, True) for person in people
    ]
    reviews += [
        report.Review(person, "school", SINCE, SINCE, "first_time", 4, False) for person in people
    ]
    retention = school(assembled(reviews=reviews))["retention"]
    assert retention["initialEvidence"] == 5
    assert retention["historyUnavailable"] == 10
    assert retention["returnsObserved"] == 0
    assert retention["independentRecall"] == 0


def test_elapsed_return_bins_use_prior_observation_and_do_not_count_absence_as_failure():
    people = [uuid4() for _ in range(5)]
    reviews = [
        report.Review(person, "school", SINCE, SINCE - timedelta(days=7), "first_time", 2, True)
        for person in people
    ]
    reviews += [
        report.Review(person, "school", SINCE, SINCE - timedelta(days=30), "after_hint", 3, True)
        for person in people
    ]
    retention = school(assembled(reviews=reviews))["retention"]
    assert retention["returnsObserved"] == 10
    assert retention["weekReturns"]["returnsObserved"] == 5
    assert retention["weekReturns"]["independentRecall"] == 5
    assert retention["monthReturns"]["supportedRecall"] == 5
    assert retention["notRecalled"] == 0
    assert retention["historicalMissed"] is None


def test_small_recall_partition_and_current_schedule_complement_are_suppressed():
    people = [uuid4() for _ in range(6)]
    reviews = [
        report.Review(
            person,
            "school",
            SINCE,
            SINCE - timedelta(days=7),
            "not_recalled" if index == 0 else "first_time",
            2,
            True,
        )
        for index, person in enumerate(people)
    ]
    schedules = [
        report.Schedule(person, "school", AS_OF + timedelta(days=1) if index == 0 else SINCE)
        for index, person in enumerate(people)
    ]
    retention = school(assembled(reviews=reviews, schedules=schedules))["retention"]
    assert retention["returnsObserved"] is None
    assert retention["weekReturns"]["independentRecall"] is None
    assert retention["currentSchedule"]["scheduled"] is None
    assert retention["currentSchedule"]["due"] is None


def test_current_schedule_uses_now_even_for_a_historical_period():
    people = [uuid4() for _ in range(5)]
    schedules = [report.Schedule(person, "school", UNTIL + timedelta(hours=1)) for person in people]
    retention = school(assembled(schedules=schedules))["retention"]
    assert retention["currentSchedule"]["asOf"] == AS_OF.isoformat()
    assert retention["currentSchedule"]["due"] == 5
    assert retention["currentSchedule"]["notDue"] == 0


def test_route_filter_and_no_identities_in_output():
    people = [uuid4() for _ in range(5)]
    observations = [
        report.Observation(person, "school", "simplify", "taken", SINCE, uuid4())
        for person in people
    ]
    result = assembled(observations, route="school")
    assert len(result["routes"]) == 1
    encoded = json.dumps(result)
    assert all(str(person) not in encoded for person in people)
    assert "probability" not in encoded.lower()


@pytest.mark.parametrize(
    "kwargs",
    [
        {"since": SINCE, "until": UNTIL, "route": "invalid"},
        {"since": UNTIL, "until": SINCE},
        {"since": SINCE.replace(tzinfo=None), "until": UNTIL},
    ],
)
async def test_invalid_filters_do_not_query_a_database(kwargs):
    session = AsyncMock()
    with pytest.raises(ValueError):
        await report.build_intervention_retention_report(session, **kwargs)
    session.execute.assert_not_awaited()


async def test_capped_source_refuses_a_truncated_report(monkeypatch):
    monkeypatch.setattr(report, "MAX_ROWS", 2)
    session = AsyncMock()
    result = MagicMock()
    result.mappings.return_value.all.return_value = [{}, {}, {}]
    session.execute.return_value = result
    with pytest.raises(ValueError, match="report_row_limit_exceeded"):
        await report._rows(session, select(User.id))


def test_real_queries_preserve_scope_and_exclude_synthetic_records(monkeypatch):
    # The imported fixture independently checks localhost and the disposable DB name.
    if not os.getenv("NEVO_RUNTIME_TEST_DATABASE_URL"):
        pytest.skip("Disposable runtime database required")
    from nevo.db.models.ask_nevo import AskNevoInteraction
    from nevo.db.models.mastery import StudentConceptScheduling
    from nevo.db.models.review_evidence import ConceptReviewEvidence
    from nevo.db.models.signal_event import LessonSession, SignalEvent
    from tests.intelligence.test_learning_runtime_endpoints import run
    from tests.intelligence.test_learning_runtime_endpoints import runtime as runtime_fixture

    generator = runtime_fixture.__wrapped__(monkeypatch)
    runtime = next(generator)
    people = [uuid4() for _ in range(6)]
    try:

        async def seed_and_report():
            async with runtime.sessions.begin() as session:
                session.add_all(
                    User(
                        id=person,
                        school_id=runtime.ids["school"],
                        role="student",
                        auth_method="pin",
                        first_name="Private name",
                        status="active",
                        synthetic=index == 5,
                    )
                    for index, person in enumerate(people)
                )
                await session.flush()
                for person in people:
                    before_session, current_session = uuid4(), uuid4()
                    prior_at, current_at = SINCE - timedelta(days=6), SINCE + timedelta(days=1)
                    session.add_all(
                        [
                            LessonSession(
                                id=before_session,
                                student_id=person,
                                lesson_id=runtime.ids["lesson"],
                                started_at=prior_at,
                                ended_at=prior_at + timedelta(minutes=2),
                            ),
                            LessonSession(
                                id=current_session,
                                student_id=person,
                                lesson_id=runtime.ids["lesson"],
                                started_at=current_at,
                                ended_at=current_at + timedelta(minutes=2),
                            ),
                        ]
                    )
                    await session.flush()
                    session.add_all(
                        [
                            SignalEvent(
                                student_id=person,
                                session_id=current_session,
                                event_type="simplify_trigger",
                                event_data={"conceptId": str(runtime.ids["concept"])},
                                timestamp=current_at,
                            ),
                            AskNevoInteraction(
                                actor_user_id=person,
                                role="student",
                                current_page="/lesson",
                                context_ids={},
                                question_category="lesson_help",
                                created_at=current_at,
                            ),
                            ConceptReviewEvidence(
                                student_id=person,
                                concept_id=runtime.ids["concept"],
                                session_id=before_session,
                                outcome="first_time",
                                recorded_at=prior_at,
                                schedule_snapshot={
                                    "lastReview": prior_at.isoformat(),
                                    "reviewCount": 1,
                                    "applied": True,
                                },
                            ),
                            ConceptReviewEvidence(
                                student_id=person,
                                concept_id=runtime.ids["concept"],
                                session_id=current_session,
                                outcome="first_time",
                                recorded_at=current_at,
                                schedule_snapshot={
                                    "lastReview": current_at.isoformat(),
                                    "reviewCount": 2,
                                    "applied": True,
                                },
                            ),
                            StudentConceptScheduling(
                                student_id=person,
                                concept_id=runtime.ids["concept"],
                                stability=1,
                                difficulty=5,
                                last_review=current_at,
                                review_count=2,
                                next_review_due=UNTIL - timedelta(days=1),
                            ),
                        ]
                    )
            async with runtime.sessions() as session:
                return await report.build_intervention_retention_report(
                    session, since=SINCE, until=UNTIL, school_id=runtime.ids["school"]
                )

        result = run(seed_and_report())
        assert mechanic(result)["takenSignals"] == 5
        assert mechanic(result, "ask_nevo")["takenSignals"] == 5
        retention = school(result)["retention"]
        assert retention["returnsObserved"] == 5
        assert retention["weekReturns"]["independentRecall"] == 5
        assert retention["initialEvidence"] == 0
        assert retention["currentSchedule"]["due"] == 5
        encoded = json.dumps(result)
        assert "Private name" not in encoded
        assert all(str(person) not in encoded for person in people)
    finally:
        generator.close()


def test_related_format_rows_cannot_reveal_a_suppressed_destination_by_subtraction():
    people = [uuid4() for _ in range(6)]
    observations = [
        report.Observation(person, "school", "format_engine", "offered", SINCE) for person in people
    ]
    observations += [
        report.Observation(person, "school", "picture", "offered", SINCE) for person in people[:5]
    ]
    observations.append(report.Observation(people[5], "school", "listen", "offered", SINCE))
    result = assembled(observations)
    assert school(result)["interventions"]["suppressed"] is True
    assert mechanic(result, "format_engine")["offeredSignals"] is None
    assert mechanic(result, "picture")["offeredSignals"] is None
    assert mechanic(result, "listen")["offeredSignals"] is None
