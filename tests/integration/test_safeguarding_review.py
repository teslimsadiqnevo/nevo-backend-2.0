"""Lydia, 29 December: what a child wrote is kept sealed, alerted until opened, and logged."""

import asyncio
import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select

from nevo.ai_gateway.safety import ContentSafetyGuard, LearnerSafetyDecision
from nevo.db.models.account import User
from nevo.db.models.safeguarding_record import (
    SafeguardingAlert,
    SafeguardingDevice,
    SafeguardingOpening,
    SafeguardingRecord,
    SafeguardingReviewer,
    SafeguardingSignIn,
)
from nevo.db.models.safety import ContentSafetyEvent
from nevo.safety import alerts, records, reviewers
from tests.integration.test_me_identity import URL

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]

WORDS = "he hits me when mum is <out>"
PHASE = "input:ask_nevo.individual"


class Bucket:
    configured = True

    def __init__(self):
        self.held: dict[uuid.UUID, bytes] = {}
        self.down = False

    async def put(self, record_id, sealed):
        if self.down:
            raise RuntimeError("storage down")
        self.held[record_id] = sealed

    async def get(self, record_id):
        if self.down:
            raise RuntimeError("storage down")
        return self.held[record_id]

    async def delete(self, record_id):
        del self.held[record_id]


@pytest.fixture
def review(me):
    from nevo.api.safeguarding_review import router

    client, mailer, sessions = me
    bucket = Bucket()
    client.app.include_router(router)
    client.app.state.sealed_storage = bucket

    async def clear():
        async with sessions.begin() as session:
            await session.execute(delete(SafeguardingRecord))
            await session.execute(delete(SafeguardingReviewer))
            for name in ("lydia", "teslim"):
                await reviewers_add(session, name)

    async def reviewers_add(session, name):
        session.add(SafeguardingReviewer(name=name.title(), email=f"{name}@nevolearning-tests.com"))

    asyncio.run(clear())
    secure = TestClient(client.app, base_url="https://testserver", raise_server_exceptions=False)
    yield secure, mailer, sessions, bucket
    asyncio.run(clear())


async def _wrote(sessions, concern="harm", *, years=14, words=WORDS, learner_id=None):
    """A learner types something, and the check records its verdict."""

    if learner_id is None:
        async with sessions.begin() as session:
            learner = User(
                role="student",
                status="active",
                auth_method="email_password",
                email=f"s-{uuid.uuid4().hex[:8]}@nevolearning-tests.com",
                first_name="Ada",
                date_of_birth=date.today() - timedelta(days=years * 366),
            )
            session.add(learner)
            await session.flush()
            learner_id = learner.id
    records.typed_words.set(words)

    class Context:
        school_id = None
        student_id = learner_id
        requester_user_id = learner_id

    said = {"harm": "possible_harm", "self_harm": "possible_self_harm", "distress": "distress"}
    event_id = await ContentSafetyGuard(sessions=sessions)._record(
        LearnerSafetyDecision(action="safeguard", categories=[], concern=said[concern]),
        PHASE,
        Context(),
        {},
        disposition="safeguard",
        reason=f"The learner wrote: {words}",
        concern=concern,
    )
    async with sessions() as session:
        record = await session.scalar(
            select(SafeguardingRecord).where(SafeguardingRecord.event_id == event_id)
        )
        event = await session.get(ContentSafetyEvent, event_id)
    return learner_id, event, record


def _sign_in(client, mailer, email="lydia@nevolearning-tests.com"):
    assert client.post("/safeguarding/code", data={"email": email}).status_code == 200
    answer = client.post(
        "/safeguarding/sign-in", data={"email": email, "code": mailer.code_for(email)}
    )
    assert "Entries to review" in answer.text
    return answer


def test_the_words_are_sealed_and_leave_the_main_database(review):
    _, _, sessions, bucket = review

    async def run():
        _, event, record = await _wrote(sessions)
        assert WORDS.encode() not in record.sealed and b"Ada" not in record.sealed
        assert event.reason is None and event.review_material is None
        assert record.expires_at - record.created_at == timedelta(days=365)
        bucket.down = True
        assert await records.move_to_storage(sessions, bucket) == 0
        bucket.down = False
        assert await records.move_to_storage(sessions, bucket) == 1
        async with sessions() as session:
            kept = await session.get(SafeguardingRecord, record.id)
        assert kept.sealed is None and bucket.held == {record.id: record.sealed}

        # Twelve months on, both halves go.
        soon = record.expires_at - timedelta(minutes=1)
        assert await records.delete_expired(sessions, bucket, now=soon) == 0
        assert await records.delete_expired(sessions, bucket, now=record.expires_at) == 1
        assert bucket.held == {}

    asyncio.run(run())


def test_only_a_child_at_risk_is_kept(review):
    _, _, sessions, _ = review

    async def run():
        assert (await _wrote(sessions, "self_harm"))[2] is not None
        assert (await _wrote(sessions, "harm", years=20))[2] is None
        child, event, record = await _wrote(sessions, "distress")
        assert record is None and event.reason is None
        await _wrote(sessions, "harm", learner_id=child)
        assert (await _wrote(sessions, "distress", learner_id=child))[2] is not None

    asyncio.run(run())


def test_both_are_alerted_by_both_and_reminded_every_hour_until_one_opens_it(review):
    client, mailer, sessions, bucket = review
    pushed = []

    async def push(endpoint):
        pushed.append(endpoint)
        return 410 if endpoint.endswith("gone") else 201

    worker = alerts.SafeguardingAlerts(sessions, mailer, bucket, push=push)

    def told():
        return sorted(m["to"].split("@")[0] for m in mailer.sent if "child" in m["subject"])

    async def set_up():
        _, _, record = await _wrote(sessions)
        async with sessions.begin() as session:
            for reviewer in await session.scalars(select(SafeguardingReviewer)):
                for name in ("phone", "gone"):
                    session.add(
                        SafeguardingDevice(
                            reviewer_id=reviewer.id,
                            endpoint=f"https://fcm.googleapis.com/{reviewer.id}/{name}",
                        )
                    )
        return record

    record = asyncio.run(set_up())
    start = record.created_at.replace(minute=0, second=0) + timedelta(hours=1)
    tick = lambda when: asyncio.run(worker.tick(when))  # noqa: E731

    tick(start)
    tick(start + timedelta(hours=20))
    assert told() == ["lydia", "teslim"] and len(pushed) == 4
    for message in mailer.sent:
        assert "Ada" not in message["text"] and "hits" not in message["text"]

    # A day unopened: both, by both, once an hour, for as long as it takes.
    late = start + timedelta(hours=24)
    for minutes in (0, 10, 60, 61, 60 * 24 * 9):
        tick(late + timedelta(minutes=minutes))
    assert len(told()) == 2 + 3 * 2 and len(pushed) == 4 + 3 * 2
    assert "Not opened" in mailer.sent[-1]["subject"]

    _sign_in(client, mailer)
    assert client.post(f"/safeguarding/{record.id}").status_code == 200
    tick(late + timedelta(days=10))
    assert len(told()) == 8


def test_an_alert_that_fails_is_tried_again_and_the_other_reviewer_is_still_told(review):
    _, mailer, sessions, bucket = review
    down = {"lydia@nevolearning-tests.com"}

    class Flaky:
        async def send(self, **message):
            if message["to"] in down:
                raise RuntimeError("refused")
            await mailer.send(**message)

    worker = alerts.SafeguardingAlerts(sessions, Flaky(), bucket)

    async def run():
        await _wrote(sessions)
        await worker.tick()
        assert [m["to"] for m in mailer.sent] == ["teslim@nevolearning-tests.com"]
        down.clear()
        await worker.tick()
        await worker.tick()
        assert len(mailer.sent) == 2
        async with sessions() as session:
            assert await session.scalar(select(func.count(SafeguardingAlert.id))) == 2

    asyncio.run(run())


def test_only_a_named_reviewer_reads_it_and_every_reading_is_logged(review):
    client, mailer, sessions, bucket = review
    _, _, record = asyncio.run(_wrote(sessions))
    asyncio.run(records.move_to_storage(sessions, bucket))
    url = f"/safeguarding/{record.id}"

    stranger = client.post("/safeguarding/code", data={"email": "someone@example.com"})
    known = client.post("/safeguarding/code", data={"email": "lydia@nevolearning-tests.com"})
    assert stranger.status_code == known.status_code == 200
    assert [m["to"] for m in mailer.sent] == ["lydia@nevolearning-tests.com"]
    assert "hits" not in client.post(url).text

    for email in ("lydia@nevolearning-tests.com", "teslim@nevolearning-tests.com"):
        listed = _sign_in(client, mailer, email)
        assert "Ada" not in listed.text and "hits" not in listed.text
        page = client.post(url)
        assert "he hits me when mum is &lt;out&gt;" in page.text and "Ada, 1" in page.text
        assert page.headers["cache-control"] == "no-store"
        # A script on our other site has the cookie, and is still refused.
        other = {"Origin": "https://app.nevolearning.com"}
        assert client.post(url, headers=other).status_code == 403
        client.post("/safeguarding/sign-out")
        assert "hits" not in client.post(url).text

    async def log():
        async with sessions() as session:
            return list(
                await session.scalars(
                    select(SafeguardingOpening.reviewer_name)
                    .where(SafeguardingOpening.record_id == record.id)
                    .order_by(SafeguardingOpening.opened_at)
                )
            )

    assert asyncio.run(log()) == ["Lydia", "Teslim"]


def test_a_reading_that_fails_does_not_stop_the_reminders(review):
    client, mailer, sessions, bucket = review
    _, _, record = asyncio.run(_wrote(sessions))
    asyncio.run(records.move_to_storage(sessions, bucket))
    _sign_in(client, mailer)
    bucket.down = True
    assert client.post(f"/safeguarding/{record.id}").status_code == 500

    async def opened():
        async with sessions() as session:
            return (await session.get(SafeguardingRecord, record.id)).opened_at

    assert asyncio.run(opened()) is None


def test_a_code_dies_after_five_guesses_and_after_ten_minutes(review):
    _, _, sessions, _ = review
    email = "lydia@nevolearning-tests.com"

    async def run():
        async with sessions() as session:
            _, code = await reviewers.issue_code(session, email)
            wrong = "000000" if code != "000000" else "111111"
            for _ in range(5):
                assert await reviewers.redeem_code(session, email, wrong) is None
            assert await reviewers.redeem_code(session, email, code) is None

            _, code = await reviewers.issue_code(session, email)
            latest = await session.scalar(
                select(SafeguardingSignIn).order_by(SafeguardingSignIn.created_at.desc()).limit(1)
            )
            latest.expires_at = datetime.now(UTC) - timedelta(seconds=1)
            await session.commit()
            assert await reviewers.redeem_code(session, email, code) is None

    asyncio.run(run())


def test_a_push_is_signed_and_goes_only_to_a_browsers_own_service(review):
    client, mailer, *_ = review
    headers = alerts.push_headers("https://web.push.apple.com/abc")
    token = headers["Authorization"].split("t=")[1].split(",")[0]
    signing, _, signature = token.rpartition(".")
    import base64

    raw = base64.urlsafe_b64decode(signature + "==")
    alerts._push_key().public_key().verify(
        encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")),
        signing.encode(),
        ec.ECDSA(hashes.SHA256()),
    )
    good = {"endpoint": "https://web.push.apple.com/abc"}
    assert client.post("/safeguarding/devices", json=good).status_code == 401
    _sign_in(client, mailer)
    assert client.post("/safeguarding/devices", json=good).status_code == 204
    for bad in ("http://web.push.apple.com/a", "https://localhost/a", "https://xpush.apple.com/a"):
        assert client.post("/safeguarding/devices", json={"endpoint": bad}).status_code == 422
