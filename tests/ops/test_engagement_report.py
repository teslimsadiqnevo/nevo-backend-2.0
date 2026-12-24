"""Recorded effort never invents active time or upgrades client timing claims."""

import asyncio
import json
import os
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import make_url

from nevo.ops import engagement_report as report

SINCE = datetime(2026, 12, 1, tzinfo=UTC)
UNTIL = datetime(2026, 12, 23, tzinfo=UTC)
AS_OF = datetime(2026, 12, 24, tzinfo=UTC)


def sitting(person, **extra):
    return {
        "student": person,
        "route": "school",
        "session": uuid4(),
        "started_at": SINCE,
        "ended_at": SINCE + timedelta(minutes=10),
        "completion_status": "completed",
        "verified_complete_at": None,
        "prior_started_at": None,
        "prior_lesson_started_at": None,
        "exit_position": None,
        **extra,
    }


def signal(row, **extra):
    return {
        "student": row["student"],
        "route": row["route"],
        "session": row["session"],
        "at": SINCE + timedelta(seconds=15),
        "type": "time_on_segment",
        "data": {"durationMs": 12000},
        **extra,
    }


def assembled(
    sessions=(), attempts=(), signals=(), progress=(), *, as_of=AS_OF, since=SINCE, until=UNTIL
):
    return report._assemble_report(
        list(sessions),
        list(attempts),
        list(signals),
        list(progress),
        since=since,
        until=until,
        as_of=as_of,
    )


def school(body):
    return next(row for row in body["routes"] if row["route"] == "school")


def cohort(n=5, **extra):
    return [sitting(uuid4(), **extra) for _ in range(n)]


def test_no_capture_is_unknown_and_does_not_report_zero_active_time():
    body = assembled()
    assert "total" not in body
    assert school(body)["sessions"]["started"] is None
    assert school(body)["timing"]["activeStudySeconds"] is None
    assert school(body)["timing"]["firstQuestionPresentationLatency"] is None


def test_per_lesson_wallclock_groups_are_distinct_and_small_groups_are_not_exposed():
    first, second, small = uuid4(), uuid4(), uuid4()
    rows = cohort(lesson=first) + cohort(lesson=second)
    breakdown = school(assembled(rows))["sessions"]["lessonBreakdown"]
    assert breakdown["status"] == "observed"
    assert {row["lessonId"] for row in breakdown["groups"]} == {str(first), str(second)}
    assert all(row["sessions"] == 5 for row in breakdown["groups"])
    assert all(row["wallClockSeconds"]["median"] == 600 for row in breakdown["groups"])
    body = school(assembled(rows + cohort(1, lesson=small)))["sessions"]
    assert body["started"] == 11
    assert body["lessonBreakdown"] == {"status": "suppressed", "groups": []}
    assert str(first) not in json.dumps(body) and str(small) not in json.dumps(body)


def test_missing_lesson_reference_cannot_become_an_untrusted_label():
    body = school(assembled(cohort(lesson="Private lesson label")))["sessions"]
    assert body["lessonBreakdown"] == {"status": "unavailable", "groups": []}
    assert "Private" not in json.dumps(body)


def test_current_declared_completion_is_distinct_from_verified():
    rows = cohort()
    body = school(assembled(rows))["sessions"]
    assert body["started"] == body["declaredCompleted"] == 5
    assert body["verifiedCompleted"] == 0
    assert body["wallClockSeconds"]["median"] == 600


def test_missing_end_is_unknown_not_abandoned_or_active():
    rows = cohort(ended_at=None, completion_status="in_progress")
    body = school(assembled(rows))
    assert body["sessions"]["missingEnd"] == 5
    assert body["sessions"]["openAtObservedCutoff"] == 5
    assert body["sessions"]["explicitExits"] == 0
    assert body["sessions"]["wallClockSeconds"]["median"] is None
    assert body["timing"]["activeStudySeconds"] is None


def test_small_completion_cell_hides_its_total_and_complement():
    rows = cohort(6)
    rows[0]["verified_complete_at"] = SINCE + timedelta(minutes=10)
    body = school(assembled(rows))["sessions"]
    assert body["suppressed"] is True
    assert body["started"] is body["verifiedCompleted"] is body["declaredCompleted"] is None
    assert body["wallClockSeconds"]["count"] is None


def test_invalid_negative_session_duration_is_not_published():
    rows = cohort(ended_at=SINCE - timedelta(seconds=1), completion_status="exited")
    body = school(assembled(rows))
    assert body["sessions"]["invalidSessionTiming"] == 5
    assert body["sessions"]["wallClockSeconds"]["median"] is None
    assert body["dropOff"]["historicalSessionExitPositions"] == []


def test_no_raw_exit_text_or_learner_ids_escape():
    rows = cohort(completion_status="exited", exit_position="private learner name")
    body = assembled(rows)
    assert school(body)["dropOff"]["historicalSessionExitPositions"] == [
        {"position": "unclassified", "count": 5}
    ]
    encoded = json.dumps(body)
    assert "private learner name" not in encoded
    assert all(str(row["student"]) not in encoded for row in rows)


def test_current_cursor_is_not_presented_as_historical_exit():
    rows = cohort()
    cursors = [
        {"student": row["student"], "route": "school", "segment_position": 3} for row in rows
    ]
    body = school(assembled(rows, progress=cursors))["dropOff"]
    assert body["currentExitPositions"] == [{"position": "3", "count": 5}]
    assert body["historicalSessionExitPositions"] == []


def test_small_position_group_hides_all_positions():
    rows = cohort(6, completion_status="exited", exit_position="3")
    rows[0]["exit_position"] = "4"
    body = school(assembled(rows))["dropOff"]
    assert body["status"] == "suppressed"
    assert body["historicalSessionExitPositions"] == []


def test_return_intervals_use_prior_starts_without_claiming_active_time():
    rows = cohort(
        prior_started_at=SINCE - timedelta(days=1),
        prior_lesson_started_at=SINCE - timedelta(days=2),
    )
    body = school(assembled(rows))["sessions"]
    assert body["returnIntervalsSeconds"]["median"] == 86400
    assert body["repeatLessonVisits"] == 5
    assert "between recorded" in body["returnIntervalsSeconds"]["basis"]


def test_client_claimed_adjustment_is_not_verified():
    rows = cohort()
    events = [
        signal(
            row, data={"durationMs": 12000, "awayTimeExcluded": True, "focusTimingVerified": True}
        )
        for row in rows
    ]
    body = school(assembled(rows, signals=events))["timing"]
    assert body["clientSectionSeconds"]["median"] == 12
    assert body["verifiedAdjustedSectionSeconds"]["status"] == "unavailable"
    assert body["verifiedAdjustedSectionSeconds"]["median"] is None


@pytest.mark.parametrize(
    "bad",
    [True, -1, float("nan"), float("inf"), "12000", None, pytest.param(10**500, id="overflow")],
)
def test_invalid_client_timing_is_not_converted_to_zero_or_real_effort(bad):
    rows = cohort()
    events = [signal(row, data={"durationMs": bad}) for row in rows]
    body = school(assembled(rows, signals=events))["timing"]
    assert body["invalidSamples"] == 5
    assert body["clientSectionSeconds"]["median"] is None


def test_away_timing_unestablished_is_unknown_even_when_duration_is_zero():
    rows = cohort()
    events = [signal(row, data={"durationMs": 0, "awayTimingUnestablished": True}) for row in rows]
    body = school(assembled(rows, signals=events))["timing"]
    assert body["recordedSectionSamples"] == 0
    assert body["invalidSamples"] == 5
    assert body["clientSectionSeconds"]["count"] is None


def test_exact_retry_observations_are_deduplicated_conservatively():
    rows = cohort()
    events = [signal(row) for row in rows]
    body = school(assembled(rows, signals=events + events))["timing"]
    assert body["duplicateSamples"] == 5
    assert body["recordedSectionSamples"] == 5


def test_section_groups_require_authoritative_same_lesson_metadata():
    rows = cohort()
    lesson_id, section_id = uuid4(), uuid4()
    events = [signal(row, lesson=lesson_id, section=section_id, position=2) for row in rows]
    body = school(assembled(rows, signals=events))["timing"]
    assert body["sections"] == [
        {
            "lessonId": str(lesson_id),
            "sectionId": str(section_id),
            "position": 2,
            "status": "observed",
            "suppressed": False,
            "samples": 5,
            "medianSeconds": 12,
        }
    ]
    assert body["unmappedSectionSamples"] == 0


def test_one_small_section_suppresses_pooled_totals_and_sections():
    rows = cohort(6)
    lesson_id, section_id = uuid4(), uuid4()
    events = [signal(row, lesson=lesson_id, section=section_id, position=2) for row in rows]
    events[0]["section"] = uuid4()
    body = school(assembled(rows, signals=events))["timing"]
    assert body["suppressed"] is True
    assert body["sections"] == []
    assert body["recordedSectionSamples"] is None
    assert body["clientSectionSeconds"]["median"] is None


def test_first_correct_has_session_start_basis_not_question_presentation():
    rows = cohort()
    attempts = [
        {
            "student": row["student"],
            "route": "school",
            "session": row["session"],
            "submitted_at": SINCE + timedelta(seconds=10),
        }
        for row in rows
    ]
    body = school(assembled(rows, attempts))["timing"]
    assert body["firstCorrectFromSessionStartSeconds"]["median"] == 10
    assert body["firstQuestionPresentationLatency"] is None
    assert body["sessionsWithoutRecordedOnlineVerifiedCorrect"] == 0


def test_offline_reconciliation_is_not_answer_response_latency():
    rows = cohort()
    attempts = [
        {
            "student": row["student"],
            "route": "school",
            "session": row["session"],
            "submitted_at": SINCE + timedelta(hours=1),
            "offline_marked": True,
        }
        for row in rows
    ]
    body = school(assembled(rows, attempts))["timing"]
    assert body["firstCorrectFromSessionStartSeconds"]["median"] is None
    assert body["sessionsWithoutRecordedOnlineVerifiedCorrect"] == 5
    assert body["offlineVerifiedCorrectSamples"] == 5


def test_correct_submission_after_recorded_session_end_is_not_lesson_timing():
    rows = cohort()
    attempts = [
        {
            "student": row["student"],
            "route": "school",
            "session": row["session"],
            "submitted_at": SINCE + timedelta(minutes=11),
        }
        for row in rows
    ]
    body = school(assembled(rows, attempts))["timing"]
    assert body["firstCorrectFromSessionStartSeconds"]["median"] is None


def test_future_window_does_not_imply_future_open_or_completion_states():
    rows = cohort()
    body = assembled(rows, as_of=SINCE - timedelta(days=1))
    assert body["coverage"]["periodStatus"] == "awaiting_period"
    assert school(body)["sessions"]["status"] == "awaiting_period"
    assert school(body)["sessions"]["started"] is None


def test_partial_future_window_uses_actual_observation_cutoff():
    rows = cohort(ended_at=SINCE + timedelta(days=2))
    body = assembled(rows, as_of=SINCE + timedelta(days=1))
    assert body["observedUntil"] == (SINCE + timedelta(days=1)).isoformat()
    assert school(body)["sessions"]["declaredCompleted"] == 0
    assert school(body)["sessions"]["openAtObservedCutoff"] == 5


def test_future_starts_and_first_correct_records_are_not_observed_early():
    rows = cohort(ended_at=None)
    future_rows = cohort(started_at=SINCE + timedelta(days=2), ended_at=None)
    attempts = [
        {
            "student": row["student"],
            "route": "school",
            "session": row["session"],
            "submitted_at": SINCE + timedelta(days=2),
        }
        for row in rows
    ]
    body = school(assembled(rows + future_rows, attempts=attempts, as_of=SINCE + timedelta(days=1)))
    assert body["sessions"]["started"] == 5
    assert body["timing"]["firstCorrectFromSessionStartSeconds"]["median"] is None


async def test_wholly_future_query_does_not_read_sources():
    session = AsyncMock()
    future = datetime.now(UTC) + timedelta(days=2)
    body = await report.build_engagement_report(
        session, since=future, until=future + timedelta(days=1)
    )
    assert body["coverage"]["periodStatus"] == "awaiting_period"
    session.execute.assert_not_awaited()


async def test_query_scope_and_authoritative_attempt_requirements():
    result = MagicMock()
    result.mappings.return_value.all.return_value = []
    session = AsyncMock()
    session.execute.return_value = result
    class_id, school_id = uuid4(), uuid4()
    await report.build_engagement_report(
        session, since=SINCE, until=UNTIL, school_id=school_id, class_id=class_id
    )
    assert session.execute.await_count == 4
    sql = [
        str(call.args[0].compile(dialect=postgresql.dialect()))
        for call in session.execute.await_args_list
    ]
    assert all(
        "users.synthetic IS false" in query and "schools.synthetic IS false" in query
        for query in sql
    )
    assert all("student_class_enrollments.class_id" in query for query in sql)
    assert "lag(lesson_sessions.started_at)" in sql[0]
    assert "server_verified_at IS NOT NULL" in sql[1]
    assert "lesson_segments.lesson_id" in sql[2]
    assert "CAST(lesson_segments.id AS TEXT)" in sql[2]
    assert "lesson_progress.status" in sql[3]


async def test_source_limit_does_not_publish_partial_metrics(monkeypatch):
    monkeypatch.setattr(report, "MAX_ROWS", 2)
    result = MagicMock()
    result.mappings.return_value.all.return_value = [{}, {}, {}]
    session = AsyncMock()
    session.execute.return_value = result
    with pytest.raises(ValueError, match="report_row_limit_exceeded"):
        await report.build_engagement_report(session, since=SINCE, until=UNTIL)


@pytest.mark.parametrize(
    "route,since,until",
    [
        ("bad", SINCE, UNTIL),
        ("all", SINCE.replace(tzinfo=None), UNTIL),
        ("all", UNTIL, SINCE),
        ("all", SINCE, SINCE + timedelta(days=367)),
    ],
)
async def test_invalid_inputs_are_rejected(route, since, until):
    session = AsyncMock()
    with pytest.raises(ValueError):
        await report.build_engagement_report(session, since=since, until=until, route=route)
    session.execute.assert_not_awaited()


@pytest.mark.integration
def test_real_sql_preserves_scope_history_section_mapping_and_synthetic_exclusion():
    import asyncpg
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    from nevo.db import models  # noqa: F401
    from nevo.db.base import Base
    from nevo.db.models.account import Class, School, StudentClassEnrollment, User
    from nevo.db.models.content import ContentParseRun, Lesson, LessonSegment
    from nevo.db.models.product import LessonProgress, LessonQuestionAttempt
    from nevo.db.models.signal_event import LessonSession, SignalEvent

    url = os.getenv("NEVO_RUNTIME_TEST_DATABASE_URL", "")
    if not url:
        pytest.skip("Explicit disposable PostgreSQL required")
    parsed = make_url(url)
    assert parsed.host in {"localhost", "127.0.0.1"}
    assert parsed.database == "nevo_adaptation_tests"
    name = "nevo_engagement_tests_" + uuid4().hex[:10]
    admin = parsed.set(database="postgres", drivername="postgresql").render_as_string(
        hide_password=False
    )
    engine = create_async_engine(parsed.set(database=name), poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def scenario():
        connection = await asyncpg.connect(admin)
        try:
            await connection.execute(f'CREATE DATABASE "{name}"')
        finally:
            await connection.close()
        try:
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
            school_id, class_id, teacher, lesson_id, parse_id, section_id = [
                uuid4() for _ in range(6)
            ]
            people = [uuid4() for _ in range(6)]
            async with sessions.begin() as session:
                session.add(
                    School(
                        id=school_id,
                        name="Engagement test school",
                        school_code=uuid4().hex[:8],
                        school_url_slug=uuid4().hex,
                        synthetic=False,
                    )
                )
                await session.flush()
                session.add(Class(id=class_id, school_id=school_id, name="Test class"))
                session.add(
                    User(
                        id=teacher,
                        school_id=school_id,
                        role="teacher",
                        auth_method="email_password",
                        status="active",
                        first_name="Teacher",
                    )
                )
                for index, person in enumerate(people):
                    session.add(
                        User(
                            id=person,
                            school_id=school_id,
                            role="student",
                            account_type="school",
                            synthetic=index == 5,
                            status="active",
                            auth_method="pin",
                            first_name="Private learner name",
                        )
                    )
                await session.flush()
                session.add_all(
                    [
                        StudentClassEnrollment(student_id=person, class_id=class_id)
                        for person in people
                    ]
                )
                session.add(
                    Lesson(
                        id=lesson_id,
                        school_id=school_id,
                        created_by_user_id=teacher,
                        title="Private lesson title",
                        source_type="text",
                        status="completed",
                    )
                )
                await session.flush()
                session.add(
                    ContentParseRun(
                        id=parse_id,
                        lesson_id=lesson_id,
                        requested_by_user_id=teacher,
                        source_type="text",
                        status="completed",
                    )
                )
                await session.flush()
                session.add(
                    LessonSegment(
                        id=section_id,
                        lesson_id=lesson_id,
                        parse_run_id=parse_id,
                        segment_key="section",
                        sequence_order=2,
                        title="Private section title",
                        body="Private lesson text",
                        content_type="explanatory_text",
                        available_modalities=["text"],
                    )
                )
                began = SINCE + timedelta(hours=1)
                for person in people:
                    previous, current = uuid4(), uuid4()
                    session.add(
                        LessonSession(
                            id=previous,
                            student_id=person,
                            lesson_id=lesson_id,
                            started_at=SINCE - timedelta(days=1),
                            ended_at=SINCE - timedelta(hours=23),
                            completion_status="completed",
                        )
                    )
                    session.add(
                        LessonSession(
                            id=current,
                            student_id=person,
                            lesson_id=lesson_id,
                            started_at=began,
                            ended_at=began + timedelta(minutes=10),
                            completion_status="exited",
                            exit_position="2",
                        )
                    )
                    await session.flush()
                    session.add(
                        LessonQuestionAttempt(
                            student_id=person,
                            lesson_id=lesson_id,
                            session_id=current,
                            segment_id=section_id,
                            question_id="q1",
                            source="checkpoint",
                            attempt_number=1,
                            question_snapshot={},
                            answer="Private answer",
                            correct=True,
                            submitted_at=began + timedelta(seconds=10),
                            server_verified_at=began + timedelta(seconds=10),
                        )
                    )
                    session.add(
                        LessonQuestionAttempt(
                            student_id=person,
                            lesson_id=lesson_id,
                            session_id=current,
                            question_id="q-offline",
                            source="checkpoint",
                            attempt_number=1,
                            question_snapshot={},
                            answer="Private offline answer",
                            correct=True,
                            offline_marked=True,
                            submitted_at=began + timedelta(hours=1),
                            server_verified_at=began + timedelta(hours=1),
                        )
                    )
                    session.add(
                        SignalEvent(
                            student_id=person,
                            session_id=current,
                            event_type="time_on_segment",
                            timestamp=began + timedelta(seconds=20),
                            event_data={
                                "segmentId": str(section_id),
                                "durationMs": 12000,
                                "awayTimeExcluded": True,
                                "privateText": "Private answer",
                            },
                        )
                    )
                    session.add(
                        LessonProgress(
                            student_id=person,
                            lesson_id=lesson_id,
                            session_id=current,
                            status="exited",
                            segment_position=2,
                        )
                    )
            async with sessions() as session:
                body = await report.build_engagement_report(
                    session, since=SINCE, until=UNTIL, school_id=school_id, class_id=class_id
                )
                row = school(body)
                assert row["sessions"]["started"] == 5
                assert row["sessions"]["explicitExits"] == 5
                assert row["sessions"]["lessonBreakdown"]["groups"][0]["lessonId"] == str(lesson_id)
                assert row["sessions"]["returnIntervalsSeconds"]["median"] == 90000
                assert row["timing"]["firstCorrectFromSessionStartSeconds"]["median"] == 10
                assert row["timing"]["offlineVerifiedCorrectSamples"] == 5
                assert row["timing"]["clientSectionSeconds"]["median"] == 12
                assert row["timing"]["verifiedAdjustedSectionSeconds"]["median"] is None
                assert row["timing"]["sections"][0]["position"] == 2
                assert row["dropOff"]["currentExitPositions"] == [{"position": "2", "count": 5}]
                assert "Private" not in json.dumps(body)
                assert all(str(person) not in json.dumps(body) for person in people)
                wrong = await report.build_engagement_report(
                    session, since=SINCE, until=UNTIL, school_id=school_id, class_id=uuid4()
                )
                assert school(wrong)["sessions"]["started"] is None
        finally:
            await engine.dispose()
            connection = await asyncpg.connect(admin)
            try:
                await connection.execute(f'DROP DATABASE "{name}"')
            finally:
                await connection.close()

    asyncio.run(scenario())
