"""ME-K38: the engine's six routes, for a /me learner's own lesson."""

import pytest

from tests.integration.test_me_identity import URL
from tests.integration.test_me_lesson_player import _seed_lesson, _signed_in

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]


def _with_engine(client, sessions):
    """The me fixture's app, plus the engine's routers and services."""

    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from nevo.api.ai_gateway import get_ai_gateway
    from nevo.api.intelligence import router as intelligence_router
    from nevo.api.paper_work import router as paper_work_router
    from nevo.api.product_admin import router as admin_router
    from nevo.api.scheduler import router as scheduler_router
    from nevo.intelligence.wiring import build_adaptation_engine_service
    from nevo.notification_inbox.wiring import build_notification_inbox_service
    from nevo.scheduler.wiring import build_scheduler_service

    app = client.app
    for router in (intelligence_router, scheduler_router, paper_work_router, admin_router):
        app.include_router(router)
    app.state.adaptation_engine_service = build_adaptation_engine_service(sessions, object())
    app.state.scheduler_service = build_scheduler_service(sessions)
    app.state.notification_inbox_service = build_notification_inbox_service(sessions)
    app.dependency_overrides[get_ai_gateway] = lambda: SimpleNamespace(check_content=AsyncMock())
    return client


def _me_id(client, auth):
    body = client.get("/api/v1/auth/me", headers=auth).json()
    return body.get("id") or body.get("userId") or body["user"]["id"]


def test_each_engine_route_answers_a_me_learner(me):
    client, mailer, sessions = me
    client = _with_engine(client, sessions)
    email, auth = _signed_in(client, mailer)
    lesson_id, segment_id, _ = _seed_lesson(sessions, email)
    learner = _me_id(client, auth)
    sitting = client.post(f"/api/v1/lessons/{lesson_id}/session", headers=auth, json={}).json()[
        "sessionId"
    ]

    # 1. Adjusting a lesson under way.
    adapted = client.post(
        "/api/intelligence/adapt",
        headers=auth,
        json={
            "lessonId": str(lesson_id),
            "sessionId": sitting,
            "mode": "lesson_load",
            "segments": [
                {
                    "id": str(segment_id),
                    "segmentType": "explanation",
                    "availableModalities": ["text"],
                }
            ],
        },
    )
    assert adapted.status_code == 200, adapted.text

    # 2. Concepts due for review.
    due = client.get(f"/api/scheduler/due-reviews/{learner}", headers=auth)
    assert due.status_code == 200, due.text

    # 3. The recalibration prompt.
    prompt = client.get(f"/api/baseline/recalibrate-prompt/{learner}", headers=auth)
    assert prompt.status_code == 200, prompt.text

    # 4. Guided questions: reached, and refused only on the content (no
    #    guided steps on this check), never by the route guard.
    guided = client.post(
        "/api/intelligence/guided-questions/answer",
        headers=auth,
        json={
            "studentId": learner,
            "sessionId": sitting,
            "segmentId": str(segment_id),
            "questionId": "q1",
            "stepId": "s1",
            "answer": "water",
        },
    )
    assert guided.status_code != 403, guided.text

    # 5. Typed paper work: the learner's own list.
    typed = client.get(f"/api/v1/students/me/lessons/{lesson_id}/paper-work", headers=auth)
    assert typed.status_code == 200, typed.text

    # 6. The bell and its switches.
    for path in ("/api/notifications", "/api/notifications/unread-count"):
        assert client.get(path, headers=auth).status_code == 200, path
    assert client.get("/api/v1/notifications/unread-exists", headers=auth).status_code == 200
    assert client.post("/api/v1/notifications/read-all", headers=auth).status_code == 204
    switches = client.get("/api/v1/notification-preferences", headers=auth)
    assert switches.status_code == 200, switches.text


def test_adapt_refuses_another_learners_lesson(me):
    client, mailer, sessions = me
    client = _with_engine(client, sessions)
    mine, auth = _signed_in(client, mailer)
    _seed_lesson(sessions, mine)  # finishes this learner's getting started
    other_email, _ = _signed_in(client, mailer)
    theirs, segment_id, _ = _seed_lesson(sessions, other_email)

    refused = client.post(
        "/api/intelligence/adapt",
        headers=auth,
        json={
            "lessonId": str(theirs),
            "mode": "lesson_load",
            "segments": [
                {
                    "id": str(segment_id),
                    "segmentType": "explanation",
                    "availableModalities": ["text"],
                }
            ],
        },
    )
    assert refused.status_code == 404, refused.text
