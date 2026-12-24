"""Affect evidence and later learning are observational, bounded and private."""

import asyncio
import json
import os
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from nevo.ops import affect_scaffold_report as report

SINCE = datetime(2026, 12, 1, tzinfo=UTC)
UNTIL = datetime(2026, 12, 23, tzinfo=UTC)
AS_OF = datetime(2026, 12, 24, tzinfo=UTC)


def assembled(
    decisions=(),
    activities=(),
    scaffolds=(),
    changes=(),
    active=(),
    profiles=(),
    followups=(),
    *,
    until=UNTIL,
    as_of=AS_OF,
    route="all",
):
    return report.assemble_report(
        list(decisions),
        list(activities),
        list(scaffolds),
        list(changes),
        list(active),
        list(profiles),
        list(followups),
        since=SINCE,
        until=until,
        as_of=as_of,
        route=route,
    )


def school(body):
    return next(row for row in body["routes"] if row["route"] == "school")


def affect(body, state="frustration"):
    return next(row for row in school(body)["affect"]["states"] if row["state"] == state)


def people(number=5):
    return [uuid4() for _ in range(number)]


def decisions_for(persons, concept=None, state="frustration", at=SINCE):
    return [
        report.Decision(
            person,
            "school",
            uuid4(),
            at,
            "simplify",
            [
                {
                    "category": "affect",
                    "name": state,
                    "conceptId": str(concept) if concept else None,
                    "private": "Never expose this raw payload",
                }
            ],
        )
        for person in persons
    ]


def test_empty_capture_is_unknown_and_struck_state_is_absent():
    body = assembled()
    assert affect(body)["decisions"] is None
    assert school(body)["scaffolds"]["masteryHeldAfterFading"] is None
    assert school(body)["accommodations"]["changes"][0]["evidenceLinks"] is None
    assert "anxiety" not in json.dumps(body).lower()
    assert "total" not in body


def test_proxy_signals_do_not_become_detected_affect():
    rows = [
        report.Decision(
            person,
            "school",
            uuid4(),
            SINCE,
            "expand",
            [
                {"category": "engagement", "name": "engagement_above_baseline"},
                {"category": "comprehension", "name": "comprehension_drop"},
                {"category": "affect", "name": "anxiety"},
            ],
        )
        for person in people()
    ]
    body = assembled(rows)
    assert all(row["status"] == "no_evidence" for row in school(body)["affect"]["states"])
    assert "anxiety" not in json.dumps(body)


@pytest.mark.parametrize("category", ["affective", "emotion", "emotional_state"])
def test_uncontracted_categories_do_not_become_retained_engine_evidence(category):
    rows = [
        report.Decision(
            person,
            "school",
            uuid4(),
            SINCE,
            "simplify",
            [{"category": category, "name": "frustration"}],
        )
        for person in people()
    ]
    assert affect(assembled(rows))["status"] == "no_evidence"


def test_exact_named_evidence_pairs_only_strictly_later_same_concept_and_route():
    persons, concept = people(), uuid4()
    decisions = decisions_for(persons, concept)
    later = [
        report.FollowUp(
            person, "school", concept, SINCE + timedelta(days=1), "working", "reached", "knowledge"
        )
        for person in persons
    ]
    later += [
        report.FollowUp(
            person, "school", uuid4(), SINCE + timedelta(hours=1), "working", "reached", "knowledge"
        )
        for person in persons
    ]
    later += [
        report.FollowUp(person, "individual", concept, SINCE, "working", "reached")
        for person in persons
    ]
    body = assembled(decisions, followups=later)
    row = affect(body)
    assert row["decisions"] == row["subsequentEvidence"] == row["newlyReachedAfter"] == 5
    assert row["actions"]["simplify"] == 5
    assert row["learnerReports"] is None
    encoded = json.dumps(body)
    assert "Never expose" not in encoded
    assert str(persons[0]) not in encoded and str(concept) not in encoded


def test_missing_concept_context_does_not_become_zero_improvement():
    row = affect(assembled(decisions_for(people())))
    assert row["withoutConcept"] == 5
    assert row["subsequentEvidence"] is None
    assert row["newlyReachedAfter"] is None


def test_many_events_from_four_people_still_do_not_clear_the_floor():
    rows = decisions_for(people(4)) * 20
    row = affect(assembled(rows))
    assert row["status"] == "suppressed"
    assert row["decisions"] is None
    assert set(row["actions"].values()) == {None}


def test_small_action_cell_suppresses_the_entire_affect_family():
    persons = people(6)
    decisions = decisions_for(persons)
    decisions[0] = report.Decision(
        persons[0], "school", decisions[0].session, SINCE, "expand", decisions[0].triggers
    )
    decisions += decisions_for(people(), state="confusion")
    body = assembled(decisions)
    assert affect(body)["decisions"] is None
    assert affect(body, "confusion")["decisions"] is None
    assert school(body)["affect"]["suppressed"] is True


def test_self_report_is_distinct_from_engine_detection_and_response_is_only_associated():
    persons, concept = people(), uuid4()
    activities, decisions = [], []
    for person in persons:
        sitting = uuid4()
        activities.append(
            report.Activity(
                person, "school", sitting, SINCE, "feeling_checkin", concept, "confused"
            )
        )
        decisions.append(
            report.Decision(person, "school", sitting, SINCE + timedelta(minutes=1), "slower", [])
        )
    row = affect(assembled(decisions, activities), "confusion")
    assert row["learnerReports"] == row["responseObserved"] == 5
    assert row["decisions"] is None
    assert row["actions"]["slower"] == 5


def test_future_term_end_does_not_close_still_pending_follow_up():
    persons, concept = people(), uuid4()
    now = SINCE + timedelta(days=1)
    body = assembled(decisions_for(persons, concept), until=UNTIL, as_of=now)
    assert affect(body)["followUpPending"] == 5
    assert affect(body)["noSubsequentEvidence"] == 0
    assert body["coverage"]["observedUntil"] == now.isoformat()


def test_future_window_preserves_current_snapshot_without_zero_period_changes():
    now = SINCE - timedelta(days=1)
    active = [
        report.Active(person, "school", "reading", now - timedelta(days=2)) for person in people()
    ]
    body = assembled(active=active, as_of=now)
    row = school(body)["accommodations"]["changes"][0]
    assert row["activeNow"] == 5
    assert row["medianActiveDurationDays"] == 2
    assert row["added"] is None and row["removed"] is None
    assert row["withMultiLessonEvidence"] is None
    assert body["coverage"]["periodStatus"] == "awaiting_period"
    assert school(body)["scaffolds"]["status"] == "awaiting_period"


def test_boredom_offers_are_not_applied_harder_work_or_both_responses():
    persons, concept = people(), uuid4()
    decisions = decisions_for(persons, concept, "boredom")
    signals = [
        report.Activity(
            person,
            "school",
            decision.session,
            SINCE + timedelta(minutes=1),
            "step_up_offered",
            concept,
        )
        for person, decision in zip(persons, decisions, strict=True)
    ]
    row = affect(assembled(decisions, signals), "boredom")["boredomResponse"]
    assert row["harderWork"] == 0
    assert row["scaffoldWithdrawal"] is None and row["bothObserved"] is None


def test_boredom_acceptance_and_continued_activity_are_observations_not_linked_withdrawal():
    persons, concept = people(), uuid4()
    decisions = decisions_for(persons, concept, "boredom")
    signals = []
    for person, decision in zip(persons, decisions, strict=True):
        signals += [
            report.Activity(
                person,
                "school",
                decision.session,
                SINCE + timedelta(minutes=1),
                "step_up_accepted",
                concept,
            ),
            report.Activity(
                person,
                "school",
                decision.session,
                SINCE + timedelta(minutes=2),
                "comprehension_response",
                concept,
            ),
        ]
    logs = [
        report.Scaffold(
            person,
            "school",
            concept,
            SINCE + timedelta(minutes=1),
            "full_support",
            "partial_support",
        )
        for person in persons
    ]
    row = affect(assembled(decisions, signals, logs), "boredom")["boredomResponse"]
    assert row["harderWork"] == row["continuedEngagement"] == row["sameConceptFadingLater"] == 5
    assert row["bothObserved"] is None


@pytest.mark.parametrize("baseline_level", [None, "application", "knowledge"])
def test_scaffold_retention_needs_an_earlier_reached_baseline_on_the_same_observed_level(
    baseline_level,
):
    persons, concept = people(), uuid4()
    at = SINCE + timedelta(days=1)
    logs = [
        report.Scaffold(person, "school", concept, at, "partial_support", "hints_only")
        for person in persons
    ]
    followups = [
        report.FollowUp(
            person, "school", concept, at + timedelta(days=1), "reached", "reached", "knowledge"
        )
        for person in persons
    ]
    if baseline_level:
        followups += [
            report.FollowUp(
                person,
                "school",
                concept,
                SINCE - timedelta(days=1),
                "working",
                "reached",
                baseline_level,
            )
            for person in persons
        ]
    row = school(assembled(scaffolds=logs, followups=followups))["scaffolds"]
    assert row["reachedAtNextObservedCheck"] == 5
    assert row["masteryHeldAfterFading"] is None
    assert row["targetLevelLinked"] is False
    if baseline_level == "knowledge":
        assert row["previouslyReachedLevelHeldAfterFading"] == 5
    else:
        assert row["previouslyReachedLevelHeldAfterFading"] is None
        assert row["priorReachedBaselineUnavailable"] == 5


def test_a_reached_baseline_at_the_same_timestamp_does_not_establish_prior_order():
    persons, concept = people(), uuid4()
    logs = [
        report.Scaffold(person, "school", concept, SINCE, "full_support", "partial_support")
        for person in persons
    ]
    evidence = [
        report.FollowUp(person, "school", concept, SINCE, "working", "reached", "knowledge")
        for person in persons
    ]
    evidence += [
        report.FollowUp(
            person, "school", concept, SINCE + timedelta(days=1), "reached", "reached", "knowledge"
        )
        for person in persons
    ]
    row = school(assembled(scaffolds=logs, followups=evidence))["scaffolds"]
    assert row["previouslyReachedLevelHeldAfterFading"] is None


def test_accommodation_duration_uses_prior_added_record_and_current_state_is_separate():
    persons = people()
    changes = [
        report.Change(
            person, "school", "reading", "removed", SINCE, 5, "added", SINCE - timedelta(days=8)
        )
        for person in persons
    ]
    active = [
        report.Active(person, "school", "reading", AS_OF - timedelta(days=2)) for person in persons
    ]
    row = school(assembled(changes=changes, active=active))["accommodations"]["changes"][0]
    assert row["removed"] == row["withMultiLessonEvidence"] == row["activeNow"] == 5
    assert row["medianCompletedDurationDays"] == 8
    assert row["medianActiveDurationDays"] == 2
    assert row["evidenceLinks"] is None


def test_missing_accommodation_history_is_not_zero_days_and_counts_are_only_summary_evidence():
    changes = [
        report.Change(person, "school", "reading", "removed", SINCE, None) for person in people()
    ]
    row = school(assembled(changes=changes))["accommodations"]["changes"][0]
    assert row["durationHistoryUnavailable"] == row["withoutLessonCount"] == 5
    assert row["medianCompletedDurationDays"] is None
    assert row["medianObservedLessons"] is None


def test_small_accommodation_partition_hides_other_overlapping_accommodation_totals():
    changes = [report.Change(person, "school", "reading", "added", SINCE, 5) for person in people()]
    changes += [report.Change(uuid4(), "school", "attention", "added", SINCE, 5)]
    body = school(assembled(changes=changes))["accommodations"]
    assert body["suppressed"] is True
    assert body["changes"][0]["added"] is None


def test_slow_profile_event_counts_are_not_presented_as_cross_session_links():
    profiles = [report.ProfileChange(person, "school", SINCE, 10) for person in people()]
    row = school(assembled(profiles=profiles))["slowProfileHistory"]
    assert row["recordedChanges"] == row["withObservedEventCount"] == 5
    assert row["supportingSessionLinks"] is None


class Session:
    def __init__(self, sources=None):
        self.sources = list(sources or [[] for _ in range(8)])
        self.statements = []

    async def execute(self, statement):
        self.statements.append(statement)
        rows = self.sources.pop(0)
        return SimpleNamespace(mappings=lambda: SimpleNamespace(all=lambda: rows))


async def test_query_path_is_bounded_and_empty_sources_are_not_fabricated():
    session = Session()
    body = await report.build_affect_scaffold_report(session, since=SINCE, until=UNTIL)
    assert len(session.statements) == 8
    assert affect(body)["status"] == "no_evidence"
    assert "student" not in json.dumps(body)


async def test_source_limit_never_returns_truncated_counts():
    with pytest.raises(ValueError, match="report_row_limit_exceeded"):
        await report.build_affect_scaffold_report(
            Session([[{}] * (report.MAX_SOURCE_ROWS + 1)]), since=SINCE, until=UNTIL
        )


@pytest.mark.parametrize(
    "since,until,route",
    [
        (SINCE.replace(tzinfo=None), UNTIL, "all"),
        (UNTIL, SINCE, "all"),
        (SINCE, SINCE + timedelta(days=367), "all"),
        (SINCE, UNTIL, "invalid"),
    ],
)
async def test_invalid_reporting_scope_is_rejected(since, until, route):
    with pytest.raises(ValueError):
        await report.build_affect_scaffold_report(Session(), since=since, until=until, route=route)


@pytest.mark.integration
def test_real_sql_preserves_prior_baselines_scopes_and_synthetic_exclusion():
    url = os.getenv("NEVO_RUNTIME_TEST_DATABASE_URL", "")
    if not url:
        pytest.skip("Explicit disposable local database required")
    from sqlalchemy.engine import make_url
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    from nevo.db.models.account import Class, School, StudentClassEnrollment, User
    from nevo.db.models.content import Lesson
    from nevo.db.models.frontend_support import Concept
    from nevo.db.models.learning_support import AccommodationChange
    from nevo.db.models.mastery import ScaffoldProblemLog
    from nevo.db.models.mastery_evidence import MasteryTransitionEvidence
    from nevo.db.models.signal_event import AdaptationDecision, LessonSession

    parsed = make_url(url)
    assert parsed.host in {"localhost", "127.0.0.1"}
    assert parsed.database == "nevo_adaptation_tests"

    async def scenario():
        engine = create_async_engine(url, poolclass=NullPool)
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with sessions.begin() as session:
                school_row = School(
                    name="Affect report test",
                    school_code=uuid4().hex[:8],
                    school_url_slug=uuid4().hex,
                    auth_method="email_password",
                )
                session.add(school_row)
                await session.flush()
                group = Class(school_id=school_row.id, name="Report class")
                teacher = User(
                    school_id=school_row.id, role="teacher", auth_method="email_password"
                )
                session.add_all([group, teacher])
                await session.flush()
                lesson = Lesson(
                    school_id=school_row.id,
                    created_by_user_id=teacher.id,
                    title="Private lesson",
                    source_type="text",
                    status="completed",
                )
                session.add(lesson)
                await session.flush()
                concept = Concept(
                    school_id=school_row.id, lesson_id=lesson.id, name="Private concept"
                )
                session.add(concept)
                persons = [
                    User(
                        school_id=school_row.id,
                        role="student",
                        auth_method="pin",
                        first_name="Private learner",
                        synthetic=index == 5,
                    )
                    for index in range(6)
                ]
                session.add_all(persons)
                await session.flush()
                for person in persons:
                    session.add(StudentClassEnrollment(student_id=person.id, class_id=group.id))
                    sitting = LessonSession(
                        id=uuid4(), student_id=person.id, lesson_id=lesson.id, started_at=SINCE
                    )
                    session.add(sitting)
                    await session.flush()
                    session.add(
                        AdaptationDecision(
                            id=uuid4(),
                            student_id=person.id,
                            session_id=sitting.id,
                            lesson_id=lesson.id,
                            action="simplify",
                            confidence=0.8,
                            trigger_signals=[
                                {
                                    "category": "affect",
                                    "name": "frustration",
                                    "conceptId": str(concept.id),
                                    "private": "Private payload",
                                }
                            ],
                            created_at=SINCE,
                        )
                    )
                    session.add(
                        ScaffoldProblemLog(
                            student_id=person.id,
                            concept_id=concept.id,
                            problem_id=uuid4().hex,
                            scaffold_intensity="partial_support",
                            next_scaffold_intensity="hints_only",
                            outcome="correct",
                            hint_count=0,
                            level_changed=True,
                            created_at=SINCE + timedelta(days=1),
                        )
                    )
                    for at, action in (
                        (SINCE - timedelta(days=10), "added"),
                        (SINCE + timedelta(days=1), "removed"),
                    ):
                        session.add(
                            AccommodationChange(
                                student_id=person.id,
                                accommodation="reading",
                                action=action,
                                prompted_by="recorded_pattern",
                                observed_over_lessons=5,
                                occurred_at=at,
                            )
                        )
                    for at in (SINCE - timedelta(days=1), SINCE + timedelta(days=2)):
                        session.add(
                            MasteryTransitionEvidence(
                                student_id=person.id,
                                attempt_id=uuid4(),
                                lesson_id=lesson.id,
                                session_id=sitting.id,
                                concept_id=concept.id,
                                question_id="check",
                                source="checkpoint",
                                route="school",
                                school_id=school_row.id,
                                class_ids=[str(group.id)],
                                synthetic=person.synthetic,
                                occurred_at=at,
                                evidence_version=1,
                                question_version="a" * 64,
                                started_from_seed=False,
                                mastery_before={},
                                mastery_after={},
                                mastery_level="knowledge",
                                level_status="collected",
                                level_before={"state": "reached"},
                                level_after={"state": "reached"},
                                collection_context={},
                                attempt_context={},
                            )
                        )
                school_id, class_id = school_row.id, group.id
                private_ids = [str(person.id) for person in persons]
            async with sessions() as session:
                body = await report.build_affect_scaffold_report(
                    session,
                    since=SINCE,
                    until=UNTIL,
                    route="school",
                    school_id=school_id,
                    class_id=class_id,
                )
                other = await report.build_affect_scaffold_report(
                    session, since=SINCE, until=UNTIL, school_id=uuid4()
                )
            assert affect(body)["decisions"] == 5
            assert affect(body)["subsequentEvidence"] == 5
            assert school(body)["scaffolds"]["previouslyReachedLevelHeldAfterFading"] == 5
            row = school(body)["accommodations"]["changes"][0]
            assert row["removed"] == 5
            assert row["medianCompletedDurationDays"] == 11
            assert affect(other)["decisions"] is None
            encoded = json.dumps(body)
            assert not any(value in encoded for value in private_ids)
            assert "Private" not in encoded
        finally:
            await engine.dispose()

    asyncio.run(scenario())
