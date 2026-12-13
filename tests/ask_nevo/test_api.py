from uuid import UUID, uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from nevo.api.ask_nevo import router
from nevo.api.auth import authenticated_principal
from nevo.api.consent import require_learning_consent_if_student
from nevo.api.dependencies import database_session
from nevo.ask_nevo.service import AskNevoService
from nevo.domain.ask_nevo.entities import AskNevoResponse
from nevo.domain.ask_nevo.vocabulary import AskNevoQuestionCategory
from nevo.domain.auth.entities import AuthPrincipal

INTERACTION_ID = UUID("00000000-0000-4000-8000-000000000001")
CALL_ID = UUID("00000000-0000-4000-8000-000000000002")


class FakeAskNevoService(AskNevoService):
    def __init__(self) -> None:
        self.requests = []
        self.helpful = None

    async def ask(self, *, actor_user_id, request):
        self.requests.append((actor_user_id, request))
        return AskNevoResponse(
            answer="Let's use the current example and try one smaller step.",
            can_help=True,
            cannot_help_reason=None,
            question_category=AskNevoQuestionCategory.LESSON_HELP,
            interaction_id=INTERACTION_ID,
            ai_gateway_call_id=CALL_ID,
        )

    async def record_helpfulness(self, *, actor_user_id, interaction_id, helpful):
        self.helpful = (interaction_id, helpful)
        return True


class FakeSession:
    def __init__(self, principal: AuthPrincipal) -> None:
        self._principal = principal

    async def get(self, model, record_id):
        del model, record_id
        return type("Interaction", (), {"actor_user_id": self._principal.user_id})()


def client_for(role: str = "student") -> tuple[TestClient, FakeAskNevoService, AuthPrincipal]:
    principal = AuthPrincipal(user_id=uuid4(), role=role, session_id=uuid4())
    service = FakeAskNevoService()
    app = FastAPI()
    app.state.ask_nevo_service = service
    app.dependency_overrides[authenticated_principal] = lambda: principal
    app.dependency_overrides[database_session] = lambda: FakeSession(principal)
    # Asking is gated on the learner not having been withdrawn. These tests
    # are about the answer, so the gate stands open; that it is attached at
    # all is held by tests/consent/test_withdrawal_is_enforced.py.
    app.dependency_overrides[require_learning_consent_if_student] = lambda: None
    app.include_router(router)
    return TestClient(app), service, principal


def test_student_ask_nevo_returns_answer() -> None:
    client, service, principal = client_for()

    response = client.post(
        "/api/v1/ask-nevo/",
        json={
            "role": "student",
            "currentPage": "lesson_completed",
            "contextIds": {
                "studentId": str(principal.user_id),
                "lessonId": str(uuid4()),
                "segmentId": "segment-1",
            },
            "question": "Can you explain this?",
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["questionCategory"] == "lesson_help"
    assert body["interactionId"] == str(INTERACTION_ID)
    assert service.requests[0][1].current_page == "lesson_completed"


def test_student_uses_guided_help_instead_of_chat_inside_a_lesson() -> None:
    client, service, _ = client_for()
    response = client.post(
        "/api/v1/ask-nevo/",
        json={
            "role": "student",
            "currentPage": "lesson_player",
            "contextIds": {},
            "question": "Can you help?",
        },
    )
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "use_lesson_guidance"
    assert service.requests == []


def test_student_ask_nevo_rejects_other_student_context() -> None:
    client, service, _ = client_for()

    response = client.post(
        "/api/v1/ask-nevo/",
        json={
            "role": "student",
            "currentPage": "lesson_player",
            "contextIds": {"studentId": str(uuid4())},
            "question": "Can you explain this?",
        },
    )

    assert response.status_code == 403
    assert service.requests == []


def test_records_helpfulness_signal() -> None:
    client, service, _ = client_for()

    response = client.post(
        f"/api/v1/ask-nevo/{INTERACTION_ID}/helpfulness",
        json={"helpful": True},
    )

    assert response.status_code == 204
    assert service.helpful == (INTERACTION_ID, True)


def test_an_asker_cannot_claim_a_role_they_do_not_hold() -> None:
    """The role decides the toolset, so a learner claiming to be a teacher
    would otherwise be handed the roster."""
    from nevo.domain.ask_nevo.vocabulary import AskNevoRole

    client, _, _ = client_for(role="student")

    response = client.post(
        "/api/v1/ask-nevo/",
        json={
            "role": AskNevoRole.TEACHER.value,
            "currentPage": "teacher_dashboard",
            "question": "Who needs attention in my class?",
            "contextIds": {},
        },
    )

    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "ask_role_forbidden"


def test_an_administrator_may_also_ask_as_a_teacher() -> None:
    """A SENCO reading one class is doing a teacher's job."""
    from nevo.domain.ask_nevo.vocabulary import AskNevoRole

    for asking in (AskNevoRole.ADMIN, AskNevoRole.TEACHER):
        client, _, _ = client_for(role="senco_admin")

        response = client.post(
            "/api/v1/ask-nevo/",
            json={
                "role": asking.value,
                "currentPage": "teacher_dashboard",
                "question": "How is the class getting on?",
                "contextIds": {},
            },
        )

        assert response.status_code == 200, asking


def test_the_answer_says_which_conversation_it_belongs_to() -> None:
    """Send it back as contextIds.threadId to continue the same chat."""
    client, _, _ = client_for()

    body = client.post(
        "/api/v1/ask-nevo/",
        json={
            "role": "student",
            "currentPage": "home",
            "contextIds": {},
            "question": "What is a fraction?",
        },
    ).json()

    assert "threadId" in body


def test_the_chat_endpoints_are_in_the_contract() -> None:
    from nevo.main import app

    paths = app.openapi()["paths"]

    assert "/api/v1/ask-nevo/threads" in paths
    assert "get" in paths["/api/v1/ask-nevo/threads"]
    thread = paths["/api/v1/ask-nevo/threads/{thread_id}"]
    assert "get" in thread
    # Someone can throw away a conversation they had.
    assert "delete" in thread


def test_s107_a_teacher_answer_about_a_child_carries_follow_up_actions() -> None:
    client, _, principal = client_for("teacher")
    child = uuid4()

    class Named:
        first_name = "Tunde"
        actor_user_id = principal.user_id

    async def named(model, record_id):
        del model, record_id
        return Named()

    client.app.dependency_overrides[database_session] = lambda: type(
        "S", (), {"get": staticmethod(named)}
    )()
    response = client.post(
        "/api/v1/ask-nevo/",
        json={
            "role": "teacher",
            "currentPage": "teacher_student_profile",
            "contextIds": {"studentId": str(child)},
            "question": "How is Tunde doing?",
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["actions"] == [
        {
            "kind": "open_profile",
            "label": "Open Tunde's profile",
            "target": f"/teacher/students/{child}",
        },
        {
            "kind": "recommend_lesson",
            "label": "Recommend a lesson",
            "target": f"/teacher/students/{child}?recommend=1",
        },
    ]
