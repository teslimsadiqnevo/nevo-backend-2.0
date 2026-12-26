"""S187: the opening email goes once to each waitlist address, in Lydia's words."""

import asyncio
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select, update

from nevo.db.models.me import MeContactRequest
from nevo.me import waitlist_opening
from nevo.me.waitlist_opening import (
    CLOSES,
    OPENS,
    PARAGRAPHS,
    SUBJECT,
    send_on_opening_evening,
    send_opening_email,
    waiting,
)
from nevo.notifications.email import EmailDeliveryUnavailableError
from tests.integration.test_me_identity import URL, _address, _register, me  # noqa: F401

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]


def _only(sessions, *entries):
    """Leave just these waiting: the test database keeps other tests' rows."""

    async def run():
        async with sessions.begin() as session:
            await session.execute(
                update(MeContactRequest).values(opening_email_at=datetime.now(UTC))
            )
            session.add_all(
                MeContactRequest(kind=kind, email=email, created_at=datetime.now(UTC))
                for kind, email in entries
            )

    asyncio.run(run())


def _marked(sessions, email):
    async def run():
        async with sessions() as session:
            return await session.scalar(
                select(MeContactRequest.opening_email_at).where(MeContactRequest.email == email)
            )

    return asyncio.run(run())


def _send(sessions, mailer):
    return asyncio.run(send_opening_email(sessions, mailer, pause=0))


def test_each_waitlist_address_gets_it_once_and_an_enquiry_never(me):  # noqa: F811
    _, mailer, sessions = me
    first, second, enquiry = _address(), _address(), _address()
    _only(sessions, ("waitlist", first), ("waitlist", second), ("enquiry", enquiry))

    assert asyncio.run(waiting(sessions)) == 2
    assert _send(sessions, mailer).sent == 2
    assert _send(sessions, mailer).sent == 0

    assert [item["to"] for item in mailer.sent] == [first, second]
    message = mailer.sent[0]
    assert message["subject"] == SUBJECT == "Nevo is open"
    for paragraph in PARAGRAPHS:
        assert paragraph in message["text"]
    assert "Create your account: https://app.nevolearning-tests.com/me/signup" in message["text"]


def test_an_address_on_the_list_twice_is_sent_one_email(me):  # noqa: F811
    _, mailer, sessions = me
    twice = _address()
    _only(sessions, ("waitlist", twice), ("waitlist", twice))

    assert asyncio.run(waiting(sessions)) == 1
    assert _send(sessions, mailer).sent == 1
    assert _send(sessions, mailer).sent == 0
    assert [item["to"] for item in mailer.sent] == [twice]


def test_a_refused_send_can_be_retried_and_an_unanswered_one_is_not(me, monkeypatch):  # noqa: F811
    _, mailer, sessions = me
    refused, unanswered = _address(), _address()
    _only(sessions, ("waitlist", refused), ("waitlist", unanswered))
    deliver = mailer.send

    async def failing(*, to, **message):
        if to == refused:
            raise EmailDeliveryUnavailableError("Resend rejected the email with status 429")
        raise EmailDeliveryUnavailableError("unreachable") from httpx.ReadTimeout("slow")

    monkeypatch.setattr(mailer, "send", failing)
    result = _send(sessions, mailer)
    assert (result.sent, len(result.refused), len(result.unknown)) == (0, 1, 1)
    assert _marked(sessions, refused) is None
    assert _marked(sessions, unanswered) is not None

    monkeypatch.setattr(mailer, "send", deliver)
    assert _send(sessions, mailer).sent == 1
    assert [item["to"] for item in mailer.sent] == [refused]


def test_someone_who_already_has_an_account_is_left_out(me):  # noqa: F811
    """Lydia, 26 Dec: it tells them to create an account and they have one."""
    client, mailer, sessions = me
    has_one, has_none = _address(), _address()
    _register(client, has_one, born=date(2001, 5, 1))
    mailer.sent.clear()
    _only(sessions, ("waitlist", has_one), ("waitlist", has_none))

    assert asyncio.run(waiting(sessions)) == 1
    assert _send(sessions, mailer).sent == 1
    assert [item["to"] for item in mailer.sent] == [has_none]


def test_the_job_sends_only_on_the_opening_evening(me, monkeypatch):  # noqa: F811
    _, mailer, sessions = me
    monkeypatch.setattr(waitlist_opening, "PAUSE_SECONDS", 0)
    email = _address()
    _only(sessions, ("waitlist", email))
    # Monday 4 January 2027, six in the evening in Lagos (an hour ahead of UTC).
    assert (OPENS + timedelta(hours=1)).strftime("%A %d %B %Y %H:%M") == (
        "Monday 04 January 2027 18:00"
    )

    def run(now):
        return asyncio.run(send_on_opening_evening(sessions, mailer, now=now))

    for early_or_late in (datetime.now(UTC), OPENS - timedelta(minutes=1), CLOSES):
        assert run(early_or_late) == "not the opening evening"
    assert mailer.sent == []
    assert run(OPENS) == "opening email: sent 1, refused 0, no answer 0"
    assert run(OPENS + timedelta(minutes=15)) == "opening email: sent 0, refused 0, no answer 0"
    assert [item["to"] for item in mailer.sent] == [email]
