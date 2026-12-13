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
                school_code=uuid.uuid4().hex[:4].upper(),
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
