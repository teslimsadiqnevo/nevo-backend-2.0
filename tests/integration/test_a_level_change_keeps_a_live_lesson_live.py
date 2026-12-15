"""S39: a teacher changing one check's level keeps the lesson's checks live.

SCRUM-308 (Lydia, 7 November) ruled that a level change is an edit, not a
new approval, and took the level out of the checks sign-off hash. But
set_check_level went on invalidating the checks sign-off itself, so on a
signed-off lesson one level correction withdrew every check from pupils
mid-use. Yinka reported it from the school side on 30 November.

Run against the real endpoint and a real database, because the unit tests in
tests/test_a_level_change_keeps_the_signoff.py all passed while it happened.
"""

import asyncio
import uuid
from datetime import UTC, datetime

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from tests.integration.test_me_identity import URL

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]


def _question(qid, *, level, authored_by="nevo"):
    return {
        "id": qid,
        "prompt": f"Which of these is {qid}?",
        "answerType": "single_choice",
        "options": [{"value": "a", "label": "A"}, {"value": "b", "label": "B"}],
        "answerKey": "a",
        "authoredBy": authored_by,
        "masteryLevel": level,
        "masteryLevelAuthoredBy": "nevo",
    }


def _signed_off_lesson(sessions, questions):
    """A school lesson whose checks a teacher has already signed off."""

    from nevo.api.lesson_review import _checks_material, _hash, checks_signoff_material
    from nevo.db.models.account import School, User
    from nevo.db.models.content import ContentParseRun, Lesson, LessonSegment
    from nevo.db.models.lesson_signoff import LessonReviewSignoff

    async def run():
        async with sessions.begin() as session:
            school = School(
                name="S",
                school_code=uuid.uuid4().hex[:8].upper(),
                school_url_slug=f"s-{uuid.uuid4().hex[:8]}",
            )
            session.add(school)
            await session.flush()
            teacher = User(
                school_id=school.id,
                role="teacher",
                status="active",
                auth_method="email_password",
                email=f"t-{uuid.uuid4().hex[:6]}@nevolearning-tests.com",
            )
            session.add(teacher)
            await session.flush()
            lesson = Lesson(
                school_id=school.id,
                created_by_user_id=teacher.id,
                title="Heat transfer",
                source_type="pdf",
                status="completed",
                segment_count=1,
            )
            session.add(lesson)
            await session.flush()
            parse = ContentParseRun(
                lesson_id=lesson.id, requested_by_user_id=teacher.id, source_type="pdf"
            )
            session.add(parse)
            await session.flush()
            segment = LessonSegment(
                lesson_id=lesson.id,
                parse_run_id=parse.id,
                segment_key="s1",
                content_type="explanatory_text",
                sequence_order=1,
                body="Metal conducts heat away from the hand.",
                available_modalities=["text"],
                comprehension_checkpoints=questions,
            )
            session.add(segment)
            await session.flush()
            material, _ = _checks_material([segment], lesson)
            signed = checks_signoff_material(material)
            session.add(
                LessonReviewSignoff(
                    lesson_id=lesson.id,
                    kind="checks",
                    approved_by=teacher.id,
                    approved_by_name="T",
                    approved_at=datetime.now(UTC),
                    content_hash=_hash(signed),
                    content_snapshot=signed,
                )
            )
            return teacher.id, lesson.id, segment.id

    return asyncio.run(run())


def _put(sessions, teacher_id, path, body, method="PUT"):
    from nevo.api.auth import authenticated_principal
    from nevo.api.dependencies import database_session
    from nevo.api.lesson_review import router
    from nevo.domain.auth.entities import AuthPrincipal

    app = FastAPI()
    app.include_router(router)

    async def db():
        async with sessions() as session:
            yield session

    app.dependency_overrides[database_session] = db
    app.dependency_overrides[authenticated_principal] = lambda: AuthPrincipal(
        user_id=teacher_id, role="teacher", session_id=uuid.uuid4()
    )

    async def go():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://t"
        ) as client:
            return await client.request(method, path, json=body)

    return asyncio.run(go())


def _live(sessions, lesson_id):
    """The open checks sign-offs, and the checks pupils are served."""

    from nevo.api.lesson_review import approved_check_ids
    from nevo.db.models.lesson_signoff import LessonReviewSignoff

    async def run():
        async with sessions() as session:
            open_signoffs = list(
                await session.scalars(
                    select(LessonReviewSignoff).where(
                        LessonReviewSignoff.lesson_id == lesson_id,
                        LessonReviewSignoff.kind == "checks",
                        LessonReviewSignoff.invalidated_at.is_(None),
                    )
                )
            )
            served = await approved_check_ids(session, lesson_id)
            return len(open_signoffs), {qid for _, qid in served}

    return asyncio.run(run())


def _set_level(sessions, teacher, lesson, segment, qid, level):
    return _put(
        sessions,
        teacher,
        f"/api/v1/lessons/{lesson}/checks/{qid}/level",
        {"scope": "checkpoint", "segmentId": str(segment), "masteryLevel": level},
    )


def test_a_level_change_on_a_signed_off_lesson_keeps_its_checks_live(me):
    _, _, sessions = me
    teacher, lesson, segment = _signed_off_lesson(
        sessions, [_question("q1", level="knowledge"), _question("q2", level="knowledge")]
    )
    assert _live(sessions, lesson) == (1, {"q1", "q2"})

    response = _set_level(sessions, teacher, lesson, segment, "q1", "analysis")

    assert response.status_code == 200, response.json()
    assert _live(sessions, lesson) == (1, {"q1", "q2"})


def test_setting_the_level_of_a_teachers_own_question_keeps_the_rest_live(me):
    # A question the teacher wrote, carrying a level Nevo inferred, is part of
    # the signed material only because of that inferred level. Once a person
    # sets the level it drops out of the material, which changes the hash -
    # so keeping the sign-off open is not enough on its own: it has to go on
    # matching, or Nevo's questions are withheld instead.
    _, _, sessions = me
    teacher, lesson, segment = _signed_off_lesson(
        sessions,
        [
            _question("mine", level="knowledge", authored_by="person"),
            _question("nevos", level="knowledge"),
        ],
    )
    assert _live(sessions, lesson) == (1, {"mine", "nevos"})

    response = _set_level(sessions, teacher, lesson, segment, "mine", "application")

    assert response.status_code == 200, response.json()
    assert _live(sessions, lesson) == (1, {"mine", "nevos"})


def test_s79_a_teacher_changes_a_checks_answer_and_it_needs_approving_again(me):
    _, _, sessions = me
    teacher, lesson, segment = _signed_off_lesson(
        sessions, [_question("q1", level="knowledge"), _question("q2", level="knowledge")]
    )
    path = f"/api/v1/lessons/{lesson}/checks/q1/answer"
    body = {"scope": "checkpoint", "segmentId": str(segment)}

    wrong = _put(sessions, teacher, path, {**body, "answerKey": "z"})
    assert wrong.status_code == 422
    assert wrong.json()["detail"]["code"] == "answer_does_not_fit"
    assert _live(sessions, lesson) == (1, {"q1", "q2"})

    changed = _put(sessions, teacher, path, {**body, "answerKey": "b"})
    assert changed.status_code == 200, changed.json()

    from nevo.db.models.content import LessonSegment

    async def held():
        async with sessions() as session:
            row = await session.get(LessonSegment, segment)
            return {q["id"]: q["answerKey"] for q in row.comprehension_checkpoints}

    assert asyncio.run(held()) == {"q1": "b", "q2": "a"}
    # What Nevo marks against changed, so the checks are no longer signed off.
    _, served = _live(sessions, lesson)
    assert "q1" not in served


def test_s115_a_flagged_rewrite_holds_back_approve_all(me):
    _, _, sessions = me
    teacher, lesson, segment = _signed_off_lesson(sessions, [_question("q1", level="knowledge")])
    from nevo.db.models.content import LessonSegment

    async def add_rewrite():
        async with sessions.begin() as session:
            row = await session.get(LessonSegment, segment)
            row.depth_variants = {
                "simplified": {"body": "A shorter version.", "reviewStatus": "pending"}
            }

    asyncio.run(add_rewrite())
    flag_path = f"/api/v1/lessons/{lesson}/segments/{segment}/rewrites/simplified/flag"
    flagged = _put(sessions, teacher, flag_path, {"note": "Check the second line."}, "POST")
    assert flagged.status_code == 200, flagged.text
    [row] = flagged.json()["flaggedRewrites"]
    assert row["segmentId"] == str(segment) and row["variant"] == "simplified"
    assert row["note"] == "Check the second line." and row["flaggedBy"] == str(teacher)

    held = _put(
        sessions,
        teacher,
        f"/api/v1/lessons/{lesson}/rewrites/approve-all",
        {"expectedContentHash": flagged.json()["rewritesContentHash"]},
        "POST",
    )
    assert held.status_code == 409, held.text
    assert held.json()["detail"]["code"] == "rewrite_flagged"

    cleared = _put(sessions, teacher, flag_path, None, "DELETE")
    assert cleared.status_code == 200 and cleared.json()["flaggedRewrites"] == []


def test_s95_the_adaptation_log_names_the_section_and_can_leave_the_child_out(me):
    from nevo.api.admin import AdaptationEventLogRow, learner_key
    from nevo.db.models.account import User
    from nevo.db.models.content import Lesson
    from nevo.db.models.signal_event import LessonSession, SignalEvent
    from nevo.domain.signal_events.vocabulary import SignalEventType
    from nevo.intelligence.adaptation_log_repositories import (
        SqlAlchemyAdaptationEventLogRepository,
    )

    _, _, sessions = me
    _, lesson_id, segment_id = _signed_off_lesson(sessions, [_question("q1", level="knowledge")])

    async def seed():
        async with sessions.begin() as session:
            lesson = await session.get(Lesson, lesson_id)
            child = User(
                school_id=lesson.school_id,
                role="student",
                status="active",
                auth_method="pin",
                first_name="Ada",
            )
            session.add(child)
            await session.flush()
            sitting = LessonSession(
                id=uuid.uuid4(),
                student_id=child.id,
                lesson_id=lesson_id,
                started_at=datetime.now(UTC),
                completion_status="in_progress",
            )
            session.add(sitting)
            await session.flush()
            session.add(
                SignalEvent(
                    id=uuid.uuid4(),
                    student_id=child.id,
                    session_id=sitting.id,
                    event_type=SignalEventType.MODALITY_MANUAL_SWITCH,
                    timestamp=datetime.now(UTC),
                    event_data={
                        "segmentId": str(segment_id),
                        "fromModality": "text",
                        "toModality": "audio",
                    },
                )
            )
            return lesson.school_id, child.id

    school_id, child_id = asyncio.run(seed())
    repository = SqlAlchemyAdaptationEventLogRepository(sessions)
    [record] = asyncio.run(
        repository.events(
            school_id=school_id,
            class_id=None,
            student_id=None,
            lesson_id=lesson_id,
            event_types=None,
            date_from=None,
            date_to=None,
            limit=10,
            offset=0,
        )
    )
    assert record.segment_id == segment_id and record.format == "audio"

    key = learner_key(school_id, child_id)
    row = AdaptationEventLogRow.from_record(record, learner_key=key).model_dump(by_alias=True)
    assert row["studentId"] is None and row["studentFirstName"] is None
    assert row["learnerKey"] == key == learner_key(school_id, child_id)
    assert "Ada" not in str(row) and str(child_id) not in str(row)


def test_s131_an_end_check_question_names_the_idea_of_its_section(me):
    from nevo.api.product_learning import assessment_with_concepts
    from nevo.db.models.content import Lesson, LessonSegment
    from nevo.db.models.frontend_support import Concept

    _, _, sessions = me
    _, lesson_id, segment_id = _signed_off_lesson(sessions, [_question("q1", level="knowledge")])

    async def run():
        async with sessions.begin() as session:
            lesson = await session.get(Lesson, lesson_id)
            concept = Concept(
                school_id=lesson.school_id, lesson_id=lesson.id, name="Heat conduction"
            )
            session.add(concept)
            await session.flush()
            (await session.get(LessonSegment, segment_id)).concept_id = concept.id
            lesson.assessment = [
                {
                    **_question("e1", level="knowledge"),
                    "sourceSegmentId": str(segment_id),
                    "conceptName": "Understanding Why Metal Feels Cold",
                },
                {**_question("e2", level="knowledge"), "conceptName": "Unplaced"},
            ]
            await session.flush()
            return concept.id, await assessment_with_concepts(session, lesson)

    concept_id, [placed, unplaced] = asyncio.run(run())
    assert placed["conceptId"] == str(concept_id)
    assert placed["conceptName"] == "Heat conduction"
    assert unplaced["conceptName"] == "Unplaced" and not unplaced.get("conceptId")
