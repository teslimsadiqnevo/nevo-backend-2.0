"""/me Phase 1: an individual registers, verifies, signs in and reads who they are.

Against a real, disposable Postgres at ME_TEST_DATABASE_URL (migrated to
head), because the parts that matter - the unique address, the code digest,
the attempt counting - live in the database.
"""

import asyncio
import os
import re
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

URL = os.getenv("ME_TEST_DATABASE_URL", "")
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]

PASSWORD = "correct horse battery"


class CapturingMailer:
    """Stands in for Resend and keeps what it was asked to send."""

    def __init__(self) -> None:
        self.sent: list[dict[str, str]] = []

    async def send(self, *, to, subject, text, html=None, attachment=None) -> None:
        self.sent.append({"to": to, "subject": subject, "text": text})

    def code_for(self, email: str) -> str:
        texts = [item["text"] for item in self.sent if item["to"] == email]
        return re.search(r"\b(\d{6})\b", texts[-1]).group(1)


@pytest.fixture
def me(monkeypatch):
    parsed = make_url(URL)
    assert parsed.host in {"127.0.0.1", "localhost"}
    assert parsed.database == "nevo_me_tests"

    monkeypatch.setenv("AUTH_PASSWORD_PEPPER", "p" * 40)
    monkeypatch.setenv("AUTH_PIN_PEPPER", "i" * 40)
    monkeypatch.setenv("AUTH_SESSION_PEPPER", "s" * 40)
    monkeypatch.setenv("ME_REGISTRATION_ENABLED", "true")

    from nevo.api import product_auth
    from nevo.api.application_attention import router as attention_router
    from nevo.api.auth import router as auth_router
    from nevo.api.billing import router as billing_router
    from nevo.api.consent import get_consent_service
    from nevo.api.consent import router as consent_router
    from nevo.api.dependencies import database_session
    from nevo.api.frontend_unblockers import router as unblockers_router
    from nevo.api.guardian_consent import router as guardian_router
    from nevo.api.individual_auth import router as individual_router
    from nevo.api.learning_readiness import router as readiness_router
    from nevo.api.mastery import router as mastery_router
    from nevo.api.me_billing import router as me_billing_router
    from nevo.api.me_calibration import router as me_calibration_router
    from nevo.api.me_mastery import router as me_mastery_router
    from nevo.api.me_usage import router as usage_router
    from nevo.api.product_learning import router as learning_router
    from nevo.auth.config import AuthSettings
    from nevo.auth.wiring import build_auth_service
    from nevo.core.config import get_settings
    from nevo.mastery.wiring import build_mastery_service
    from nevo.notifications.email import ResendEmailDelivery

    get_settings.cache_clear()
    product_auth.credential_hasher.cache_clear()

    engine = create_async_engine(URL, poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    class Mailer(CapturingMailer, ResendEmailDelivery):
        configured = True
        frontend_base_url = "https://app.nevolearning-tests.com"

        def __init__(self) -> None:
            CapturingMailer.__init__(self)

    mailer = Mailer()
    app = FastAPI()
    app.include_router(auth_router)
    app.include_router(individual_router)
    app.include_router(learning_router)
    app.include_router(unblockers_router)
    app.include_router(product_auth.router)
    app.include_router(guardian_router)
    app.include_router(readiness_router)
    app.include_router(usage_router)
    app.include_router(me_billing_router)
    app.include_router(billing_router)
    app.include_router(me_mastery_router)
    app.include_router(me_calibration_router)
    app.include_router(mastery_router)
    app.include_router(attention_router)
    app.include_router(consent_router)
    # The school consent service is never consulted for a /me learner.
    app.dependency_overrides[get_consent_service] = lambda: None
    app.state.db_sessions = sessions
    app.state.mastery_service = build_mastery_service(sessions)
    app.state.auth_service = build_auth_service(sessions, AuthSettings())
    app.state.email_delivery = mailer

    async def session_override():
        async with sessions() as session:
            yield session

    app.dependency_overrides[database_session] = session_override
    client = TestClient(app, raise_server_exceptions=False)
    yield client, mailer, sessions
    get_settings.cache_clear()
    product_auth.credential_hasher.cache_clear()
    asyncio.run(engine.dispose())


def _address() -> str:
    return f"learner-{uuid4().hex[:10]}@nevolearning-tests.com"


def _register(client, email, born=date(2001, 5, 1)):
    return client.post(
        "/api/v1/auth/register",
        json={
            "firstName": "Ada",
            "email": email,
            "password": PASSWORD,
            "dateOfBirth": born.isoformat(),
            "acceptTerms": True,
        },
    )


def _login(client, email):
    return client.post("/api/v1/auth/login/password", json={"email": email, "password": PASSWORD})


def test_register_verify_login_and_read_who_i_am(me):
    client, mailer, _ = me
    email = _address()

    assert _register(client, email).status_code == 202
    refused = _login(client, email)
    assert refused.status_code == 403
    assert refused.json()["detail"]["code"] == "email_unverified"

    wrong = client.post("/api/v1/auth/verify-email", json={"email": email, "code": "000000"})
    if mailer.code_for(email) != "000000":
        assert wrong.status_code == 400
        assert wrong.json()["detail"]["code"] == "verification_code_invalid"

    verified = client.post(
        "/api/v1/auth/verify-email", json={"email": email, "code": mailer.code_for(email)}
    )
    assert verified.status_code == 200
    token = verified.json()["accessToken"]

    who = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert who.status_code == 200
    body = who.json()
    assert body["accountType"] == "individual"
    assert body["emailVerified"] is True
    assert body["consent"] == {"required": False, "state": "not_required"}
    assert "schoolId" not in body  # omitted, not empty

    assert _login(client, email).status_code == 200


def test_an_address_in_use_gets_the_same_answer_and_no_second_account(me):
    client, mailer, sessions = me
    email = _address()
    assert _register(client, email).status_code == 202
    sent = len(mailer.sent)

    again = _register(client, email.upper())

    assert again.status_code == 202
    assert again.json() == {"status": "accepted", "resendAfterSeconds": 120}
    assert len(mailer.sent) == sent

    from nevo.db.models.account import User

    async def count():
        async with sessions() as session:
            return await session.scalar(
                select(func.count()).select_from(User).where(func.lower(User.email) == email)
            )

    assert asyncio.run(count()) == 1


def test_an_under_18_is_registered_with_consent_outstanding(me):
    client, mailer, _ = me
    email = _address()
    today = datetime.now(UTC).date()
    born = date(today.year - 16, 1, 1)

    assert _register(client, email, born=born).status_code == 202
    token = client.post(
        "/api/v1/auth/verify-email", json={"email": email, "code": mailer.code_for(email)}
    ).json()["accessToken"]

    body = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}).json()
    assert body["consent"] == {"required": True, "state": "outstanding"}


def test_wrong_codes_pause_verification(me):
    client, mailer, _ = me
    email = _address()
    _register(client, email)
    real = mailer.code_for(email)
    wrong = "111111" if real != "111111" else "222222"

    statuses = [
        client.post("/api/v1/auth/verify-email", json={"email": email, "code": wrong}).status_code
        for _ in range(6)
    ]

    assert statuses[:5] == [400] * 5
    assert statuses[5] == 429
    # Even the right code waits out the pause.
    paused = client.post("/api/v1/auth/verify-email", json={"email": email, "code": real})
    assert paused.status_code == 429


def test_resend_is_held_by_the_mail_limiter_without_saying_so(me):
    client, mailer, _ = me
    email = _address()
    _register(client, email)
    sent = len(mailer.sent)

    held = client.post("/api/v1/auth/verify-email/resend", json={"email": email})
    unknown = client.post("/api/v1/auth/verify-email/resend", json={"email": _address()})

    assert held.status_code == unknown.status_code == 202
    assert len(mailer.sent) == sent


def test_a_verified_individual_cannot_reach_a_school_route(me):
    client, mailer, _ = me
    email = _address()
    _register(client, email)
    token = client.post(
        "/api/v1/auth/verify-email", json={"email": email, "code": mailer.code_for(email)}
    ).json()["accessToken"]

    response = client.get(
        f"/api/v1/students/{uuid4()}/profile", headers={"Authorization": f"Bearer {token}"}
    )

    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "school_account_required"


def test_registration_is_absent_while_the_flag_is_off(me, monkeypatch):
    client, _, _ = me
    from nevo.core.config import get_settings

    monkeypatch.setenv("ME_REGISTRATION_ENABLED", "false")
    get_settings.cache_clear()

    assert _register(client, _address()).status_code == 404


def test_a_school_cannot_invite_an_address_held_by_an_individual(me):
    client, _, sessions = me
    email = _address()
    _register(client, email)

    from nevo.api.product_auth import InvitationRequest, _create_invitation

    async def invite():
        async with sessions() as session:
            await _create_invitation(InvitationRequest(email=email), object(), session, None)

    with pytest.raises(HTTPException) as refused:
        asyncio.run(invite())
    assert refused.value.status_code == 409
    assert refused.value.detail["code"] == "email_held_by_individual_account"


def test_password_reset_reaches_an_individual_account(me):
    client, mailer, _ = me
    email = _address()
    _register(client, email)
    client.post("/api/v1/auth/verify-email", json={"email": email, "code": mailer.code_for(email)})

    requested = client.post("/api/v1/auth/password-reset/request", json={"email": email})
    assert requested.status_code == 200
    link = mailer.sent[-1]["text"]
    token = re.search(r"token=([\w-]+)", link).group(1)
    assert "for=me" in link  # S132: the link says whose sign-in it ends on

    done = client.post(
        "/api/v1/auth/password-reset/complete",
        json={"token": token, "password": "a brand new passphrase"},
    )
    assert done.status_code == 200
    assert done.json() == {
        "status": "password_updated",
        "accountType": "individual",  # ME-K19
        "signInFor": "me",  # S132
    }
    signed_in = client.post(
        "/api/v1/auth/login/password",
        json={"email": email, "password": "a brand new passphrase"},
    )
    assert signed_in.status_code == 200


def test_the_two_date_of_birth_refusals_have_their_own_codes(me):
    """ME-K23: the sign-up screen tells them apart by type, not by wording."""
    client, _, _ = me

    def refused(born):
        response = _register(client, _address(), born=born)
        assert response.status_code == 422, response.text
        (error,) = [e for e in response.json()["detail"] if e["loc"][-1] == "dateOfBirth"]
        return error["type"]

    assert refused(date.today() + timedelta(days=1)) == "date_of_birth_in_future"
    assert refused(date(1880, 1, 1)) == "date_of_birth_implausible"


def test_signing_up_again_before_verifying_sends_a_fresh_code(me):
    """ME-K21: they used to wait for a code that never came."""
    client, mailer, sessions = me
    email = _address()
    _register(client, email)
    first = mailer.code_for(email)
    # Inside the resend pause nothing more goes out: the first code still works.
    assert _register(client, email).status_code == 202
    assert len([item for item in mailer.sent if item["to"] == email]) == 1

    async def past_the_pause():
        from sqlalchemy import update

        from nevo.auth.individual import RESEND_INTERVAL
        from nevo.db.models.account import User
        from nevo.db.models.auth import EmailConfirmation

        async with sessions.begin() as session:
            owner = select(User.id).where(User.email == email).scalar_subquery()
            await session.execute(
                update(EmailConfirmation)
                .where(EmailConfirmation.user_id == owner)
                .values(created_at=EmailConfirmation.created_at - RESEND_INTERVAL)
            )

    asyncio.run(past_the_pause())
    again = _register(client, email)

    assert again.status_code == 202
    codes = [item for item in mailer.sent if item["to"] == email]
    assert len(codes) == 2
    verified = client.post(
        "/api/v1/auth/verify-email", json={"email": email, "code": mailer.code_for(email)}
    )
    assert verified.status_code == 200, (first, verified.text)


def test_signing_up_with_a_verified_address_tells_its_owner(me, monkeypatch):
    """ME-K21: the screen's 202 is unchanged; the owner's inbox gets the answer."""
    from nevo.auth import individual
    from nevo.notifications import me_copy
    from nevo.ops.support_alerts import Throttle

    client, mailer, _ = me
    email = _address()
    _register(client, email)
    client.post("/api/v1/auth/verify-email", json={"email": email, "code": mailer.code_for(email)})
    sent = len(mailer.sent)

    # The switch stops every send.
    monkeypatch.setattr(me_copy, "ALREADY_REGISTERED_APPROVED", False)
    assert _register(client, email).status_code == 202
    assert len(mailer.sent) == sent

    monkeypatch.setattr(me_copy, "ALREADY_REGISTERED_APPROVED", True)
    monkeypatch.setattr(individual, "_ALREADY_REGISTERED", Throttle(timedelta(hours=1)))
    assert _register(client, email).status_code == 202
    assert _register(client, email).status_code == 202  # within the hour: no second email

    told = [item for item in mailer.sent[sent:] if item["to"] == email]
    assert [item["subject"] for item in told] == [me_copy.ALREADY_REGISTERED_SUBJECT]
    # Lydia's wording, with the way in: the button's link is in the text too.
    assert told[0]["text"].startswith("Hello")
    assert "You already have a Nevo account with this email address" in told[0]["text"]
    assert "/me/sign-in" in told[0]["text"]
    assert "someone tried" not in told[0]["text"]


def test_the_code_screen_is_told_how_long_to_count_down(me):
    """ME-K9: the same number for every address, so it gives nothing away."""
    client, _, _ = me
    email = _address()

    registered = _register(client, email).json()
    known = client.post("/api/v1/auth/verify-email/resend", json={"email": email}).json()
    unknown = client.post("/api/v1/auth/verify-email/resend", json={"email": _address()}).json()

    assert registered["resendAfterSeconds"] == 120
    assert known == unknown == {"status": "accepted", "resendAfterSeconds": 120}


def test_a_me_learner_can_change_their_password(me):
    """ME-K1: password change is open to /me (settings: tests/auth/test_account_scope.py)."""
    client, mailer, _ = me
    email = _address()
    _register(client, email)
    token = client.post(
        "/api/v1/auth/verify-email", json={"email": email, "code": mailer.code_for(email)}
    ).json()["accessToken"]
    auth = {"Authorization": f"Bearer {token}"}

    changed = client.post(
        "/api/v1/auth/password/change",
        headers=auth,
        json={
            "currentPassword": PASSWORD,
            "newPassword": "another long passphrase",
            "endOtherSessions": False,
        },
    )
    assert changed.status_code == 200, changed.text
    signed_in = client.post(
        "/api/v1/auth/login/password",
        json={"email": email, "password": "another long passphrase"},
    )
    assert signed_in.status_code == 200


def test_the_consent_gate_answers_a_me_learner_from_their_own_consent(me):
    """An adult needs nobody's consent; one under eighteen waits on a guardian.

    The school answer (no consent record) said every /me learner was blocked.
    """
    client, mailer, _ = me

    def gate(born):
        email = _address()
        _register(client, email, born=born)
        token = client.post(
            "/api/v1/auth/verify-email", json={"email": email, "code": mailer.code_for(email)}
        ).json()["accessToken"]
        return client.get(
            "/api/v1/students/me/consent-gate", headers={"Authorization": f"Bearer {token}"}
        )

    adult = gate(date(2001, 5, 1))
    minor = gate(date(date.today().year - 15, 1, 1))

    assert adult.status_code == 200, adult.json()
    assert adult.json()["granted"] is True and adult.json()["blocked"] is False
    assert adult.json()["notRequired"] is True
    assert minor.status_code == 200, minor.json()
    assert minor.json()["blocked"] is True and minor.json()["status"] == "not_sent"
    assert "notRequired" not in minor.json()


def test_a_closed_account_is_told_so_and_never_sent_a_code(me, monkeypatch):
    """A closed /me account, even one never verified, gets the closed email."""
    from sqlalchemy import update

    from nevo.auth import individual
    from nevo.db.models.account import User
    from nevo.ops.support_alerts import Throttle

    client, mailer, sessions = me
    email = _address()
    _register(client, email)
    monkeypatch.setattr(individual, "_ALREADY_REGISTERED", Throttle(timedelta(hours=1)))

    async def close():
        async with sessions.begin() as session:
            await session.execute(
                update(User)
                .where(User.email == email)
                .values(status="deactivated", deactivated_at=datetime.now(UTC))
            )

    asyncio.run(close())
    sent = len(mailer.sent)
    assert _register(client, email).status_code == 202

    told = [item for item in mailer.sent[sent:] if item["to"] == email]
    assert [item["subject"] for item in told] == ["About your Nevo sign-up"]
    assert "support@nevolearning.com" in told[0]["text"]
    assert "Sign in:" not in told[0]["text"]
