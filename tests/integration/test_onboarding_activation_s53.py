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


#: Whether the failing teacher's mail bounces; off for the Resend that works.
BOUNCING = {"on": True}


def _client(sessions, admin_id):
    from nevo.api.auth import authenticated_principal
    from nevo.api.dependencies import database_session
    from nevo.api.onboarding import router
    from nevo.domain.auth.entities import AuthPrincipal
    from nevo.notifications.email import ResendEmailDelivery

    class Mailer(ResendEmailDelivery):
        configured = True
        frontend_base_url = "https://app.nevolearning-tests.com"

        def __init__(self) -> None:
            pass

        async def send(self, *, to, subject, text, html=None, attachment=None) -> None:
            if to.startswith("fail-") and BOUNCING["on"]:
                raise RuntimeError("bounced")

    class Consent:
        async def request_parent_consent(self, actor, *, parent_contact, **_):
            if parent_contact.startswith("bad-"):
                raise RuntimeError("refused")

    from nevo.api.product_auth import router as invites

    app = FastAPI()
    app.include_router(router)
    app.include_router(invites)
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


def test_a_resend_that_goes_takes_its_warning_off(me):
    """S53: Resend on a teacher clears that teacher's stored failure."""
    _, _, sessions = me
    admin_id = _paid_school_awaiting_activation(sessions)
    app = _client(sessions, admin_id)
    BOUNCING["on"] = True
    failures = _call(app, "POST", "/api/v1/onboarding/activate").json()["deliveryFailures"]
    teacher = next(item for item in failures if item["kind"] == "teacher_invitation")
    child = next(item for item in failures if item["kind"] == "parent_request")

    BOUNCING["on"] = False
    try:
        sent = _call(app, "PATCH", f"/api/v1/invites/{teacher['userId']}/resend")
    finally:
        BOUNCING["on"] = True
    assert sent.status_code == 200, sent.text
    assert sent.json()["deliveryStatus"] == "sent"
    left = _call(app, "GET", "/api/v1/onboarding").json()
    assert left["deliveryFailures"] == [child]
    assert len(left["deliveryWarnings"]) == 1

    # The parent request: queuing one for the child clears its entry the same way.
    from nevo.db.models.account import User
    from nevo.delivery_failures import clear_delivery_failure

    async def queue():
        async with sessions.begin() as session:
            school_id = (await session.get(User, admin_id)).school_id
            return await clear_delivery_failure(
                session, school_id, kind="parent_request", user_id=uuid.UUID(child["userId"])
            )

    assert asyncio.run(queue()) is True
    assert _call(app, "GET", "/api/v1/onboarding").json()["deliveryFailures"] == []


def test_activation_keeps_what_paying_agreed_to(me):
    """S201: the terms and the acceptable use policy, the version, the day and who."""

    from sqlalchemy import select

    from nevo.db.models.account import User
    from nevo.db.models.product import SchoolAgreement

    _, _, sessions = me
    ids = _paid_school_awaiting_activation(sessions)
    admin_id = ids[0] if isinstance(ids, tuple) else ids
    response = _call(_client(sessions, admin_id), "POST", "/api/v1/onboarding/activate")
    assert response.status_code == 200, response.text

    async def kept():
        async with sessions() as session:
            admin = await session.get(User, admin_id)
            return list(
                await session.scalars(
                    select(SchoolAgreement).where(SchoolAgreement.school_id == admin.school_id)
                )
            )

    rows = asyncio.run(kept())
    assert {row.document for row in rows} == {"school_terms", "acceptable_use"}
    assert {row.accepted_by_user_id for row in rows} == {admin_id}
