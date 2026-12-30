"""S196: while somebody's objection stands, nothing Nevo reads changes a lesson."""

from sqlalchemy import select

from nevo.db.models.account import User
from nevo.db.models.signal_event import AdaptationDecision, LessonSession
from nevo.intelligence.adjustments import set_stopped
from tests.intelligence import test_learning_runtime_endpoints as base

runtime = base.runtime


def _set(runtime, stop):
    async def change():
        async with runtime.sessions.begin() as session:
            student = await session.get(User, runtime.ids["student"])
            await set_stopped(session, student, stop=stop, by_name="Ngozi Bello")

    base.run(change())


def _adapt(runtime, session_id):
    response = runtime.client.post(
        "/api/intelligence/adapt",
        json={
            "lessonId": str(runtime.ids["lesson"]),
            "sessionId": session_id,
            "mode": "in_lesson",
            "segments": [
                {
                    "id": str(runtime.ids["segment"]),
                    "segmentType": "explanation",
                    "availableModalities": ["text"],
                }
            ],
            "signals": {"currentSegmentId": str(runtime.ids["segment"])},
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_a_wrong_answer_changes_the_lesson_only_while_adjusting_is_on(runtime):
    session_id = base.start(runtime)
    base.answer(runtime, session_id, 2)
    base.answer(runtime, session_id, 3)
    assert _adapt(runtime, session_id)["proactiveAdjustment"] is not None

    _set(runtime, True)
    plain = _adapt(runtime, session_id)
    assert plain["proactiveAdjustment"] is None and plain["stepUp"] is False
    assert plain["decisionId"] is None and plain["breakSuggestion"]["breakType"] is None
    segment = plain["segments"][0]
    assert segment["scaffolding"] == "standard" and segment["recommendedFormat"] is None

    # Still marked, still asked again, with no other way through it offered.
    missed = base.answer(runtime, session_id, 3).json()
    assert missed["correct"] is False and missed["reteaching"] is None
    assert base.answer(runtime, session_id, 5).json()["correct"] is True

    async def decisions():
        async with runtime.sessions() as session:
            return len(
                (
                    await session.scalars(
                        select(AdaptationDecision).where(
                            AdaptationDecision.student_id == runtime.ids["student"]
                        )
                    )
                ).all()
            )

    before = base.run(decisions())
    _adapt(runtime, session_id)
    assert base.run(decisions()) == before


def test_a_lesson_opens_with_the_settings_every_learner_gets(runtime):
    async def support():
        async with runtime.sessions() as session:
            sitting = await session.scalar(
                select(LessonSession)
                .where(LessonSession.student_id == runtime.ids["student"])
                .order_by(LessonSession.started_at.desc())
                .limit(1)
            )
            return sitting.delivery_state["engineConfig"]["support"]["initialScaffoldLevel"]

    base.start(runtime)
    assert base.run(support()) == "strong"
    _set(runtime, True)
    assert base.run(support()) == "standard"
    base.start(runtime)
    assert base.run(support()) == "standard"


def test_the_learners_own_choice_still_works(runtime):
    session_id = base.start(runtime)
    _set(runtime, True)
    chosen = runtime.client.put(
        f"/api/v1/lessons/{runtime.ids['lesson']}/sessions/{session_id}"
        f"/segments/{runtime.ids['segment']}/preferences",
        json={"slower": True},
    )
    assert chosen.status_code == 200, chosen.text
    assert _adapt(runtime, session_id)["segments"][0]["slower"] is True


def test_only_the_childs_own_school_may_set_it(runtime):
    from uuid import uuid4

    from nevo.api.auth import authenticated_principal
    from nevo.api.lesson_adjustments import router
    from nevo.domain.auth.entities import AuthPrincipal

    app = runtime.client.app
    app.include_router(router)
    admin = uuid4()

    async def add_admin():
        async with runtime.sessions.begin() as session:
            session.add(
                User(
                    id=admin,
                    school_id=runtime.ids["school"],
                    role="other_admin",
                    auth_method="email_password",
                    first_name="Ngozi",
                    last_name="Bello",
                    status="active",
                )
            )

    base.run(add_admin())
    path = f"/api/v1/students/{runtime.ids['student']}/lesson-adjustments"

    def act_as(user_id, role):
        principal = AuthPrincipal(user_id=user_id, role=role, session_id=uuid4())
        app.dependency_overrides[authenticated_principal] = lambda: principal

    act_as(runtime.ids["teacher"], "teacher")
    assert runtime.client.put(path, json={"stopped": True}).status_code == 403
    act_as(admin, "other_admin")
    assert runtime.client.get(path).json()["stopped"] is False
    on = runtime.client.put(path, json={"stopped": True}).json()
    assert on["stopped"] is True and on["stoppedByName"] == "Ngozi Bello"
    off = runtime.client.put(path, json={"stopped": False}).json()
    assert off["stopped"] is False and off["stoppedAt"] is None
    unknown = f"/api/v1/students/{uuid4()}/lesson-adjustments"
    assert runtime.client.put(unknown, json={"stopped": True}).status_code == 404
