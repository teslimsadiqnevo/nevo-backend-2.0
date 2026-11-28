"""Harness spec section 5: seeded data is separable by construction.

Seeded accounts are marked, reports cannot include them, and nothing seeded
can reach a real inbox, a real guardian or a real payment.
"""

import asyncio
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from tests.integration.test_me_billing import FakePaystack, _signed_in
from tests.integration.test_me_identity import URL

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]


def _run(sessions, sql, **params):
    async def go():
        async with sessions.begin() as session:
            result = await session.execute(text(sql), params)
            return result.all() if result.returns_rows else None

    return asyncio.run(go())


def _user_id(sessions, email):
    return _run(sessions, "SELECT id FROM users WHERE email = :e", e=email)[0][0]


def _make_synthetic(sessions, user_id, email):
    _run(
        sessions,
        "UPDATE users SET synthetic = true, email = :e WHERE id = :id",
        e=email,
        id=user_id,
    )


def test_a_seeded_account_cannot_hold_a_real_address(me):
    client, mailer, sessions = me
    email, _ = _signed_in(client, mailer)

    with pytest.raises(IntegrityError):
        _run(sessions, "UPDATE users SET synthetic = true WHERE email = :e", e=email)


def test_reports_cannot_see_a_seeded_learner_or_their_purchase(me):
    client, mailer, sessions = me
    real_email, _ = _signed_in(client, mailer)
    seeded_email, _ = _signed_in(client, mailer)
    real, seeded = _user_id(sessions, real_email), _user_id(sessions, seeded_email)
    _make_synthetic(sessions, seeded, f"seeded-{seeded.hex[:8]}@nevo.test")
    for learner in (real, seeded):
        _run(
            sessions,
            """
            INSERT INTO me_purchases (id, learner_id, tier_key, amount_minor, currency,
                                      reference, status, created_at, period_start, period_end)
            VALUES (gen_random_uuid(), :id, 'monthly_12', 249900, 'NGN',
                    'me-test-' || substr(md5(random()::text), 1, 12), 'success', now(),
                    now(), now() + interval '1 month')
            """,
            id=learner,
        )

    people = {row[0] for row in _run(sessions, "SELECT id FROM reporting.users")}
    bought = {row[0] for row in _run(sessions, "SELECT learner_id FROM reporting.me_purchases")}

    assert real in people and seeded not in people
    assert real in bought and seeded not in bought


def test_a_seeded_school_drops_out_of_every_school_report(me):
    _, _, sessions = me
    rows = _run(
        sessions,
        """
        INSERT INTO schools (id, name, school_code, school_url_slug, auth_method, synthetic)
        VALUES (gen_random_uuid(), 'Seeded School', :code, :code, 'pin', true)
        RETURNING id
        """,
        code=f"SEED-{datetime.now(UTC):%H%M%S%f}",
    )
    school = rows[0][0]

    assert school not in {r[0] for r in _run(sessions, "SELECT id FROM reporting.schools")}
    assert school in {r[0] for r in _run(sessions, "SELECT id FROM public.schools")}


def test_a_seeded_learner_cannot_name_a_real_guardian(me):
    client, mailer, sessions = me
    email, auth = _signed_in(client, mailer, born=date(2011, 3, 1))
    user = _user_id(sessions, email)
    _make_synthetic(sessions, user, f"seeded-{user.hex[:8]}@nevo.test")
    before = len(mailer.sent)

    refused = client.post(
        "/api/v1/me/guardian-invite", headers=auth, json={"contact": "a.real.parent@gmail.com"}
    )

    assert refused.status_code == 422
    assert refused.json()["detail"]["code"] == "synthetic_contact_not_reserved"
    assert len(mailer.sent) == before


def test_a_seeded_learner_cannot_pay_against_a_live_key(me, monkeypatch):
    client, mailer, sessions = me
    from nevo.core.config import get_settings
    from nevo.payments.config import PaystackSettings

    monkeypatch.setenv("ME_BILLING_ENABLED", "true")
    get_settings.cache_clear()
    fake = FakePaystack()
    fake.install(client.app, sessions)
    live = PaystackSettings(PAYSTACK_SECRET_KEY="sk_live_" + "x" * 40)
    client.app.state.payment_service._client._settings = live

    email, auth = _signed_in(client, mailer)
    user = _user_id(sessions, email)
    _make_synthetic(sessions, user, f"seeded-{user.hex[:8]}@nevo.test")

    refused = client.post("/api/v1/me/checkout", headers=auth, json={"tier": "monthly_12"})

    assert refused.status_code == 403
    assert refused.json()["detail"]["code"] == "synthetic_account_live_payments"
    assert fake.initialized == []
