"""A /me learner opens and works through their own lesson.

The lesson player, opened to individual accounts: their own lessons only,
with no teacher review gate (INDIVIDUAL_LESSONS_NEED_TEACHER_REVIEW), and
the calibration gap riding on the check result when they predicted first.
"""

import asyncio
from datetime import date
from uuid import uuid4

import pytest
from sqlalchemy import select

from tests.integration.test_me_identity import URL, _address, _register

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]

READY = {
    "completed_modules": ["grid_span", "pattern_flanker", "sentence_dot", "domain_probe"],
    "domain_probe_status": "unavailable_at_onboarding",
}


def _signed_in(client, mailer):
    email = _address()
    _register(client, email, born=date(2001, 5, 1))
    token = client.post(
        "/api/v1/auth/verify-email", json={"email": email, "code": mailer.code_for(email)}
    ).json()["accessToken"]
    return email, {"Authorization": f"Bearer {token}"}


def _seed_lesson(sessions, email, *, needs_review=False, reasons=(), notes=()):
    from nevo.api.lesson_contracts import checkpoint_payloads
    from nevo.db.models.account import User
    from nevo.db.models.content import ContentParseRun, Lesson, LessonSegment
    from nevo.db.models.frontend_support import Concept

    async def run():
        async with sessions.begin() as session:
            learner = await session.scalar(select(User).where(User.email == email))
            learner.baseline_profile = {**(learner.baseline_profile or {}), **READY}
            lesson = Lesson(
                created_by_user_id=learner.id,
                title="Osmosis",
                source_type="pdf",
                status="completed",
                segment_count=1,
            )
            session.add(lesson)
            await session.flush()
            run_row = ContentParseRun(
                lesson_id=lesson.id,
                requested_by_user_id=learner.id,
                source_type="pdf",
                review_notes=list(notes),
            )
            concept = Concept(name="osmosis", lesson_id=lesson.id)
            session.add_all([run_row, concept])
            await session.flush()
            checkpoints = checkpoint_payloads(
                [
                    {
                        "id": "q1",
                        "prompt": "What moves across the membrane in osmosis?",
                        "answerType": "single_choice",
                        "options": [
                            {"value": "water", "label": "Water"},
                            {"value": "salt", "label": "Salt"},
                        ],
                        "answerKey": "water",
                        "masteryLevel": "knowledge",
                    }
                ],
                segment_key="s1",
                concept_id=concept.id,
            )
            segment = LessonSegment(
                lesson_id=lesson.id,
                parse_run_id=run_row.id,
                segment_key="s1",
                content_type="explanatory_text",
                sequence_order=1,
                body="Osmosis is the movement of water across a membrane.",
                available_modalities=["text"],
                concept_id=concept.id,
                comprehension_checkpoints=checkpoints,
                needs_review=needs_review,
                review_reasons=list(reasons),
            )
            session.add(segment)
            await session.flush()
            return lesson.id, segment.id, checkpoints[0]

    return asyncio.run(run())


def test_a_learner_opens_and_starts_their_own_lesson(me):
    client, mailer, sessions = me
    email, auth = _signed_in(client, mailer)
    lesson_id, _, _ = _seed_lesson(sessions, email)

    detail = client.get(f"/api/v1/lessons/{lesson_id}", headers=auth)
    started = client.post(f"/api/v1/lessons/{lesson_id}/session", headers=auth, json={})

    assert detail.status_code == 200, detail.json()
    assert started.status_code == 201, started.json()
    assert "sessionId" in started.json()


def test_another_learners_lesson_is_not_there(me):
    client, mailer, sessions = me
    _, auth = _signed_in(client, mailer)
    other_email, _ = _signed_in(client, mailer)
    theirs, _, _ = _seed_lesson(sessions, other_email)

    assert client.get(f"/api/v1/lessons/{theirs}", headers=auth).status_code == 404
    started = client.post(f"/api/v1/lessons/{theirs}/session", headers=auth, json={})
    assert started.status_code == 404
    assert client.get(f"/api/v1/lessons/{uuid4()}", headers=auth).status_code == 404


def test_the_check_result_carries_the_calibration_gap(me):
    client, mailer, sessions = me
    email, auth = _signed_in(client, mailer)
    lesson_id, segment_id, checkpoint = _seed_lesson(sessions, email)
    session_id = client.post(f"/api/v1/lessons/{lesson_id}/session", headers=auth, json={}).json()[
        "sessionId"
    ]
    client.post(
        f"/api/v1/me/checks/{lesson_id}/prediction", headers=auth, json={"level": "application"}
    )

    answered = client.post(
        f"/api/v1/lessons/{lesson_id}/attempts",
        headers=auth,
        json={
            "sessionId": session_id,
            "questionId": checkpoint["id"],
            "segmentId": str(segment_id),
            "answer": checkpoint.get("answerKey", "water"),
            "responseTimeMs": 9000,
        },
    )

    assert answered.status_code == 201, answered.json()
    body = answered.json()
    assert body["correct"] is True
    assert body["calibration"] == {
        "predicted": "application",
        "reached": "knowing_and_understanding",  # the public name (ME-K2)
        "gap": "over_by_one",
    }


def test_no_prediction_means_no_calibration_key(me):
    client, mailer, sessions = me
    email, auth = _signed_in(client, mailer)
    lesson_id, segment_id, checkpoint = _seed_lesson(sessions, email)
    session_id = client.post(f"/api/v1/lessons/{lesson_id}/session", headers=auth, json={}).json()[
        "sessionId"
    ]

    answered = client.post(
        f"/api/v1/lessons/{lesson_id}/attempts",
        headers=auth,
        json={
            "sessionId": session_id,
            "questionId": checkpoint["id"],
            "segmentId": str(segment_id),
            "answer": checkpoint.get("answerKey", "water"),
            "responseTimeMs": 9000,
        },
    )

    assert answered.status_code == 201
    assert "calibration" not in answered.json()


def test_an_own_lesson_needs_no_teacher_sign_off(me):
    client, mailer, sessions = me
    email, auth = _signed_in(client, mailer)
    lesson_id, _, _ = _seed_lesson(sessions, email, needs_review=True)

    detail = client.get(f"/api/v1/lessons/{lesson_id}", headers=auth)

    assert detail.status_code == 200
    assert len(detail.json()["segments"]) == 1


def test_the_review_switch_puts_the_teacher_gate_back(me, monkeypatch):
    """If Lydia rules that a learner's own lesson waits for review, one flag."""

    from nevo.intelligence import learner_scope

    monkeypatch.setattr(learner_scope, "INDIVIDUAL_LESSONS_NEED_TEACHER_REVIEW", True)
    client, mailer, sessions = me
    email, auth = _signed_in(client, mailer)
    lesson_id, segment_id, checkpoint = _seed_lesson(sessions, email)
    session_id = client.post(f"/api/v1/lessons/{lesson_id}/session", headers=auth, json={}).json()[
        "sessionId"
    ]

    answered = client.post(
        f"/api/v1/lessons/{lesson_id}/attempts",
        headers=auth,
        json={
            "sessionId": session_id,
            "questionId": checkpoint["id"],
            "segmentId": str(segment_id),
            "answer": checkpoint.get("answerKey", "water"),
            "responseTimeMs": 9000,
        },
    )

    assert answered.status_code == 409
    assert answered.json()["detail"]["code"] == "lesson_content_requires_review"


def test_a_flagged_passage_is_released_and_named_in_the_lesson(me):
    client, mailer, sessions = me
    email, auth = _signed_in(client, mailer)
    lesson_id, segment_id, _ = _seed_lesson(
        sessions,
        email,
        reasons=["safety_flagged"],
        notes=[
            {
                "code": "lesson_text_flagged_released",
                "pageNumbers": [4],
                "reasonCategory": "violence",
            },
            {
                "code": "lesson_text_refused_hard",
                "pageNumbers": [9],
                "reasonCategory": "self_harm",
                "message": "Nevo can't teach this one.",
            },
        ],
    )

    body = client.get(f"/api/v1/lessons/{lesson_id}", headers=auth).json()

    assert body["flaggedPassages"] == [{"pages": [4], "category": "violence"}]
    assert body["refusedPassages"] == [
        {"pages": [9], "category": "self_harm", "message": "Nevo can't teach this one."}
    ]
    segment = next(item for item in body["segments"] if item["id"] == str(segment_id))
    assert segment["safetyFlagged"] is True
    assert "classes" not in body


def test_a_clean_lesson_carries_no_safety_keys(me):
    client, mailer, sessions = me
    email, auth = _signed_in(client, mailer)
    lesson_id, _, _ = _seed_lesson(sessions, email)

    body = client.get(f"/api/v1/lessons/{lesson_id}", headers=auth).json()

    assert "flaggedPassages" not in body and "refusedPassages" not in body
    assert all("safetyFlagged" not in item for item in body["segments"])


def test_a_learner_can_say_when_they_leave_and_come_back(me):
    """S21: per-level mastery needs trustworthy answer times, which need focus
    events. A /me learner was refused on the route, so theirs could never build."""
    client, mailer, sessions = me
    email, auth = _signed_in(client, mailer)
    lesson_id, segment_id, _ = _seed_lesson(sessions, email)
    session_id = client.post(f"/api/v1/lessons/{lesson_id}/session", headers=auth, json={}).json()[
        "sessionId"
    ]
    path = f"/api/v1/students/me/sessions/{session_id}/attention"

    away = client.post(path, headers=auth, json={"action": "away", "segmentId": str(segment_id)})
    back = client.post(path, headers=auth, json={"action": "return", "segmentId": str(segment_id)})

    assert away.status_code == 200, away.json()
    assert away.json()["state"] == "away"
    assert back.status_code == 200, back.json()
    assert back.json()["state"] == "returned"


def test_an_own_lessons_versions_are_approved_by_the_safety_check(me):
    """ME-K24 (Lydia, 10 Dec): no teacher on /me, so the screen's pass is the approval."""
    from nevo.ai_gateway.safety import POLICY_VERSION
    from nevo.db.models.content import LessonSegment

    client, mailer, sessions = me
    email, auth = _signed_in(client, mailer)
    lesson_id, segment_id, _ = _seed_lesson(sessions, email)
    rewrite = {"reviewStatus": "pending", "safetyPolicyVersion": POLICY_VERSION}

    async def give_versions():
        async with sessions.begin() as session:
            segment = await session.get(LessonSegment, segment_id)
            segment.depth_variants = {
                "simplified": {**rewrite, "body": "Water moves through a thin skin."},
                "expanded": {
                    **rewrite,
                    "body": "Osmosis is the movement of water across a membrane, "
                    "from where there is more water to where there is less.",
                },
            }

    asyncio.run(give_versions())
    before = client.get(f"/api/v1/lessons/{lesson_id}", headers=auth).json()
    started = client.post(f"/api/v1/lessons/{lesson_id}/session", headers=auth, json={})
    after = client.get(f"/api/v1/lessons/{lesson_id}", headers=auth).json()

    def versions(body):
        variants = body["segments"][0].get("depthVariants") or {}
        return {key for key in ("simplified", "expanded") if variants.get(key)}

    assert started.status_code == 201, started.json()
    assert versions(before) == set()
    assert versions(after) == {"simplified", "expanded"}


def _answer(client, auth, lesson_id, segment_id, checkpoint):
    session_id = client.post(f"/api/v1/lessons/{lesson_id}/session", headers=auth, json={}).json()[
        "sessionId"
    ]
    return client.post(
        f"/api/v1/lessons/{lesson_id}/attempts",
        headers=auth,
        json={
            "sessionId": session_id,
            "questionId": checkpoint["id"],
            "segmentId": str(segment_id),
            "answer": checkpoint.get("answerKey", "water"),
            "responseTimeMs": 9000,
        },
    )


def _level_rows(sessions, email):
    from nevo.db.models.account import User
    from nevo.db.models.mastery import StudentConceptLevelMastery

    async def run():
        async with sessions() as session:
            learner = await session.scalar(select(User).where(User.email == email))
            return list(
                await session.scalars(
                    select(StudentConceptLevelMastery).where(
                        StudentConceptLevelMastery.student_id == learner.id
                    )
                )
            )

    return asyncio.run(run())


@pytest.mark.parametrize("switch", ["true", "false"])
def test_the_me_level_switch_collects_a_learners_levels(me, monkeypatch, switch):
    """LEVEL_MASTERY_COLLECTION_ME: /me levels without the school device gate."""
    from nevo.core.config import get_settings

    monkeypatch.setenv("LEVEL_MASTERY_COLLECTION_ME", switch)
    monkeypatch.setenv("FOCUS_TIMING_VERIFIED", "false")
    monkeypatch.setenv("LEVEL_MASTERY_COLLECTION_ENABLED", "false")
    get_settings.cache_clear()
    try:
        client, mailer, sessions = me
        email, auth = _signed_in(client, mailer)
        lesson_id, segment_id, checkpoint = _seed_lesson(sessions, email)

        assert _answer(client, auth, lesson_id, segment_id, checkpoint).status_code == 201
        rows = _level_rows(sessions, email)
        mastery = client.get("/api/v1/me/mastery", headers=auth).json()["concepts"]
    finally:
        get_settings.cache_clear()

    if switch == "true":
        assert [(row.mastery_level, row.independent_pass_count) for row in rows] == [
            ("knowledge", 1)
        ]
        assert mastery[0]["levels"] == {"knowing_and_understanding": "working"}
    else:
        assert rows == []
        assert mastery[0]["levels"] == {}
