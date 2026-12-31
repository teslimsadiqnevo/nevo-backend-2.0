"""The /me scenario harness, asserted by name (harness spec section 6).

Every scenario in nevo.harness.states is seeded and read back through the
same routes the app uses, and the decisions the engine made for it are read
from the decision trace. A failure names the scenario: the test id is the
scenario's name, and every assertion message starts with it.

Seeding (section 2) and the trace (section 2) are asserted together: a seeded
state proves the dashboard has something true to render; the trace proves
the engine decided the right thing about it.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest
from sqlalchemy import select, text

from nevo.auth.security import HmacTokenService
from nevo.db.models.account import User
from nevo.db.models.decision_trace import DecisionTrace
from nevo.harness.seed import email_for, seed
from nevo.harness.states import SCENARIOS
from nevo.synthetic import NotSynthetic, is_reserved_address
from tests.integration.test_me_identity import URL

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]

PEPPER = "s" * 40  # the me fixture's AUTH_SESSION_PEPPER


def _seed(sessions, name, *, now=None):
    from nevo.api.product_auth import credential_hasher

    scenario = SCENARIOS[name]
    moment = scenario.clock(now or datetime.now(UTC))
    seeded = asyncio.run(
        seed(
            sessions,
            scenario.state,
            hash_password=credential_hasher().hash_password,
            protect_identifier=HmacTokenService(PEPPER).protect_identifier,
            now=moment,
            password="seeded-Password-1",
        )
    )
    return seeded, moment


def _signed_in(client, seeded):
    response = client.post(
        "/api/v1/auth/login/password",
        json={"email": seeded.email, "password": seeded.password},
    )
    assert response.status_code == 200, (seeded.name, response.status_code, response.text)
    return {"Authorization": f"Bearer {response.json()['accessToken']}"}


def _traces(sessions, learner_id, kind):
    async def go():
        async with sessions() as session:
            return list(
                await session.scalars(
                    select(DecisionTrace)
                    .where(DecisionTrace.learner_id == learner_id, DecisionTrace.kind == kind)
                    .order_by(DecisionTrace.created_at)
                )
            )

    return asyncio.run(go())


def _in_db(sessions, fn):
    async def go():
        async with sessions() as session:
            return await fn(session)

    return asyncio.run(go())


# What each scenario must read back as. Keys are the routes the app reads;
# each value is a partial match on that route's body. A scenario with no
# entry is still seeded, signed in (or refused) and checked for separation.
EXPECT: dict[str, dict[str, dict]] = {
    "january-learner-nothing-yet": {
        "/me/usage": {"tier": "free", "used": 0, "remaining": 3},
        "/me/subscription": {"tier": "free"},
        "/me/mastery": {"concepts": []},
    },
    "under-18-guardian-waiting": {"/me/consent": {"required": True, "state": "outstanding"}},
    "under-18-no-guardian-named": {
        "/me/consent": {"state": "outstanding", "guardianContact": None},
    },
    "under-18-guardian-past-fourteen-days": {"/me/consent": {"state": "dormant"}},
    "under-18-guardian-consented": {"/me/consent": {"state": "granted"}},
    "guardian-consents-mid-lesson": {"/me/consent": {"state": "outstanding"}},
    "free-partly-used": {"/me/usage": {"tier": "free", "used": 1, "remaining": 2}},
    "free-exhausted": {"/me/usage": {"tier": "free", "used": 3, "remaining": 0}},
    "standard-running": {
        "/me/usage": {"tier": "monthly_12", "used": 4, "allowance": 12},
        "/me/subscription": {"tier": "monthly_12"},
    },
    "standard-exhausted": {"/me/usage": {"tier": "monthly_12", "remaining": 0}},
    "standard-day-before-reset": {"/me/usage": {"tier": "monthly_12", "remaining": 0}},
    "full-running": {"/me/usage": {"tier": "monthly_25", "allowance": 25, "used": 5}},
    "paid-allowance-unused": {
        "/me/usage": {"tier": "monthly_12", "allowance": 12, "used": 0, "remaining": 12},
        "/me/subscription": {"tier": "monthly_12"},
    },
    "checkout-left-unfinished": {"/me/subscription": {"tier": "free"}},
    "late-payment-from-old-checkout": {
        "/me/subscription": {"tier": "free", "pendingPayment": None},
    },
    "full-exhausted-asks-for-more": {"/me/usage": {"tier": "monthly_25", "remaining": 0}},
    "taking-payment": {"/me/subscription": {"tier": "free"}},
    "payment-confirming": {"/me/subscription": {"tier": "free"}},
    "return-from-paystack-confirming": {"/me/subscription": {"tier": "free"}},
    "return-from-paystack-abandoned": {
        "/me/subscription": {"tier": "free", "pendingPayment": None}
    },
    "return-from-paystack-failed": {"/me/subscription": {"tier": "free", "pendingPayment": None}},
    "return-from-paystack-paid": {"/me/subscription": {"tier": "monthly_12"}},
    "paid-twice-through-abandoned-page": {"/me/subscription": {"tier": "monthly_12"}},
    "renewal-first-reminder-due": {
        "/me/subscription": {"tier": "monthly_12", "renewalReminderSentAt": None},
    },
    "renewal-lapse-notice-due": {"/me/subscription": {"tier": "free"}},
    "lapsed-to-free": {"/me/subscription": {"tier": "free"}, "/me/progress": {"locked": True}},
    "progress-locked-on-free": {"/me/progress": {"locked": True}},
    "exhausted-while-payment-confirming": {
        "/me/usage": {"tier": "free", "remaining": 0},
    },
    "confirming-while-renewal-due": {
        "/me/subscription": {"tier": "monthly_12", "renewalReminderSentAt": None},
    },
}

#: The state each payment scenario's checkout reads back as.
CHECKOUT = {
    "taking-payment": "pending",
    "checkout-left-unfinished": "pending",
    "late-payment-from-old-checkout": "abandoned",
    "payment-confirming": "pending",
    "return-from-paystack-confirming": "pending",
    "return-from-paystack-abandoned": "abandoned",
    "return-from-paystack-failed": "failed",
    "return-from-paystack-paid": "success",
}


def _matches(name, route, body, expected):
    for key, value in expected.items():
        assert body.get(key) == value, f"{name}: {route} {key}={body.get(key)!r}, want {value!r}"


@pytest.mark.parametrize("name", list(SCENARIOS))
def test_every_scenario_seeds_and_reads_back(me, name):
    client, mailer, sessions = me
    seeded, _ = _seed(sessions, name)
    state = SCENARIOS[name].state

    # Separable by construction (section 5).
    assert is_reserved_address(seeded.email), name
    synthetic = _in_db(
        sessions, lambda s: s.scalar(select(User.synthetic).where(User.id == seeded.user_id))
    )
    assert synthetic is True, f"{name}: seeded account not marked synthetic"
    reported = _in_db(
        sessions,
        lambda s: s.scalar(
            text("SELECT count(*) FROM reporting.users WHERE id = :id"), {"id": seeded.user_id}
        ),
    )
    assert reported == 0, f"{name}: seeded learner visible to reporting"
    assert all(is_reserved_address(m["to"]) for m in mailer.sent if "to" in m), name

    if not state.verified:
        refused = client.post(
            "/api/v1/auth/login/password", json={"email": seeded.email, "password": seeded.password}
        )
        assert refused.status_code == 403, f"{name}: unverified learner signed in"
        return
    if state.locked_out:
        refused = client.post(
            "/api/v1/auth/login/password", json={"email": seeded.email, "password": seeded.password}
        )
        assert refused.status_code == 429, f"{name}: lockout not in force"
        return

    auth = _signed_in(client, seeded)
    for route, expected in EXPECT.get(name, {}).items():
        response = client.get(f"/api/v1{route}", headers=auth)
        assert response.status_code == 200, f"{name}: {route} -> {response.status_code}"
        _matches(name, route, response.json(), expected)

    if state.adult:
        _matches(
            name,
            "/me/consent",
            client.get("/api/v1/me/consent", headers=auth).json(),
            {"state": "not_required"},
        )
    lessons = {item["title"]: item for item in client.get("/api/v1/lessons", headers=auth).json()}
    for lesson in state.lessons:
        assert lesson.title in lessons, f"{name}: lesson {lesson.title!r} not listed"
        want = "completed" if lesson.blocks else lesson.status
        assert lessons[lesson.title]["status"] == want, f"{name}: {lesson.title} status"


@pytest.mark.parametrize("name", list(CHECKOUT))
def test_each_payment_state_reads_back_from_its_checkout(me, monkeypatch, name):
    client, _, sessions = me
    from nevo.core.config import get_settings

    monkeypatch.setenv("ME_BILLING_ENABLED", "true")
    get_settings.cache_clear()
    seeded, _ = _seed(sessions, name)
    auth = _signed_in(client, seeded)
    reference = f"nevo-me-seed-{name[:40]}-0"

    body = client.get(f"/api/v1/me/checkout/{reference}", headers=auth).json()

    assert body.get("status") == CHECKOUT[name], f"{name}: checkout {body}"


def test_paid_twice_through_abandoned_page_keeps_both_months_and_says_so(me):
    name = "paid-twice-through-abandoned-page"
    client, _, sessions = me
    seeded, _ = _seed(sessions, name)
    body = client.get("/api/v1/me/subscription", headers=_signed_in(client, seeded)).json()

    assert body.get("doublePayment"), f"{name}: learner not told of the second payment"
    assert body["periodEnd"] > datetime.now(UTC).replace(year=datetime.now(UTC).year).isoformat()


def test_exhausted_while_confirming_is_not_offered_what_it_already_bought(me):
    name = "exhausted-while-payment-confirming"
    client, _, sessions = me
    seeded, moment = _seed(sessions, name)
    auth = _signed_in(client, seeded)
    body = client.get("/api/v1/me/subscription", headers=auth).json()

    assert body.get("pendingPayment"), f"{name}: the confirming payment is not shown"
    assert body["pendingPayment"]["tier"] == "monthly_12", name

    # Asking for one more lesson is not met with an offer to buy Standard,
    # which is the payment already confirming.
    from nevo.api.product_learning import _upload_refusal
    from nevo.me.usage import UploadRefused, require_upload_allowed

    async def attempt(session):
        with pytest.raises(UploadRefused) as refused:
            await require_upload_allowed(session, await session.get(User, seeded.user_id), moment)
        return _upload_refusal(refused.value).detail

    detail = _in_db(sessions, attempt)
    assert detail["offer"] == "payment_confirming", f"{name}: {detail}"
    assert "upgradeTo" not in detail, f"{name}: offered to buy it again {detail}"
    assert detail["paymentConfirming"] == {"tier": "monthly_12"}, name

    # And what they already have still opens.
    lesson_id = next(iter(seeded.lessons.values()))
    opened = client.post(f"/api/v1/lessons/{lesson_id}/session", headers=auth, json={})
    assert opened.status_code == 201, (
        f"{name}: cannot use what they have {opened.status_code} {opened.text}"
    )


def test_lapsed_to_free_says_when_it_ended(me):
    name = "lapsed-to-free"
    client, _, sessions = me
    seeded, _ = _seed(sessions, name)
    body = client.get("/api/v1/me/subscription", headers=_signed_in(client, seeded)).json()

    assert body.get("endedAt"), f"{name}: no end date"


@pytest.mark.parametrize(
    ("name", "code", "offer"),
    [
        ("under-18-guardian-waiting", "upload_consent_required", "guardian_consent"),
        ("free-exhausted", "upload_allowance_exhausted", "upgrade"),
        ("full-exhausted-asks-for-more", "upload_allowance_exhausted", "contact"),
    ],
    ids=["refusal-consent", "refusal-upgrade", "refusal-contact"],
)
def test_the_three_upload_refusals(me, name, code, offer):
    _, _, sessions = me
    seeded, moment = _seed(sessions, name)
    from nevo.me.usage import UploadRefused, require_upload_allowed

    async def attempt(session):
        user = await session.get(User, seeded.user_id)
        with pytest.raises(UploadRefused) as refused:
            await require_upload_allowed(session, user, moment)
        return refused.value

    refusal = _in_db(sessions, attempt)
    assert (refusal.code, refusal.offer) == (code, offer), name


@pytest.mark.parametrize("name", ["free-day-before-reset", "standard-day-before-reset"])
def test_the_allowance_resets_just_after_the_seeded_moment(me, name):
    _, _, sessions = me
    seeded, moment = _seed(sessions, name)
    from datetime import timedelta

    from nevo.me.usage import usage_for

    async def read(session, at):
        return await usage_for(session, await session.get(User, seeded.user_id), at)

    before = _in_db(sessions, lambda s: read(s, moment))
    after = _in_db(sessions, lambda s: read(s, moment + timedelta(hours=3)))
    assert before.remaining == 0, f"{name}: not exhausted before the reset"
    assert before.resets_at <= moment + timedelta(hours=3), f"{name}: reset not imminent"
    assert after.used == 0 or after.tier.key != before.tier.key, f"{name}: nothing reset"


def test_mastery_every_state_reads_each_level_and_reading(me):
    name = "mastery-every-state"
    client, _, sessions = me
    seeded, _ = _seed(sessions, name)
    concepts = {
        item["conceptName"]: item
        for item in client.get("/api/v1/me/mastery", headers=_signed_in(client, seeded)).json()[
            "concepts"
        ]
    }

    assert concepts["Osmosis"]["levels"] == {
        "knowing_and_understanding": "reached",
        "application": "working",
        "analysis_and_evaluation": "not",
    }, name
    # Absent is a missing entry, never `not`.
    assert "analysis_and_evaluation" not in concepts["Diffusion"]["levels"], name
    assert concepts["Water potential"]["level"] == "analysis_and_evaluation", name

    from nevo.mastery.read import read_learner

    async def readings(session):
        rows = await read_learner(session, seeded.user_id)
        return {row.concept_name: row.reading for row in rows}

    reading = _in_db(sessions, readings)
    assert (reading["Osmosis"], reading["Diffusion"], reading["Active transport"]) == (
        "at",
        "support",
        "none",
    ), f"{name}: {reading}"


def test_mastery_absent_on_every_level_is_not_drawn_as_not(me):
    name = "mastery-absent-on-every-level"
    client, _, sessions = me
    seeded, _ = _seed(sessions, name)
    concepts = client.get("/api/v1/me/mastery", headers=_signed_in(client, seeded)).json()[
        "concepts"
    ]

    assert len(concepts) == 1, f"{name}: the concept with reading only is missing"
    assert concepts[0]["levels"] == {}, f"{name}: absent drawn as {concepts[0]['levels']}"


def test_calibration_after_lesson(me):
    name = "calibration-after-lesson"
    client, _, sessions = me
    seeded, _ = _seed(sessions, name)
    checks = client.get("/api/v1/me/calibration", headers=_signed_in(client, seeded)).json()[
        "checks"
    ]

    assert checks and checks[0]["predicted"] == "analysis_and_evaluation", f"{name}: {checks}"
    assert checks[0]["reached"] == "application", name
    assert checks[0]["gap"] == "over_by_one", name


@pytest.mark.parametrize(
    ("name", "refused", "message"),
    [
        ("hard-refusal-on-own-upload", True, True),
        ("flagged-passage-released", False, False),
        ("hard-refusal-on-generated-material", False, False),
    ],
)
def test_safety_outcomes_on_own_and_generated_material(me, name, refused, message):
    _, _, sessions = me
    seeded, _ = _seed(sessions, name)
    from nevo.api.product_learning import _with_safety_passages

    async def body_for(session):
        body: dict = {"segments": []}
        await _with_safety_passages(session, next(iter(seeded.lessons.values())), [], body)
        return body

    body = _in_db(sessions, body_for)
    assert bool(body.get("refusedPassages")) is refused, f"{name}: {body}"
    # The child-facing welfare line belongs to a hard refusal of the
    # learner's own text only; never to Nevo's generated material (ruling).
    has_message = any("message" in item for item in body.get("refusedPassages") or [])
    assert has_message is message, f"{name}: welfare line {has_message}"
    if name == "flagged-passage-released":
        assert body.get("flaggedPassages") == [{"pages": [2], "category": "violence"}], name


# The decision trace.


@pytest.mark.parametrize(
    ("name", "mechanisms"),
    [
        ("lesson-no-co-construction", ["explanation"] * 3),
        (
            "lesson-one-co-construction-block",
            ["explanation", "co_construction", "explanation"],
        ),
        ("lesson-mostly-co-construction", ["explanation"] + ["co_construction"] * 4),
    ],
)
def test_the_mechanism_chosen_for_each_block(me, name, mechanisms):
    _, _, sessions = me
    seeded, _ = _seed(sessions, name)
    (prepared,) = _traces(sessions, seeded.user_id, "lesson_prepared")

    assert [block["mechanism"] for block in prepared.decided["blocks"]] == mechanisms, name
    assert prepared.lesson_id == next(iter(seeded.lessons.values())), name


def _open_lesson(client, seeded):
    lesson_id = next(iter(seeded.lessons.values()))
    response = client.post(
        f"/api/v1/lessons/{lesson_id}/session", headers=_signed_in(client, seeded)
    )
    assert response.status_code == 201, (seeded.name, response.status_code, response.text)


def _concept_names(sessions, ids):
    from nevo.db.models.frontend_support import Concept

    async def go(session):
        rows = await session.scalars(select(Concept).where(Concept.id.in_(ids)))
        return {str(row.id): row.name for row in rows}

    return _in_db(sessions, go)


def test_prerequisite_held_back(me):
    name = "prerequisite-held-back"
    client, _, sessions = me
    seeded, _ = _seed(sessions, name)
    _open_lesson(client, seeded)
    (start,) = _traces(sessions, seeded.user_id, "lesson_start")

    held = start.decided["heldBack"]
    names = _concept_names(
        sessions, [start.decided["conceptId"], held[0]["conceptId"], *held[0]["waitingOn"]]
    )
    assert names[start.decided["conceptId"]] == "Parts of a whole", f"{name}: went elsewhere"
    assert names[held[0]["conceptId"]] == "Adding fractions", name
    assert [names[item] for item in held[0]["waitingOn"]] == ["Parts of a whole"], name


def test_prerequisite_met(me):
    name = "prerequisite-met"
    client, _, sessions = me
    seeded, _ = _seed(sessions, name)
    _open_lesson(client, seeded)
    (start,) = _traces(sessions, seeded.user_id, "lesson_start")

    names = _concept_names(sessions, [start.decided["conceptId"]])
    assert names[start.decided["conceptId"]] == "Adding fractions", f"{name}: {start.decided}"
    assert start.decided["heldBack"] == [], name
    assert "concept_mastery" in start.signals_used, name


def test_a_january_learner_is_decided_for_with_no_mastery_data(me):
    name = "lesson-no-co-construction"
    client, _, sessions = me
    seeded, _ = _seed(sessions, name)
    _open_lesson(client, seeded)
    (start,) = _traces(sessions, seeded.user_id, "lesson_start")

    assert start.decided["kind"] == "new_work", name
    assert {"concept_mastery", "level_mastery", "placement"} <= set(start.signals_missing), name


def test_a_subject_with_no_grounding_is_still_taught(me):
    name = "subject-with-no-grounding"
    client, _, sessions = me
    seeded, _ = _seed(sessions, name)
    (prepared,) = _traces(sessions, seeded.user_id, "lesson_prepared")
    _open_lesson(client, seeded)
    (start,) = _traces(sessions, seeded.user_id, "lesson_start")

    assert "subject" in prepared.signals_missing, name
    assert start.decided["conceptId"] is not None, f"{name}: nothing was taught"


# Seeding itself.


def test_seeding_twice_gives_the_same_state(me):
    _, _, sessions = me
    name = "mastery-every-state"

    def snapshot():
        seeded, _ = _seed(sessions, name)
        return _in_db(sessions, lambda s: _rows(s, seeded.user_id))

    assert snapshot() == snapshot()


async def _rows(session, user_id):
    tables = {
        "me_purchases": "SELECT id, tier_key, status FROM me_purchases WHERE learner_id = :u",
        "lessons": "SELECT id, title, status FROM lessons WHERE created_by_user_id = :u",
        "levels": (
            "SELECT concept_id, mastery_level, independent_pass_count "
            "FROM student_concept_level_mastery WHERE student_id = :u"
        ),
        "uploads": "SELECT id FROM upload_jobs WHERE requested_by_id = :u",
    }
    return {
        key: sorted(
            tuple(map(str, row)) for row in (await session.execute(text(sql), {"u": user_id}))
        )
        for key, sql in tables.items()
    }


def test_seeding_refuses_a_real_account(me):
    _, _, sessions = me
    name = "january-learner-nothing-yet"
    seeded, _ = _seed(sessions, name)
    _in_db(sessions, lambda s: _unmark(s, seeded.user_id))

    with pytest.raises(NotSynthetic):
        _seed(sessions, name)
    _in_db(sessions, lambda s: _remark(s, seeded.user_id))


async def _unmark(session, user_id):
    await session.execute(text("UPDATE users SET synthetic = false WHERE id = :u"), {"u": user_id})
    await session.commit()


async def _remark(session, user_id):
    await session.execute(text("UPDATE users SET synthetic = true WHERE id = :u"), {"u": user_id})
    await session.commit()


def test_every_seeded_address_is_reserved():
    for name in SCENARIOS:
        assert is_reserved_address(email_for(name)), name


def test_a_seeded_double_payment_never_alerts_the_team(me, monkeypatch):
    _, mailer, sessions = me
    from nevo.me.billing import alert_double_payments

    monkeypatch.setenv("LEAD_ALERT_RECIPIENTS", "team@nevolearning-tests.com")
    asyncio.run(alert_double_payments(sessions, mailer))  # clear anything real first
    before = len(mailer.sent)
    _seed(sessions, "paid-twice-through-abandoned-page")

    asyncio.run(alert_double_payments(sessions, mailer))

    assert mailer.sent[before:] == [], "paid-twice-through-abandoned-page: the team was told"


# Transitions (section 4): each starts from a seeded state and drives the move
# through the same path production takes, then reads where it landed.


def _paystack(client, sessions, monkeypatch):
    from nevo.core.config import get_settings
    from tests.integration.test_me_billing import FakePaystack

    monkeypatch.setenv("ME_BILLING_ENABLED", "true")
    get_settings.cache_clear()
    fake = FakePaystack()
    fake.install(client.app, sessions)
    return fake


def _purchases(sessions, learner_id):
    from nevo.db.models.me import MePurchase

    async def go(session):
        rows = await session.scalars(
            select(MePurchase)
            .where(MePurchase.learner_id == learner_id)
            .order_by(MePurchase.created_at)
        )
        return [(row.reference, row.amount_minor, row.currency, row.status) for row in rows]

    return _in_db(sessions, go)


def _confirming(sessions, seeded):
    return next(p for p in _purchases(sessions, seeded.user_id) if p[3] == "pending")


@pytest.mark.parametrize(
    ("verdict", "lands", "tier"),
    [("success", "success", "monthly_12"), ("failed", "failed", "free")],
    ids=["confirming-to-paid", "confirming-to-failed"],
)
def test_confirming_settles_on_paystacks_answer(me, monkeypatch, verdict, lands, tier):
    name = "payment-confirming"
    client, _, sessions = me
    fake = _paystack(client, sessions, monkeypatch)
    seeded, _ = _seed(sessions, name)
    auth = _signed_in(client, seeded)
    reference, amount, currency, _ = _confirming(sessions, seeded)
    fake.verdicts[reference] = ("pending", amount, currency)
    before = client.get(f"/api/v1/me/checkout/{reference}", headers=auth).json()
    assert before["status"] == "pending", f"{name}: {before}"

    fake.verdicts[reference] = (verdict, amount, currency)
    after = client.get(f"/api/v1/me/checkout/{reference}", headers=auth).json()

    assert after["status"] == lands, f"{name} -> {lands}: {after}"
    subscription = client.get("/api/v1/me/subscription", headers=auth).json()
    assert subscription["tier"] == tier, f"{name} -> {lands}: {subscription}"
    assert subscription.get("pendingPayment") is None, f"{name} -> {lands}: still pending"


def test_abandoned_then_a_new_payment_then_both_paid(me, monkeypatch):
    """Abandoned to a new payment, and the learner who pays both is told."""
    name = "return-from-paystack-abandoned"
    client, _, sessions = me
    fake = _paystack(client, sessions, monkeypatch)
    seeded, _ = _seed(sessions, name)
    auth = _signed_in(client, seeded)
    (left, amount, currency, status), *_ = _purchases(sessions, seeded.user_id)
    assert status == "abandoned", name
    fake.verdicts[left] = ("abandoned", amount, currency)

    again = client.post(
        "/api/v1/me/checkout", headers=auth, json={"tier": "monthly_12", "payAgain": True}
    )
    assert again.status_code == 201, f"{name}: a new payment was refused {again.json()}"
    fresh = again.json()["reference"]
    fake.verdicts[fresh] = ("success", amount, currency)
    assert client.get(f"/api/v1/me/checkout/{fresh}", headers=auth).json()["status"] == "success"
    assert client.get("/api/v1/me/subscription", headers=auth).json()["tier"] == "monthly_12"

    # The abandoned page was still payable, and the learner paid it too.
    fake.verdicts[left] = ("success", amount, currency)
    assert client.get(f"/api/v1/me/checkout/{left}", headers=auth).json()["status"] == "success"
    subscription = client.get("/api/v1/me/subscription", headers=auth).json()
    assert subscription.get("doublePayment"), f"{name}: paid twice and not told"
    paid = [p for p in _purchases(sessions, seeded.user_id) if p[3] == "success"]
    assert len(paid) == 2, f"{name}: both months not kept"


def test_inside_fourteen_days_crosses_to_past_fourteen_days(me):
    name = "under-18-guardian-waiting"
    _, _, sessions = me
    seeded, moment = _seed(sessions, name)
    from datetime import timedelta

    from nevo.consent.guardian import DORMANT_AFTER, consent_view

    async def state_at(session, at):
        return (await consent_view(session, await session.get(User, seeded.user_id), at)).state

    named = moment - timedelta(days=2)  # when the seeded guardian was named
    inside = _in_db(sessions, lambda s: state_at(s, named + DORMANT_AFTER - timedelta(minutes=1)))
    past = _in_db(sessions, lambda s: state_at(s, named + DORMANT_AFTER + timedelta(minutes=1)))
    assert (inside, past) == ("outstanding", "dormant"), name


def test_guardian_consents_while_a_lesson_is_open(me):
    name = "guardian-consents-mid-lesson"
    client, _, sessions = me
    seeded, moment = _seed(sessions, name)
    from nevo.harness.seed import guardian_for, guardian_token
    from nevo.me.usage import require_upload_allowed

    auth = _signed_in(client, seeded)
    lessons = lambda: {  # noqa: E731
        item["title"]: item for item in client.get("/api/v1/lessons", headers=auth).json()
    }
    before = lessons()["Cell structure"]
    assert client.get("/api/v1/me/consent", headers=auth).json()["state"] == "outstanding"

    consented = client.post(
        f"/api/v1/guardian/{guardian_token(name)}/consent",
        json={
            "guardianName": "Seeded Guardian",
            "guardianContact": guardian_for(name),
            "relationship": "parent",
            "dataProcessing": True,
            "crossBorderTransfer": True,
        },
    )

    assert consented.status_code == 200, f"{name}: {consented.json()}"
    assert client.get("/api/v1/me/consent", headers=auth).json()["state"] == "granted", name
    after = lessons()["Cell structure"]
    assert after == before, f"{name}: the open lesson lost its place {before} -> {after}"

    async def upload(session):
        await require_upload_allowed(session, await session.get(User, seeded.user_id), moment)

    _in_db(sessions, upload)  # raises if uploads still wait on consent


def test_confirming_while_renewal_due_is_not_reminded_to_renew(me, monkeypatch):
    """Section 4: never invited to buy what has already been bought."""
    name = "confirming-while-renewal-due"
    client, mailer, sessions = me
    fake = _paystack(client, sessions, monkeypatch)
    seeded, _ = _seed(sessions, name)
    auth = _signed_in(client, seeded)
    from nevo.db.models.me import MePurchase
    from nevo.me.reminders import send_renewal_reminders

    subscription = client.get("/api/v1/me/subscription", headers=auth).json()
    assert subscription.get("pendingPayment"), f"{name}: the confirming renewal is not shown"

    def reminded():
        return _in_db(
            sessions,
            lambda s: s.scalar(
                select(MePurchase.reminder_sent_at).where(
                    MePurchase.learner_id == seeded.user_id, MePurchase.status == "success"
                )
            ),
        )

    asyncio.run(send_renewal_reminders(sessions, mailer))
    assert reminded() is None, f"{name}: told to renew while the renewal confirms"

    # The renewal fails: now the reminder means something, and goes.
    reference, amount, currency, _ = _confirming(sessions, seeded)
    fake.verdicts[reference] = ("failed", amount, currency)
    client.get(f"/api/v1/me/checkout/{reference}", headers=auth)
    asyncio.run(send_renewal_reminders(sessions, mailer))
    assert reminded() is not None, f"{name}: no reminder once the renewal failed"


def test_checks_trace_entering_and_leaving_a_co_construction_block(me):
    name = "lesson-one-co-construction-block"
    client, _, sessions = me
    seeded, _ = _seed(sessions, name)
    auth = _signed_in(client, seeded)
    lesson_id = next(iter(seeded.lessons.values()))
    sitting = client.post(f"/api/v1/lessons/{lesson_id}/session", headers=auth, json={})
    assert sitting.status_code == 201, f"{name}: {sitting.json()}"
    session_id = sitting.json()["sessionId"]
    segments = client.get(f"/api/v1/lessons/{lesson_id}", headers=auth).json()["segments"]

    def answer(segment, question_id, value, source):
        response = client.post(
            f"/api/v1/lessons/{lesson_id}/attempts",
            headers=auth,
            json={
                "sessionId": session_id,
                "questionId": question_id,
                "segmentId": segment["id"],
                "answer": value,
                "source": source,
                "responseTimeMs": 8000,
            },
        )
        assert response.status_code == 201, f"{name}: {question_id} {response.json()}"
        return response.json()

    for segment in sorted(segments, key=lambda item: item["sequenceOrder"]):
        for checkpoint in segment["comprehensionCheckpoints"]:
            answer(segment, checkpoint["id"], checkpoint["answerKey"], "checkpoint")
        for step in (segment.get("calculationVariant") or {}).get("steps", []):
            answer(segment, step["stepId"], step["answer"], "calculation")

    checks = _traces(sessions, seeded.user_id, "check")
    path = [(trace.decided["blockOrder"], trace.decided["mechanism"]) for trace in checks]
    mechanisms = [mechanism for _, mechanism in path]
    assert mechanisms[0] == "explanation" and mechanisms[-1] == "explanation", f"{name}: {path}"
    assert "co_construction" in mechanisms, f"{name}: never entered the block {path}"
    entered = mechanisms.index("co_construction")
    left = len(mechanisms) - mechanisms[::-1].index("co_construction")
    assert set(mechanisms[entered:left]) == {"co_construction"}, f"{name}: {path}"
    assert all(trace.decided["correct"] is True for trace in checks), name
    first = checks[0]
    assert first.decided["level"] == "knowledge", name
    assert {"answer_key", "concept", "level", "response_time"} <= set(first.signals_used), name


def test_a_renewal_that_fails_on_the_last_day_gets_the_lapse_notice_only(me, monkeypatch):
    """Lydia, 30 November: no "your month is ending" about a past event."""
    name = "confirming-while-renewal-due"
    client, mailer, sessions = me
    fake = _paystack(client, sessions, monkeypatch)
    seeded, _ = _seed(sessions, name)
    auth = _signed_in(client, seeded)
    from datetime import timedelta

    from nevo.db.models.me import MePurchase
    from nevo.me.reminders import send_renewal_reminders
    from nevo.me.usage import LAGOS

    def month():
        return _in_db(
            sessions,
            lambda s: s.scalar(
                select(MePurchase).where(
                    MePurchase.learner_id == seeded.user_id, MePurchase.status == "success"
                )
            ),
        )

    ends = month().period_end
    last_day = ends.astimezone(LAGOS).replace(hour=0, minute=0, second=0, microsecond=0)
    on_the_day = max(last_day.astimezone(UTC) + timedelta(seconds=1), ends - timedelta(hours=1))

    reference, amount, currency, _ = _confirming(sessions, seeded)
    fake.verdicts[reference] = ("failed", amount, currency)
    client.get(f"/api/v1/me/checkout/{reference}", headers=auth)
    asyncio.run(send_renewal_reminders(sessions, mailer, now=on_the_day))
    assert month().reminder_sent_at is None, f"{name}: 'ending' email on the day it ends"

    asyncio.run(send_renewal_reminders(sessions, mailer, now=ends + timedelta(hours=1)))
    lapsed = month()
    assert lapsed.reminder_sent_at is None, name
    assert lapsed.lapse_notice_sent_at is not None, f"{name}: no lapse notice"


#: What each guardian scenario's link reads as when the guardian opens it.
GUARDIAN_LINK = {"outstanding": "awaiting", "dormant": "awaiting", "granted": "consented"}


@pytest.mark.parametrize(
    "name",
    [n for n, s in SCENARIOS.items() if not s.state.adult and s.state.guardian_named],
)
def test_every_guardian_scenario_has_a_link_that_opens(me, name):
    """Lydia, 2 Dec: a token on every guardian scenario, past fourteen days too."""
    client, _, sessions = me
    seeded, _ = _seed(sessions, name)

    assert seeded.guardian_token, f"{name}: no guardian link token"
    opened = client.get(f"/api/v1/guardian/{seeded.guardian_token}")

    assert opened.status_code == 200, f"{name}: {opened.status_code} {opened.json()}"
    want = GUARDIAN_LINK[SCENARIOS[name].state.consent]
    assert opened.json()["state"] == want, f"{name}: {opened.json()}"


def test_a_checkout_left_unfinished_still_shows_the_payment_waiting(me, monkeypatch):
    name = "checkout-left-unfinished"
    client, _, sessions = me
    fake = _paystack(client, sessions, monkeypatch)
    seeded, _ = _seed(sessions, name)
    auth = _signed_in(client, seeded)
    reference, amount, currency, _ = _confirming(sessions, seeded)
    fake.verdicts[reference] = ("pending", amount, currency)

    subscription = client.get("/api/v1/me/subscription", headers=auth).json()

    assert subscription["tier"] == "free", f"{name}: {subscription}"
    assert subscription["pendingPayment"]["reference"] == reference, f"{name}: {subscription}"


def test_a_late_payment_on_an_old_checkout_page_is_honoured(me, monkeypatch):
    """Lydia, 2 Dec: honoured; the state updates when it lands."""
    name = "late-payment-from-old-checkout"
    client, _, sessions = me
    fake = _paystack(client, sessions, monkeypatch)
    seeded, _ = _seed(sessions, name)
    auth = _signed_in(client, seeded)
    (left, amount, currency, status), *_ = _purchases(sessions, seeded.user_id)
    assert status == "abandoned", name
    fake.verdicts[left] = ("abandoned", amount, currency)
    before = client.get(f"/api/v1/me/checkout/{left}", headers=auth).json()
    assert before["status"] == "abandoned" and before["paymentUrl"], f"{name}: {before}"

    fake.verdicts[left] = ("success", amount, currency)
    after = client.get(f"/api/v1/me/checkout/{left}", headers=auth).json()

    assert after["status"] == "success" and after["periodEnd"], f"{name}: {after}"
    subscription = client.get("/api/v1/me/subscription", headers=auth).json()
    assert subscription["tier"] == "monthly_12", f"{name}: {subscription}"
    assert subscription.get("pendingPayment") is None, f"{name}: {subscription}"


def test_at_a_co_construction_block_the_learner_enters_and_leaves_it(me):
    name = "inside-a-co-construction-block"
    client, _, sessions = me
    seeded, _ = _seed(sessions, name)
    auth = _signed_in(client, seeded)
    lesson_id = next(iter(seeded.lessons.values()))
    sitting = client.post(f"/api/v1/lessons/{lesson_id}/session", headers=auth, json={})
    assert sitting.status_code == 201, f"{name}: {sitting.json()}"
    segments = sorted(
        client.get(f"/api/v1/lessons/{lesson_id}", headers=auth).json()["segments"],
        key=lambda item: item["sequenceOrder"],
    )
    position = sitting.json()["segmentPosition"]
    assert segments[position].get("calculationVariant"), f"{name}: not at the block {position}"

    for segment in segments[position:]:
        answers = [
            (step["stepId"], step["answer"], "calculation")
            for step in (segment.get("calculationVariant") or {}).get("steps", [])
        ] + [
            (checkpoint["id"], checkpoint["answerKey"], "checkpoint")
            for checkpoint in segment["comprehensionCheckpoints"]
        ]
        for question_id, value, source in answers:
            response = client.post(
                f"/api/v1/lessons/{lesson_id}/attempts",
                headers=auth,
                json={
                    "sessionId": sitting.json()["sessionId"],
                    "questionId": question_id,
                    "segmentId": segment["id"],
                    "answer": value,
                    "source": source,
                    "responseTimeMs": 8000,
                },
            )
            assert response.status_code == 201, f"{name}: {question_id} {response.json()}"

    mechanisms = [
        trace.decided["mechanism"] for trace in _traces(sessions, seeded.user_id, "check")
    ]
    assert mechanisms[0] == "co_construction", f"{name}: did not start in the block {mechanisms}"
    assert mechanisms[-1] == "explanation", f"{name}: never left the block {mechanisms}"


def test_a_section_removed_in_the_structure_editor_is_gone_after_confirm(me):
    """S68: confirm used to leave a removed section on the lesson, where children saw it."""

    from uuid import uuid4

    from nevo.db.models.content import LessonSegment
    from nevo.db.models.product import UploadJob

    client, _, sessions = me
    seeded, _ = _seed(sessions, "team-2")
    lesson_id = seeded.lessons["interest"]

    async def keys(session):
        return list(
            await session.scalars(
                select(LessonSegment.segment_key)
                .where(LessonSegment.lesson_id == lesson_id)
                .order_by(LessonSegment.sequence_order)
            )
        )

    before = _in_db(sessions, keys)
    assert len(before) >= 3, before
    kept = [before[0], *before[2:]]  # the teacher removed the second section

    def job(lessons):
        async def add(session):
            upload = UploadJob(
                id=uuid4(),
                requested_by_id=seeded.user_id,
                scope="lesson",
                filename="notes.txt",
                status="parsed",
                structure={"lessonId": str(lesson_id), "lessons": lessons},
            )
            session.add(upload)
            await session.commit()
            return upload.id

        return _in_db(sessions, add)

    auth = _signed_in(client, seeded)
    # An older console that sends no lists keeps every section, as before.
    unlisted = job([{"lessonId": str(lesson_id), "title": "Simple interest"}])
    assert client.post(f"/api/v1/uploads/{unlisted}/confirm", headers=auth).status_code == 200
    assert _in_db(sessions, keys) == before

    listed = job([{"lessonId": str(lesson_id), "segmentIds": kept}])
    confirmed = client.post(f"/api/v1/uploads/{listed}/confirm", headers=auth)

    assert confirmed.status_code == 200, confirmed.text
    assert _in_db(sessions, keys) == kept
    shown = client.get(f"/api/v1/lessons/{lesson_id}", headers=auth).json()["segments"]
    assert before[1] not in {item.get("segmentKey") for item in shown}
    assert len(shown) == len(kept)


def test_me_k14_ci_reseeds_a_named_scenario_only_with_the_token(me, monkeypatch):
    from nevo.api.harness_seed import router

    client, _, _ = me
    client.app.include_router(router)
    name = next(iter(SCENARIOS))
    path = f"/api/v1/harness/scenarios/{name}/seed"

    monkeypatch.delenv("HARNESS_SEED_TOKEN", raising=False)
    assert client.post(path, headers={"X-Harness-Token": "anything"}).status_code == 404

    monkeypatch.setenv("HARNESS_SEED_TOKEN", "t" * 40)
    assert client.post(path, headers={"X-Harness-Token": "t" * 39}).status_code == 404
    assert client.post(path).status_code == 404
    unknown = client.post(
        "/api/v1/harness/scenarios/no-such/seed", headers={"X-Harness-Token": "t" * 40}
    )
    assert unknown.json()["detail"]["code"] == "unknown_scenario"

    first = client.post(path, headers={"X-Harness-Token": "t" * 40})
    assert first.status_code == 200, first.text
    assert is_reserved_address(first.json()["email"])
    again = client.post(path, headers={"X-Harness-Token": "t" * 40}).json()
    assert again["email"] == first.json()["email"] and again["password"] != first.json()["password"]
    signed_in = client.post(
        "/api/v1/auth/login/password",
        json={"email": again["email"], "password": again["password"]},
    )
    assert signed_in.status_code == 200, signed_in.text


def test_me_k14_a_short_token_keeps_the_route_off(monkeypatch):
    from nevo.api.harness_seed import _allowed

    monkeypatch.setenv("HARNESS_SEED_TOKEN", "short")
    assert not _allowed("short")


def test_uploads_seeded_as_a_month_begins_count_in_it():
    """CI at 00:10 in Lagos on 1 January found the month's uploads in December."""

    from datetime import UTC, datetime
    from uuid import uuid4

    from nevo.harness.seed import LearnerState, _uploads
    from nevo.me.usage import month_window

    now = datetime(2026, 12, 31, 23, 0, 30, tzinfo=UTC)
    added = []
    session = type("Session", (), {"add": staticmethod(added.append)})()
    _uploads(session, LearnerState("free-exhausted", uploads_used=3), uuid4(), now)
    start = month_window(now)[0]
    assert len(added) == 3 and all(start <= job.created_at <= now for job in added)
