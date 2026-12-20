"""The four routes a /me lesson still leaned on after ME-K38, on its own lessons only."""

import asyncio
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select

from nevo.db.models.account import User
from nevo.db.models.content import LessonSegment
from nevo.db.models.mastery import StudentConceptScheduling
from nevo.db.models.signal_event import LessonSession, SignalEvent
from tests.integration.test_me_engine_routes import _me_id
from tests.integration.test_me_identity import URL
from tests.integration.test_me_lesson_player import _seed_lesson, _signed_in

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]


@pytest.fixture(name="lesson_app")
def _lesson_app(me):
    from nevo.api.insights import router as insights_router
    from nevo.api.intelligence import router as intelligence_router
    from nevo.api.signals import router as signals_router
    from nevo.insights.wiring import build_insights_service
    from nevo.intelligence.wiring import build_accommodation_inference_service
    from nevo.signal_events.wiring import build_signal_ingestion_service

    client, mailer, sessions = me
    app = client.app
    for router in (insights_router, intelligence_router, signals_router):
        app.include_router(router)
    app.state.insights_service = build_insights_service(sessions)
    app.state.accommodation_inference_service = build_accommodation_inference_service(sessions)
    app.state.signal_ingestion_service = build_signal_ingestion_service(sessions)
    return client, mailer, sessions


def _start(client, auth, lesson_id):
    started = client.post(f"/api/v1/lessons/{lesson_id}/session", headers=auth, json={})
    assert started.status_code == 201, started.text
    return started.json()["sessionId"]


def _batch(sitting, lesson_id=None):
    session = {"sessionId": str(sitting), "startedAt": datetime.now(UTC).isoformat()}
    if lesson_id is not None:
        session["lessonId"] = str(lesson_id)
    return {
        "session": session,
        "events": [
            {"sessionId": str(sitting), "eventType": "scroll", "eventData": {"depthRatio": 0.5}}
        ],
    }


def test_a_lessons_accommodations_are_the_learners_own(lesson_app):
    client, mailer, sessions = lesson_app
    email, auth = _signed_in(client, mailer)
    lesson_id, _, _ = _seed_lesson(sessions, email)
    learner = _me_id(client, auth)
    sitting = _start(client, auth, lesson_id)

    async def give_attention():
        async with sessions.begin() as session:
            row = await session.get(LessonSession, UUID(sitting))
            row.delivery_state = {
                **(row.delivery_state or {}),
                "accommodations": ["attention"],
                "accommodationEvidence": [
                    {
                        "accommodation": "attention",
                        "frontendSignal": "shorter_blocks",
                        "evidence": ["task_switch"],
                        "lessonCount": 3,
                    }
                ],
            }

    asyncio.run(give_attention())

    state = client.get(f"/api/session/state/{learner}?sessionId={sitting}", headers=auth)
    assert state.status_code == 200, state.text
    assert state.json()["accommodations"] == ["attention"]
    # An adult needs nobody's consent; the school's answer was "pending" for good.
    assert state.json()["consentState"] == "given"
    read = client.get(f"/api/intelligence/accommodations/{learner}", headers=auth)
    assert read.status_code == 200, read.text
    assert "attention" in read.text

    _, other = _signed_in(client, mailer)
    assert client.get(f"/api/session/state/{learner}", headers=other).status_code == 404
    refused = client.get(f"/api/intelligence/accommodations/{learner}", headers=other)
    assert refused.status_code == 403


def test_a_minor_waiting_on_a_guardian_reads_pending(lesson_app):
    client, mailer, sessions = lesson_app
    email, auth = _signed_in(client, mailer)
    learner = _me_id(client, auth)

    async def younger():
        async with sessions.begin() as session:
            user = await session.scalar(select(User).where(User.email == email))
            user.date_of_birth = date(datetime.now(UTC).year - 15, 1, 1)

    asyncio.run(younger())
    state = client.get(f"/api/session/state/{learner}", headers=auth)
    assert state.status_code == 200, state.text
    assert state.json()["consentState"] == "pending"


def test_due_concepts_names_the_learners_own_ideas(lesson_app):
    client, mailer, sessions = lesson_app
    mine, auth = _signed_in(client, mailer)
    theirs, other = _signed_in(client, mailer)
    lesson_id, segment_id, _ = _seed_lesson(sessions, mine)
    _, their_segment, _ = _seed_lesson(sessions, theirs)
    me_id, them_id = UUID(_me_id(client, auth)), UUID(_me_id(client, other))

    async def make_due():
        async with sessions.begin() as session:
            for learner, segment in (
                (me_id, segment_id),
                (me_id, their_segment),  # never reachable from this learner's own work
                (them_id, their_segment),
            ):
                concept_id = (await session.get(LessonSegment, segment)).concept_id
                session.add(
                    StudentConceptScheduling(
                        student_id=learner,
                        concept_id=concept_id,
                        stability=1.0,
                        difficulty=5.0,
                        last_review=datetime.now(UTC) - timedelta(days=3),
                        next_review_due=datetime.now(UTC) - timedelta(days=1),
                    )
                )

    asyncio.run(make_due())
    due = client.get("/api/v1/students/me/due-concepts", headers=auth)
    assert due.status_code == 200, due.text
    [concept] = due.json()["concepts"]
    assert concept["conceptName"].casefold() == "osmosis"
    assert concept["lessonId"] == str(lesson_id) and concept["segmentId"] == str(segment_id)


def test_the_step_up_gives_a_harder_check_from_the_learners_own_lesson(lesson_app, monkeypatch):
    from nevo.api import lesson_contracts
    from nevo.api.lesson_contracts import checkpoint_payloads

    # As production runs.
    monkeypatch.setattr(lesson_contracts, "STRIP_STUDENT_ANSWERS", True)

    client, mailer, sessions = lesson_app
    email, auth = _signed_in(client, mailer)
    lesson_id, segment_id, _ = _seed_lesson(sessions, email)

    async def add_harder():
        async with sessions.begin() as session:
            segment = await session.get(LessonSegment, segment_id)
            segment.comprehension_checkpoints = [
                *segment.comprehension_checkpoints,
                *checkpoint_payloads(
                    [
                        {
                            "id": "q2",
                            "prompt": "A cell is put in very salty water. What leaves it?",
                            "answerType": "single_choice",
                            "options": [
                                {"value": "water", "label": "Water"},
                                {"value": "salt", "label": "Salt"},
                            ],
                            "answerKey": "water",
                            "masteryLevel": "application",
                        }
                    ],
                    segment_key="s1",
                    concept_id=segment.concept_id,
                ),
            ]

    asyncio.run(add_harder())
    sitting = _start(client, auth, lesson_id)
    path = f"/api/v1/lessons/{lesson_id}/sessions/{sitting}/step-up"

    _, other = _signed_in(client, mailer)
    refused = client.post(path, headers=other, json={"segmentId": str(segment_id)})
    assert refused.status_code == 404, refused.text

    given = client.post(path, headers=auth, json={"segmentId": str(segment_id)})
    assert given.status_code == 200, given.text
    assert given.json()["available"] is True
    assert given.json()["level"] == "application"
    assert given.json()["question"]["id"] == "q2"
    assert "answerKey" not in given.json()["question"]


def test_signals_are_kept_for_the_learners_own_lesson_only(lesson_app):
    client, mailer, sessions = lesson_app
    mine, auth = _signed_in(client, mailer)
    theirs, _ = _signed_in(client, mailer)
    lesson_id, _, _ = _seed_lesson(sessions, mine)
    their_lesson, _, _ = _seed_lesson(sessions, theirs)
    sitting, stray = _start(client, auth, lesson_id), uuid4()

    kept = client.post("/api/signals/", headers=auth, json=_batch(sitting, lesson_id))
    assert kept.status_code == 202, kept.text
    assert kept.json()["acceptedEvents"] == 1 and kept.json()["lessonWithdrawn"] is False
    refused = client.post("/api/signals/", headers=auth, json=_batch(stray, their_lesson))
    assert refused.status_code == 404, refused.text
    assert refused.json()["detail"]["code"] == "lesson_not_found"

    async def count(session_id):
        async with sessions() as session:
            return await session.scalar(
                select(func.count())
                .select_from(SignalEvent)
                .where(SignalEvent.session_id == session_id)
            )

    assert asyncio.run(count(UUID(sitting))) == 1
    assert asyncio.run(count(stray)) == 0
