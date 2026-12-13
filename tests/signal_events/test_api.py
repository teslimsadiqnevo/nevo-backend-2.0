from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from nevo.api.auth import authenticated_principal
from nevo.api.dependencies import database_session
from nevo.api.signals import router
from nevo.domain.auth.entities import AuthPrincipal
from nevo.domain.signal_events.vocabulary import SignalEventType
from nevo.signal_events.service import SignalIngestionService

from .fakes import MemorySignalIngestionRepository


def client_for() -> tuple[TestClient, MemorySignalIngestionRepository, AuthPrincipal]:
    repository = MemorySignalIngestionRepository()
    principal = AuthPrincipal(
        user_id=uuid4(),
        role="student",
        session_id=uuid4(),
    )
    app = FastAPI()
    app.state.signal_ingestion_service = SignalIngestionService(repository)
    app.state.consent_service = SimpleNamespace(require_student_consent=AsyncMock())
    app.dependency_overrides[authenticated_principal] = lambda: principal
    # The route looks up the lesson sitting to check whose it is; these
    # batches name sittings that were never stored, so there is none to find.
    # It also asks whether the lesson was withdrawn (S52): no assignments here.
    app.dependency_overrides[database_session] = lambda: SimpleNamespace(
        get=AsyncMock(return_value=None),
        execute=AsyncMock(return_value=SimpleNamespace(all=lambda: [])),
    )
    app.include_router(router)
    return TestClient(app), repository, principal


def test_ingests_batched_signal_events_for_authenticated_student() -> None:
    client, repository, principal = client_for()
    session_id = uuid4()
    lesson_id = uuid4()

    response = client.post(
        "/api/signals/",
        json={
            "session": {
                "sessionId": str(session_id),
                "lessonId": str(lesson_id),
                "startedAt": "2026-07-13T12:00:00Z",
                "completionStatus": "in_progress",
            },
            "events": [
                {
                    "sessionId": str(session_id),
                    "eventType": "time_on_segment",
                    "timestamp": "2026-07-13T12:00:05Z",
                    "eventData": {
                        "segmentId": "intro",
                        "durationMs": 5_000,
                        "depthShown": "standard",
                    },
                },
                {
                    "sessionId": str(session_id),
                    "eventType": "modality_suggestion_shown",
                    "timestamp": "2026-07-13T12:00:08Z",
                    "segmentId": "intro",
                    "suggestedModality": "visual",
                    "triggerReason": "low_engagement",
                },
            ],
        },
    )

    assert response.status_code == 202
    assert response.json() == {
        "sessionId": str(session_id),
        "acceptedEvents": 2,
        "lessonWithdrawn": False,
        "lessonWithdrawnReason": None,
        "lessonWithdrawnMessage": None,
    }
    batch = repository.batches[0]
    assert batch.session.student_id == principal.user_id
    assert batch.session.lesson_id == lesson_id
    assert batch.events[0].event_type is SignalEventType.TIME_ON_SEGMENT
    assert batch.events[1].event_data == {
        "segmentId": "intro",
        "suggestedModality": "visual",
        "triggerReason": "low_engagement",
    }


def test_rejects_events_for_a_different_session() -> None:
    client, _, _ = client_for()
    session_id = uuid4()

    response = client.post(
        "/api/signals/",
        json={
            "session": {
                "sessionId": str(session_id),
                "lessonId": str(uuid4()),
                "startedAt": "2026-07-13T12:00:00Z",
            },
            "events": [
                {
                    "sessionId": str(uuid4()),
                    "eventType": "scroll",
                    "timestamp": "2026-07-13T12:00:05Z",
                }
            ],
        },
    )

    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "session_mismatch"


def test_accepts_completion_snapshot() -> None:
    client, repository, _ = client_for()
    session_id = uuid4()

    response = client.post(
        "/api/signals/",
        json={
            "session": {
                "sessionId": str(session_id),
                "lessonId": str(uuid4()),
                "startedAt": "2026-07-13T12:00:00Z",
                "endedAt": "2026-07-13T12:14:00Z",
                "completionStatus": "completed",
                "exitPosition": "segment-8",
                "breakCount": 1,
                "proactiveAdjustmentsCount": 3,
            },
            "events": [
                {
                    "sessionId": str(session_id),
                    "eventType": "modality_switch_outcome",
                    "timestamp": datetime(2026, 7, 13, 12, 13, tzinfo=UTC).isoformat(),
                    "segmentId": "segment-8",
                    "modality": "visual",
                    "comprehensionScore": 0.8,
                    "engagementScore": 0.9,
                    "timeOnSegment": 75_000,
                }
            ],
        },
    )

    assert response.status_code == 202
    snapshot = repository.batches[0].session
    assert snapshot.completion_status.value == "completed"
    assert snapshot.exit_position == "segment-8"
    assert snapshot.break_count == 1
    assert snapshot.proactive_adjustments_count == 3


def test_ingests_ask_nevo_context_signals_without_question_text() -> None:
    client, repository, principal = client_for()
    session_id = uuid4()
    lesson_id = uuid4()
    teacher_id = uuid4()

    response = client.post(
        "/api/signals/",
        json={
            "session": {
                "sessionId": str(session_id),
                "lessonId": str(lesson_id),
                "startedAt": "2026-07-13T12:00:00Z",
            },
            "events": [
                {
                    "sessionId": str(session_id),
                    "eventType": "ask_nevo_question_student",
                    "timestamp": "2026-07-13T12:00:05Z",
                    "studentId": str(principal.user_id),
                    "currentPage": "lesson_player",
                    "lessonId": str(lesson_id),
                    "segmentId": "segment-2",
                    "questionCategory": "comprehension",
                },
                {
                    "sessionId": str(session_id),
                    "eventType": "ask_nevo_question_teacher",
                    "timestamp": "2026-07-13T12:00:10Z",
                    "teacherId": str(teacher_id),
                    "currentPage": "student_profile",
                    "contextStudentId": str(principal.user_id),
                    "contextClassId": str(uuid4()),
                    "contextLessonId": str(lesson_id),
                    "questionCategory": "student_insight",
                },
                {
                    "sessionId": str(session_id),
                    "eventType": "ask_nevo_cannot_help",
                    "timestamp": "2026-07-13T12:00:15Z",
                    "role": "student",
                    "currentPage": "lesson_player",
                },
                {
                    "sessionId": str(session_id),
                    "eventType": "ask_nevo_redirect_used",
                    "timestamp": "2026-07-13T12:00:20Z",
                    "role": "teacher",
                    "currentPage": "connect_thread",
                    "redirectTarget": "message_admin",
                },
            ],
        },
    )

    assert response.status_code == 202
    events = repository.batches[0].events
    assert [event.event_type for event in events] == [
        SignalEventType.ASK_NEVO_QUESTION_STUDENT,
        SignalEventType.ASK_NEVO_QUESTION_TEACHER,
        SignalEventType.ASK_NEVO_CANNOT_HELP,
        SignalEventType.ASK_NEVO_REDIRECT_USED,
    ]
    assert events[0].event_data["questionCategory"] == "comprehension"
    assert "question" not in events[0].event_data


def test_rejects_ask_nevo_signal_with_full_question_text() -> None:
    client, _, principal = client_for()
    session_id = uuid4()
    lesson_id = uuid4()

    response = client.post(
        "/api/signals/",
        json={
            "session": {
                "sessionId": str(session_id),
                "lessonId": str(lesson_id),
                "startedAt": "2026-07-13T12:00:00Z",
            },
            "events": [
                {
                    "sessionId": str(session_id),
                    "eventType": "ask_nevo_question_student",
                    "studentId": str(principal.user_id),
                    "currentPage": "lesson_player",
                    "lessonId": str(lesson_id),
                    "segmentId": "segment-2",
                    "questionCategory": "comprehension",
                    "questionText": "What does this whole paragraph mean?",
                }
            ],
        },
    )

    assert response.status_code == 422
    assert "full text" in response.text


def test_rejects_wrong_ask_nevo_question_category_for_role() -> None:
    client, _, principal = client_for()
    session_id = uuid4()
    lesson_id = uuid4()

    response = client.post(
        "/api/signals/",
        json={
            "session": {
                "sessionId": str(session_id),
                "lessonId": str(lesson_id),
                "startedAt": "2026-07-13T12:00:00Z",
            },
            "events": [
                {
                    "sessionId": str(session_id),
                    "eventType": "ask_nevo_question_student",
                    "studentId": str(principal.user_id),
                    "currentPage": "lesson_player",
                    "lessonId": str(lesson_id),
                    "segmentId": "segment-2",
                    "questionCategory": "student_insight",
                }
            ],
        },
    )

    assert response.status_code == 422
    assert "questionCategory" in response.text
