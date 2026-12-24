"""Outcome reports preserve evidence windows, source boundaries and small cohorts."""

import asyncio
import json
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import asyncpg
import pytest
from sqlalchemy import delete
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from nevo.ops.learning_outcomes import MAX_SOURCE_ROWS, build_mastery_report

NOW = datetime(2026, 12, 23, tzinfo=UTC)
SINCE = NOW - timedelta(days=30)


class Result:
    def __init__(self, rows):
        self.rows = rows

    def mappings(self):
        return iter(self.rows)


class Session:
    def __init__(self, current=(), events=(), steps=()):
        self.results = iter([current, events, steps])

    async def execute(self, query):
        return Result(next(self.results))


def current(student, *, route="individual", level="knowledge", state="working"):
    return {
        "student_id": student,
        "concept_id": "concept",
        "route": route,
        "level": level,
        "probability": 0.8 if state == "reached" else 0.5,
        "practice_count": 3,
        "independent": 2 if state == "reached" else 1 if state == "working" else 0,
        "supported": 0,
    }


def event(student, *, route="individual", before=None, after="working", seconds=0, version=1):
    return {
        "student_id": student,
        "concept_id": "concept",
        "route": route,
        "mastery_level": "knowledge",
        "level_before": {"state": before} if before else None,
        "level_after": {"state": after},
        "level_status": "collected",
        "evidence_version": version,
        "occurred_at": SINCE + timedelta(seconds=seconds),
    }


async def report(session, **kwargs):
    return await build_mastery_report(session, since=SINCE, until=NOW, **kwargs)


async def test_current_snapshot_and_observed_movement_have_distinct_boundaries():
    current_rows = [current(str(index), state="reached") for index in range(5)]
    events = [event(str(index)) for index in range(5)] + [
        event(str(index), before="working", after="reached", seconds=60) for index in range(5)
    ]
    body = await report(Session(current_rows, events))
    individual = body["routes"]["individual"]
    assert individual["current"]["levels"]["knowing_and_understanding"]["reached"] == 5
    assert individual["current"]["levels"]["application"]["no_evidence"] == 5
    assert individual["movement"]["newlyReached"] == 5
    assert individual["movement"]["timeToReachSeconds"]["median"] == 60
    assert body["coverage"]["historicalSnapshotsAvailable"] is False
    assert body["total"]["movement"]["updates"] == 10


async def test_old_baselines_are_censored_and_unknown_versions_are_not_counted_as_progress():
    events = [event(str(index), before="working", after="reached") for index in range(5)]
    body = await report(Session(events=events))
    movement = body["routes"]["individual"]["movement"]
    assert movement["newlyReached"] == 5
    assert movement["historyCoverage"]["censored"] == 5
    assert movement["timeToReachSeconds"]["count"] is None
    body = await report(Session(events=[event(str(index), version=2) for index in range(5)]))
    individual = body["routes"]["individual"]
    assert individual["eligibility"]["counts"] == {"unsupported_evidence_version": 5}
    assert individual["movement"]["status"] == "no_level_evidence"


async def test_ignored_no_evidence_answers_do_not_start_the_time_to_reach_clock():
    events = [event(str(index), after="no_evidence") for index in range(5)]
    events += [
        event(str(index), before="no_evidence", after="working", seconds=60) for index in range(5)
    ]
    events += [
        event(str(index), before="working", after="reached", seconds=120) for index in range(5)
    ]
    body = await report(Session(events=events))
    assert body["routes"]["individual"]["movement"]["timeToReachSeconds"]["median"] == 60


async def test_small_route_is_suppressed_together_with_the_total():
    rows = [current(f"individual-{index}") for index in range(5)] + [
        current(f"school-{index}", route="school") for index in range(4)
    ]
    body = await report(Session(rows))
    assert body["routes"]["individual"]["learnerCount"] == 5
    assert body["routes"]["school"]["status"] == "suppressed"
    assert body["routes"]["school"]["learnerCount"] is None
    assert body["total"]["current"] is None
    assert body["total"]["learnerCount"] is None


async def test_sparse_state_cells_cannot_be_recovered_from_route_totals():
    rows = [current(str(index), state="reached" if index == 0 else "working") for index in range(5)]
    body = await report(Session(rows))
    levels = body["routes"]["individual"]["current"]["levels"]["knowing_and_understanding"]
    assert levels["reached"] is None and levels["working"] is None
    assert body["total"]["current"]["status"] == "suppressed"


async def test_movement_uses_its_own_sample_floor_and_complementary_route_suppression():
    rows = [current(str(index)) for index in range(5)] + [
        current(f"school-{index}", route="school") for index in range(5)
    ]
    events = [event(str(index)) for index in range(2)] + [
        event(f"school-{index}", route="school") for index in range(5)
    ]
    body = await report(Session(rows, events))
    assert body["routes"]["individual"]["movement"]["status"] == "suppressed"
    assert body["total"]["movement"]["status"] == "suppressed"
    assert body["total"]["eligibility"]["status"] == "suppressed"


def step(student, *, number=1, correct=False, version="snapshot:one"):
    return {
        "student_id": student,
        "session_id": student,
        "route": "individual",
        "lesson_id": "lesson",
        "segment_id": None,
        "question_id": "step-1",
        "version": version,
        "concept_id": None,
        "mini_step": True,
        "attempt_number": number,
        "correct": correct,
    }


async def test_step_journeys_distinguish_wrong_first_from_eventual_success_and_carryover():
    steps = [step(str(index)) for index in range(5)] + [
        step(str(index), number=2, correct=True) for index in range(5)
    ]
    body = await report(Session(steps=steps))
    (ranked,) = body["steps"]
    assert ranked["attempts"] == 10
    assert ranked["learnerCount"] == 5
    assert ranked["firstAttemptOutcomes"]["wrongFirstThenCorrect"] == 5
    assert ranked["wrongFirstRate"] == 1
    body = await report(Session(steps=[step(str(index), number=2) for index in range(5)]))
    assert body["steps"][0]["firstAttemptOutcomes"] is None
    assert body["steps"][0]["wrongFirstRate"] is None


async def test_step_material_versions_are_never_merged_and_source_caps_are_explicit():
    steps = [step(str(index)) for index in range(5)] + [
        step(str(index), version="snapshot:two") for index in range(5)
    ]
    body = await report(Session(steps=steps))
    assert len(body["steps"]) == 2
    body = await report(Session(current=[current("one")] * (MAX_SOURCE_ROWS + 1)))
    assert body["coverage"]["limitedSources"] == ["current"]
    assert body["total"]["status"] == "unavailable"
    assert body["steps"] == []


@pytest.mark.parametrize("since,until", [(NOW, SINCE), (NOW.replace(tzinfo=None), NOW)])
async def test_invalid_reporting_windows_are_refused(since, until):
    with pytest.raises(ValueError):
        await build_mastery_report(Session(), since=since, until=until)


@pytest.fixture
def postgres():
    """Own a new local database; never migrate or alter another suite's database."""
    url = os.environ.get("NEVO_RUNTIME_TEST_DATABASE_URL", "")
    if not url:
        pytest.skip("Disposable local PostgreSQL required")
    parsed = make_url(url)
    assert parsed.host in {"localhost", "127.0.0.1"}
    assert parsed.database == "nevo_adaptation_tests"
    name = "nevo_outcomes_tests_" + uuid4().hex[:10]
    admin_url = parsed.set(drivername="postgresql", database="postgres").render_as_string(
        hide_password=False
    )
    engine = create_async_engine(parsed.set(database=name), poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def prepare():
        from nevo.db import models  # noqa: F401
        from nevo.db.base import Base

        connection = await asyncpg.connect(admin_url)
        try:
            await connection.execute(f'CREATE DATABASE "{name}"')
        finally:
            await connection.close()
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

    async def finish():
        await engine.dispose()
        connection = await asyncpg.connect(admin_url)
        try:
            await connection.execute(f'DROP DATABASE "{name}"')
        finally:
            await connection.close()

    asyncio.run(prepare())
    try:
        yield sessions
    finally:
        asyncio.run(finish())


@pytest.mark.integration
def test_real_sql_scopes_and_supported_attempt_version_groups(postgres):
    async def scenario():
        from nevo.db.models.account import Class, School, StudentClassEnrollment, User
        from nevo.db.models.content import Lesson
        from nevo.db.models.frontend_support import Concept
        from nevo.db.models.mastery import StudentConceptLevelMastery
        from nevo.db.models.mastery_evidence import MasteryTransitionEvidence
        from nevo.db.models.product import LessonQuestionAttempt
        from nevo.db.models.signal_event import LessonSession

        async with postgres.begin() as session:
            school = School(
                name="Outcome school", school_code=uuid4().hex[:8], school_url_slug=uuid4().hex
            )
            session.add(school)
            await session.flush()
            group = Class(school_id=school.id, name="Reporting class")
            session.add(group)
            await session.flush()
            users = [
                User(
                    school_id=school.id,
                    role="student",
                    auth_method="pin",
                    first_name="Private name",
                    status="active",
                    synthetic=index == 5,
                )
                for index in range(6)
            ]
            session.add_all(users)
            await session.flush()
            lesson = Lesson(
                school_id=school.id,
                created_by_user_id=users[0].id,
                title="Private lesson title",
                source_type="text",
                status="completed",
            )
            session.add(lesson)
            await session.flush()
            concept = Concept(school_id=school.id, lesson_id=lesson.id, name="Private concept")
            session.add(concept)
            await session.flush()
            for user in users:
                session.add(StudentClassEnrollment(student_id=user.id, class_id=group.id))
                session.add(
                    StudentConceptLevelMastery(
                        student_id=user.id,
                        concept_id=concept.id,
                        mastery_level="knowledge",
                        mastery_probability=0.8,
                        practice_count=3,
                        independent_pass_count=2,
                        supported_pass_count=0,
                    )
                )
                sitting = LessonSession(
                    id=uuid4(), student_id=user.id, lesson_id=lesson.id, started_at=SINCE
                )
                session.add(sitting)
                await session.flush()
                for number, support in [(1, "independent"), (2, "supported")]:
                    session.add(
                        LessonQuestionAttempt(
                            student_id=user.id,
                            lesson_id=lesson.id,
                            session_id=sitting.id,
                            question_id="step-1",
                            source="calculation",
                            attempt_number=number,
                            question_snapshot={
                                "prompt": "Private prompt",
                                "answerKey": 5,
                                "conceptId": str(concept.id),
                                "supportStatus": support,
                            },
                            answer="Private answer",
                            correct=number == 2,
                            submitted_at=SINCE + timedelta(seconds=number),
                        )
                    )
                    session.add(
                        MasteryTransitionEvidence(
                            student_id=user.id,
                            attempt_id=uuid4(),
                            lesson_id=lesson.id,
                            session_id=sitting.id,
                            concept_id=concept.id,
                            question_id="check",
                            source="checkpoint",
                            route="school",
                            school_id=school.id,
                            class_ids=[str(group.id)],
                            synthetic=user.synthetic,
                            occurred_at=SINCE + timedelta(seconds=60 * number),
                            evidence_version=1,
                            question_version="a" * 64,
                            started_from_seed=number == 1,
                            mastery_before={},
                            mastery_after={},
                            mastery_level="knowledge",
                            level_status="collected",
                            level_before=None if number == 1 else {"state": "working"},
                            level_after={"state": "working" if number == 1 else "reached"},
                            collection_context={},
                            attempt_context={},
                        )
                    )
            school_id, class_id = school.id, group.id
            private_ids = [str(user.id) for user in users]
        async with postgres() as session:
            body = await report(session, route="school", school_id=school_id, class_id=class_id)
            other = await report(session, route="school", school_id=uuid4())
        assert body["routes"]["school"]["learnerCount"] == 5
        assert body["routes"]["school"]["current"]["levels"]["knowing_and_understanding"] == {
            "reached": 5,
            "working": 0,
            "not_yet": 0,
            "no_evidence": 0,
        }
        assert body["steps"][0]["firstAttemptOutcomes"]["wrongFirstThenCorrect"] == 5
        assert body["steps"][0]["attempts"] == 10
        assert body["routes"]["school"]["movement"]["newlyReached"] == 5
        assert body["routes"]["school"]["movement"]["timeToReachSeconds"]["median"] == 60
        assert other["routes"]["school"]["status"] == "no_data"
        serialized = json.dumps(body)
        assert "Private" not in serialized
        assert all(private_id not in serialized for private_id in private_ids)
        async with postgres.begin() as session:
            await session.execute(
                delete(StudentClassEnrollment).where(
                    StudentClassEnrollment.student_id == users[0].id
                )
            )
        async with postgres() as session:
            moved = await report(session, route="school", school_id=school_id, class_id=class_id)
        assert moved["routes"]["school"]["current"]["status"] == "suppressed"
        assert moved["routes"]["school"]["movement"]["newlyReached"] == 5

    asyncio.run(scenario())
