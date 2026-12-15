"""S18: drafting a progress report (POST /api/v1/exports/iep) end to end."""

import asyncio
import uuid
from datetime import date
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from tests.integration.test_me_identity import URL

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]


def _school(sessions):
    from nevo.db.models.account import Class, School, StudentClassEnrollment, User
    from nevo.db.models.permission import LearningSupportGrant

    async def run():
        async with sessions.begin() as session:
            school = School(
                name="S18 Academy",
                school_code=uuid.uuid4().hex[:10].upper(),
                school_url_slug=f"s18-{uuid.uuid4().hex[:8]}",
            )
            session.add(school)
            await session.flush()
            admin = User(
                school_id=school.id,
                role="senco_admin",
                status="active",
                auth_method="email_password",
                first_name="Sena",
                last_name="Co",
                email=f"s-{uuid.uuid4().hex[:6]}@nevolearning-tests.com",
            )
            child = User(
                school_id=school.id,
                role="student",
                status="active",
                auth_method="pin",
                first_name="Amara",
                last_name="Demo",
                login_identifier=f"NV-{uuid.uuid4().hex[:6]}",
            )
            school_class = Class(school_id=school.id, name="JSS 1A")
            session.add_all([admin, child, school_class])
            await session.flush()
            session.add_all(
                [
                    StudentClassEnrollment(student_id=child.id, class_id=school_class.id),
                    LearningSupportGrant(
                        school_id=school.id, holder_user_id=admin.id, granted_by_user_id=admin.id
                    ),
                ]
            )
            return admin.id, child.id

    return asyncio.run(run())


class _Gateway:
    """Stands in for the model: what it writes, or the failure it raises."""

    def __init__(self, failure=None):
        self.failure = failure

    async def generate(self, request):
        if self.failure is not None:
            raise self.failure
        return SimpleNamespace(text="## Progress\n\nSteady progress.", call_id=None)


def _app(sessions, user_id, gateway):
    from nevo.api.auth import authenticated_principal
    from nevo.api.dependencies import database_session
    from nevo.api.exports import router
    from nevo.domain.auth.entities import AuthPrincipal
    from nevo.exports.wiring import build_iep_export_service

    app = FastAPI()
    app.include_router(router)
    app.state.iep_export_service = build_iep_export_service(sessions, gateway)

    async def db():
        async with sessions() as session:
            yield session

    app.dependency_overrides[database_session] = db
    app.dependency_overrides[authenticated_principal] = lambda: AuthPrincipal(
        user_id=user_id, role="senco_admin", session_id=uuid.uuid4()
    )
    return app


def _draft(sessions, gateway):
    admin_id, child_id = _school(sessions)
    app = _app(sessions, admin_id, gateway)

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://t",
        ) as client:
            return await client.post(
                "/api/v1/exports/iep",
                json={
                    "studentId": str(child_id),
                    "periodStart": str(date(2026, 9, 1)),
                    "periodEnd": str(date(2026, 11, 30)),
                },
            )

    return asyncio.run(run())


def test_a_progress_report_drafts(me):
    _, _, sessions = me
    response = _draft(sessions, _Gateway())
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "draft"
    assert "Steady progress" in response.json()["exportContent"]


@pytest.mark.parametrize(
    ("failure", "status_code", "code"),
    [
        ("safety", 503, "safety_check_unavailable"),
        ("provider", 503, "provider_unavailable"),
    ],
)
def test_a_failed_draft_says_why_instead_of_a_500(me, failure, status_code, code):
    from nevo.ai_gateway.errors import ProviderUnavailableError
    from nevo.ai_gateway.safety import SafetyUnavailable

    _, _, sessions = me
    error = SafetyUnavailable() if failure == "safety" else ProviderUnavailableError()
    response = _draft(sessions, _Gateway(error))
    assert response.status_code == status_code, response.text
    assert response.json()["detail"]["code"] == code
    assert response.json()["detail"]["message"]


def test_the_writer_is_not_sent_record_ids():
    from nevo.exports.service import for_the_writer

    evidence = {
        "student": {"id": "a1", "name": "Learner"},
        "escalations": [{"teacherId": "t1", "teacherNote": "keen"}],
        "interventionRecommendations": [{"attentionFlagId": "f1", "recommendationText": "x"}],
    }
    sent = for_the_writer(evidence)
    assert sent == {
        "student": {"name": "Learner"},
        "escalations": [{"teacherNote": "keen"}],
        "interventionRecommendations": [{"recommendationText": "x"}],
    }
    assert evidence["student"]["id"] == "a1"
