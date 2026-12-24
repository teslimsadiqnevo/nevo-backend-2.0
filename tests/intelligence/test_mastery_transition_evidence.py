"""Observed history commits with answers, keeps old context, and expires on purge."""

import json
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import DBAPIError

from nevo.core.config import get_settings
from nevo.db.models.account import Class, StudentClassEnrollment, User
from nevo.db.models.content import Lesson, LessonSegment
from nevo.db.models.frontend_support import Concept
from nevo.db.models.mastery import StudentConceptLevelMastery, StudentConceptMastery
from nevo.db.models.mastery_evidence import MasteryTransitionEvidence
from nevo.db.models.product import LessonQuestionAttempt
from nevo.db.models.retention import LearnerPurgeReceipt
from nevo.domain.mastery.entities import MasteryState
from nevo.intelligence.learning_runtime import apply_marked_attempt
from tests.intelligence.test_learning_runtime_endpoints import answer, run, start
from tests.intelligence.test_learning_runtime_endpoints import runtime as runtime_fixture


@pytest.fixture(name="runtime")
def evidence_runtime(monkeypatch):
    yield from runtime_fixture.__wrapped__(monkeypatch)


def configure(runtime, monkeypatch, *, individual=False, enabled=True):
    settings = get_settings()
    monkeypatch.setattr(settings, "focus_timing_verified", not individual and enabled)
    monkeypatch.setattr(settings, "level_mastery_collection_enabled", not individual and enabled)
    monkeypatch.setattr(settings, "level_mastery_collection_me", individual and enabled)
    # The separate timing-device tests establish verified focus timing.
    # Here preserve the supplied answer time so this suite isolates evidence.
    monkeypatch.setattr(
        "nevo.intelligence.away_time.active_response_ms", lambda sitting, ms, **kwargs: ms
    )

    async def prepare():
        async with runtime.sessions.begin() as session:
            segment = await session.get(LessonSegment, runtime.ids["segment"])
            question = segment.comprehension_checkpoints[0]
            segment.comprehension_checkpoints = [
                {**question, "masteryLevel": "knowledge", "masteryLevelAuthoredBy": "person"}
            ]
            if individual:
                user = await session.get(User, runtime.ids["student"])
                user.account_type, user.school_id = "individual", None
                lesson = await session.get(Lesson, runtime.ids["lesson"])
                lesson.school_id, lesson.created_by_user_id = None, user.id
                concept = await session.get(Concept, runtime.ids["concept"])
                concept.school_id = None

    run(prepare())


def observations(runtime):
    async def read():
        async with runtime.sessions() as session:
            return list(
                await session.scalars(
                    select(MasteryTransitionEvidence)
                    .where(MasteryTransitionEvidence.student_id == runtime.ids["student"])
                    .order_by(MasteryTransitionEvidence.occurred_at)
                )
            )

    return run(read())


@pytest.mark.parametrize("individual", [False, True])
def test_observed_update_has_versions_source_and_before_after(runtime, monkeypatch, individual):
    configure(runtime, monkeypatch, individual=individual)
    sitting = start(runtime)
    response = answer(runtime, sitting, 5)
    assert response.status_code == 201, response.text
    (event,) = observations(runtime)
    assert event.route == ("individual" if individual else "school")
    assert event.school_id == (None if individual else runtime.ids["school"])
    assert event.session_id == UUID(sitting)
    assert event.concept_id == runtime.ids["concept"]
    assert event.evidence_version == 1
    assert len(event.question_version) == 64
    assert event.started_from_seed is True
    assert event.mastery_before["practiceCount"] == 0
    assert event.mastery_after["practiceCount"] == 1
    assert event.mastery_after["conceptProbability"] > event.mastery_before["conceptProbability"]
    assert event.level_before is None
    assert event.level_after["state"] == "working"
    assert event.level_after["independentPassCount"] == 1
    assert event.level_status == "collected"
    assert event.attempt_context["supported"] is False
    # Answer/prompt text is not copied into this internal ledger or its API response.
    assert "How many fifths" not in json.dumps(event.mastery_after)
    assert "masteryBefore" not in response.json()


@pytest.mark.parametrize(
    ("enabled", "timing", "expected"),
    [(False, 3000, "collection_disabled"), (True, None, "missing_timing")],
)
def test_ineligible_level_is_explicit_and_does_not_enable_collection(
    runtime, monkeypatch, enabled, timing, expected
):
    configure(runtime, monkeypatch, enabled=enabled)
    sitting = start(runtime)
    assert answer(runtime, sitting, 4, response_time=timing).status_code == 201
    (event,) = observations(runtime)
    assert event.level_status == expected
    assert event.level_before is None and event.level_after is None
    assert event.mastery_after["lastResponseCorrect"] is False
    assert event.collection_context["schoolCollectionEnabled"] is enabled


def test_retry_and_repeated_internal_application_are_idempotent(runtime, monkeypatch):
    configure(runtime, monkeypatch)
    sitting, key = start(runtime), uuid4()
    first = answer(runtime, sitting, 4, attempt_id=key)
    assert first.status_code == 201, first.text
    assert answer(runtime, sitting, 4, attempt_id=key).status_code == 201
    (event,) = observations(runtime)

    async def repeat():
        async with runtime.sessions.begin() as session:
            attempt = await session.get(LessonQuestionAttempt, event.attempt_id)
            user = await session.get(User, runtime.ids["student"])
            await apply_marked_attempt(session, user, attempt)
            row = await session.scalar(
                select(StudentConceptMastery).where(
                    StudentConceptMastery.student_id == user.id,
                    StudentConceptMastery.concept_id == runtime.ids["concept"],
                )
            )
            assert row.practice_count == event.mastery_after["practiceCount"]

    run(repeat())
    assert len(observations(runtime)) == 1


def test_supported_pass_does_not_claim_independent_mastery(runtime, monkeypatch):
    configure(runtime, monkeypatch)
    sitting = start(runtime)
    assert answer(runtime, sitting, 4).status_code == 201
    assert answer(runtime, sitting, 5).status_code == 201
    first, supported = observations(runtime)
    assert first.level_after["state"] == "not"
    assert supported.level_before == first.level_after
    assert supported.attempt_context["supported"] is True
    assert supported.level_after["supportedPassCount"] == 1
    assert supported.level_after["independentPassCount"] == 0
    assert supported.level_after["state"] == "working"


def test_too_fast_correct_answer_is_recorded_without_inventing_level_progress(runtime, monkeypatch):
    configure(runtime, monkeypatch)
    assert answer(runtime, start(runtime), 5, response_time=100).status_code == 201
    (event,) = observations(runtime)
    assert event.level_status == "collected"
    assert event.level_after["state"] == "no_evidence"
    assert event.level_after["independentPassCount"] == 0
    assert event.mastery_before == event.mastery_after
    assert event.attempt_context["responseTimeMs"] < event.attempt_context["minimumResponseTimeMs"]


def test_duplicate_application_before_flush_is_also_ignored(runtime, monkeypatch):
    from nevo.mastery.evidence import record_transition

    configure(runtime, monkeypatch)

    async def repeat(session, user, concept, attempt, **kwargs):
        await record_transition(session, user, concept, attempt, **kwargs)
        await apply_marked_attempt(session, user, attempt)

    monkeypatch.setattr("nevo.intelligence.learning_runtime.record_transition", repeat)
    assert answer(runtime, start(runtime), 4).status_code == 201
    assert len(observations(runtime)) == 1


def test_historical_level_replay_does_not_manufacture_an_observed_transition(runtime, monkeypatch):
    from nevo.intelligence.learning_runtime import apply_level_mastery

    configure(runtime, monkeypatch, enabled=False)
    assert answer(runtime, start(runtime), 4).status_code == 201
    (observed,) = observations(runtime)
    monkeypatch.setattr(get_settings(), "focus_timing_verified", True)
    monkeypatch.setattr(get_settings(), "level_mastery_collection_enabled", True)

    async def replay():
        async with runtime.sessions.begin() as session:
            user = await session.get(User, runtime.ids["student"])
            concept = await session.get(Concept, runtime.ids["concept"])
            attempt = await session.get(LessonQuestionAttempt, observed.attempt_id)
            row = await session.scalar(
                select(StudentConceptMastery).where(
                    StudentConceptMastery.student_id == user.id,
                    StudentConceptMastery.concept_id == concept.id,
                )
            )
            state = MasteryState(
                **{
                    field: getattr(row, field)
                    for field in MasteryState.__dataclass_fields__
                    if field != "concept_name"
                },
                concept_name=None,
            )
            assert await apply_level_mastery(
                session,
                user,
                concept,
                attempt,
                state=state,
                effective_hints=0,
                at=attempt.submitted_at,
            )

    run(replay())
    (still_observed,) = observations(runtime)
    assert still_observed.id == observed.id
    assert still_observed.level_status == "collection_disabled"
    assert still_observed.level_after is None


def test_reached_to_working_regression_is_preserved(runtime, monkeypatch):
    configure(runtime, monkeypatch)

    async def seed():
        async with runtime.sessions.begin() as session:
            session.add(
                StudentConceptLevelMastery(
                    student_id=runtime.ids["student"],
                    concept_id=runtime.ids["concept"],
                    mastery_level="knowledge",
                    mastery_probability=0.71,
                    practice_count=3,
                    independent_pass_count=2,
                    supported_pass_count=0,
                )
            )

    run(seed())
    assert answer(runtime, start(runtime), 4).status_code == 201
    (event,) = observations(runtime)
    assert event.level_before["state"] == "reached"
    assert event.level_after["state"] == "working"
    assert event.level_after["probability"] < event.level_before["probability"]


def test_evidence_failure_rolls_back_the_answer_and_mastery(runtime, monkeypatch):
    configure(runtime, monkeypatch)
    sitting = start(runtime)

    async def fail(*args, **kwargs):
        raise RuntimeError("Evidence insert failed")

    monkeypatch.setattr("nevo.intelligence.learning_runtime.record_transition", fail)
    with pytest.raises(RuntimeError, match="Evidence insert failed"):
        answer(runtime, sitting, 5)

    async def check():
        async with runtime.sessions() as session:
            for model in (
                LessonQuestionAttempt,
                StudentConceptMastery,
                StudentConceptLevelMastery,
                MasteryTransitionEvidence,
            ):
                assert (
                    await session.scalar(
                        select(func.count())
                        .select_from(model)
                        .where(model.student_id == runtime.ids["student"])
                    )
                    == 0
                )

    run(check())


def test_event_keeps_cohort_and_survives_lesson_deletion(runtime, monkeypatch):
    configure(runtime, monkeypatch)
    class_id = uuid4()

    async def enroll():
        async with runtime.sessions.begin() as session:
            session.add(Class(id=class_id, school_id=runtime.ids["school"], name="Evidence class"))
            await session.flush()
            session.add(
                StudentClassEnrollment(student_id=runtime.ids["student"], class_id=class_id)
            )

    run(enroll())
    assert answer(runtime, start(runtime), 5).status_code == 201

    async def remove():
        async with runtime.sessions.begin() as session:
            await session.execute(
                delete(StudentClassEnrollment).where(
                    StudentClassEnrollment.student_id == runtime.ids["student"]
                )
            )
            await session.execute(delete(Lesson).where(Lesson.id == runtime.ids["lesson"]))

    run(remove())
    (event,) = observations(runtime)
    assert event.class_ids == [str(class_id)]
    assert event.lesson_id == runtime.ids["lesson"]
    assert event.collection_context["cohortBasis"] == "enrollment_at_processing"


def test_immutable_except_for_due_receipted_learner_purge(runtime, monkeypatch):
    configure(runtime, monkeypatch)
    assert answer(runtime, start(runtime), 5).status_code == 201
    (event,) = observations(runtime)

    async def scenario():
        for statement in (
            update(MasteryTransitionEvidence)
            .where(MasteryTransitionEvidence.id == event.id)
            .values(route="individual"),
            delete(MasteryTransitionEvidence).where(MasteryTransitionEvidence.id == event.id),
        ):
            with pytest.raises(DBAPIError, match="immutable"):
                async with runtime.sessions.begin() as session:
                    await session.execute(statement)
        async with runtime.sessions.begin() as session:
            user = await session.get(User, runtime.ids["student"])
            user.status = "deactivated"
            user.deactivated_at = datetime.now(UTC) - timedelta(days=200)
            await session.flush()
            session.add(
                LearnerPurgeReceipt(
                    student_id=user.id,
                    school_id=user.school_id,
                    subject_digest=uuid4().hex * 2,
                    status="pending",
                    object_paths=[],
                    counts={},
                )
            )
            await session.flush()
            from nevo.retention.purge import delete_learner_records

            counts = await delete_learner_records(session, user)
            assert counts["mastery_transition_evidence"] == 1

    run(scenario())
    assert observations(runtime) == []


def test_a_test_learners_evidence_can_be_deleted_but_not_changed(runtime, monkeypatch):
    """So a seeded scenario can be reset (Teslim, 24 Dec)."""
    configure(runtime, monkeypatch)

    async def made_up(value):
        async with runtime.sessions.begin() as session:
            (await session.get(User, runtime.ids["student"])).synthetic = value

    run(made_up(True))
    assert answer(runtime, start(runtime), 5).status_code == 201
    (event,) = observations(runtime)
    assert event.synthetic is True
    own = MasteryTransitionEvidence.id == event.id

    async def attempt(statement):
        async with runtime.sessions.begin() as session:
            await session.execute(statement)

    with pytest.raises(DBAPIError, match="immutable"):
        run(attempt(update(MasteryTransitionEvidence).where(own).values(synthetic=False)))
    run(attempt(delete(MasteryTransitionEvidence).where(own)))
    assert observations(runtime) == []


def test_calling_a_real_learner_made_up_later_does_not_free_their_evidence(runtime, monkeypatch):
    configure(runtime, monkeypatch)
    assert answer(runtime, start(runtime), 5).status_code == 201
    (event,) = observations(runtime)
    own = MasteryTransitionEvidence.id == event.id

    async def attempt():
        async with runtime.sessions.begin() as session:
            (await session.get(User, runtime.ids["student"])).synthetic = True
            await session.flush()
            await session.execute(delete(MasteryTransitionEvidence).where(own))

    with pytest.raises(DBAPIError, match="immutable"):
        run(attempt())
    assert len(observations(runtime)) == 1
