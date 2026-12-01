"""S53: activation keeps what it could not send, readable after activation."""

import asyncio
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
from fastapi import FastAPI

from tests.integration.test_me_identity import URL

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]


def _paid_school_awaiting_activation(sessions):
    from nevo.db.models.account import School, User
    from nevo.db.models.billing import Invoice
    from nevo.db.models.onboarding import OnboardingRow, SchoolOnboarding
    from nevo.domain.onboarding.vocabulary import OnboardingRowKind, OnboardingStage

    tag = uuid.uuid4().hex[:6]

    async def run():
        async with sessions.begin() as session:
            school = School(
                name="S53",
                school_code=uuid.uuid4().hex[:10].upper(),
                school_url_slug=f"s53-{tag}",
            )
            session.add(school)
            await session.flush()
            admin = User(
                school_id=school.id,
                role="other_admin",
                status="active",
                auth_method="email_password",
                email=f"admin-{tag}@nevolearning-tests.com",
            )
            invoice = Invoice(
                invoice_number=f"T-{tag}",
                school_id=school.id,
                issued_at=date.today(),
                amount=Decimal("10.00"),
                status="paid",
                due_at=date.today() + timedelta(days=14),
                pdf_url="/x.pdf",
                paid_at=datetime.now(UTC),
            )
            session.add_all([admin, invoice])
            await session.flush()
            record = SchoolOnboarding(
                school_id=school.id, stage=OnboardingStage.AWAITING_PAYMENT, invoice_id=invoice.id
            )
            session.add(record)
            await session.flush()

            def row(n, kind, values):
                return OnboardingRow(
                    onboarding_id=record.id,
                    kind=kind,
                    row_number=n,
                    values=values,
                    class_name="JSS 1A",
                    normalised_class_name="jss 1a",
                )

            session.add_all(
                [
                    row(
                        1,
                        OnboardingRowKind.TEACHER,
                        {
                            "first_name": "Ada",
                            "last_name": "Fails",
                            "email": f"fail-{tag}@nevolearning-tests.com",
                            "subject": "Maths",
                            "class": "JSS 1A",
                        },
                    ),
                    row(
                        2,
                        OnboardingRowKind.TEACHER,
                        {
                            "first_name": "Bola",
                            "last_name": "Sends",
                            "email": f"ok-{tag}@nevolearning-tests.com",
                            "subject": "English",
                            "class": "JSS 1A",
                        },
                    ),
                    row(
                        3,
                        OnboardingRowKind.STUDENT,
                        {
                            "first_name": "Chi",
                            "last_name": "Refused",
                            "class": "JSS 1A",
                            "date_of_birth": "2014-01-01",
                            "admission_number": f"A1-{tag}",
                            "guardian_email": f"bad-{tag}@nevolearning-tests.com",
                        },
                    ),
                    row(
                        4,
                        OnboardingRowKind.STUDENT,
                        {
                            "first_name": "Dayo",
                            "last_name": "Fine",
                            "class": "JSS 1A",
                            "date_of_birth": "2014-01-01",
                            "admission_number": f"A2-{tag}",
                            "guardian_email": f"good-{tag}@nevolearning-tests.com",
                        },
                    ),
                ]
            )
            return admin.id

    return asyncio.run(run())


def _client(sessions, admin_id):
    from nevo.api.auth import authenticated_principal
    from nevo.api.dependencies import database_session
    from nevo.api.onboarding import router
    from nevo.auth.entities import AuthPrincipal
    from nevo.notifications.email import ResendEmailDelivery

    class Mailer(ResendEmailDelivery):
        configured = True
        frontend_base_url = "https://app.nevolearning-tests.com"

        def __init__(self) -> None:
            pass

        async def send(self, *, to, subject, text, html=None, attachment=None) -> None:
            if to.startswith("fail-"):
                raise RuntimeError("bounced")

    class Consent:
        async def request_parent_consent(self, actor, *, parent_contact, **_):
            if parent_contact.startswith("bad-"):
                raise RuntimeError("refused")

    app = FastAPI()
    app.include_router(router)
    app.state.email_delivery = Mailer()
    app.state.consent_service = Consent()

    async def db():
        async with sessions() as session:
            yield session

    app.dependency_overrides[database_session] = db
    app.dependency_overrides[authenticated_principal] = lambda: AuthPrincipal(
        user_id=admin_id, role="other_admin", session_id=uuid.uuid4()
    )
    return app


def _call(app, method, path):
    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://t"
        ) as client:
            return await client.request(method, path)

    return asyncio.run(run())


def test_activation_keeps_structured_failures_and_counts(me):
    _, _, sessions = me
    admin_id = _paid_school_awaiting_activation(sessions)
    app = _client(sessions, admin_id)

    activated = _call(app, "POST", "/api/v1/onboarding/activate")
    assert activated.status_code == 200, activated.text
    body = activated.json()
    assert body["teacherInvitationsSent"] == 1
    assert body["parentRequestsSent"] == 1
    kinds = {(item["kind"], item["name"]) for item in body["deliveryFailures"]}
    assert kinds == {("teacher_invitation", "Ada Fails"), ("parent_request", "Chi Refused")}
    assert all(uuid.UUID(item["userId"]) for item in body["deliveryFailures"])
    assert len(body["deliveryWarnings"]) == 2

    # Readable after activation, from the plain read.
    later = _call(app, "GET", "/api/v1/onboarding").json()
    assert later["deliveryFailures"] == body["deliveryFailures"]
    assert later["teacherInvitationsSent"] == 1
    assert later["parentRequestsSent"] == 1
