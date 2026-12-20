"""S124: two failures that must reach someone at Nevo (Lydia, 8 Dec, section 7)."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

from nevo.ops.support_alerts import Throttle


class Recorder:
    def __init__(self) -> None:
        self.sent: list[tuple[str, list[str]]] = []

    async def __call__(self, subject: str, lines: list[str]) -> None:
        self.sent.append((subject, lines))


def test_the_throttle_lets_one_through_per_key_per_window() -> None:
    throttle = Throttle(timedelta(minutes=15))
    now = datetime(2026, 12, 9, 12, tzinfo=UTC)
    assert throttle.allow("a", now)
    assert not throttle.allow("a", now + timedelta(minutes=14))
    assert throttle.allow("b", now)
    assert throttle.allow("a", now + timedelta(minutes=15))


def test_a_failing_school_sign_in_tells_support_once_a_quarter_hour(monkeypatch) -> None:
    from nevo.api import sso
    from tests.sso.test_api import client_for

    recorder = Recorder()
    monkeypatch.setattr(sso, "support_alert", lambda delivery: recorder)
    monkeypatch.setattr(sso, "_SSO_ALERTS", Throttle(timedelta(minutes=15)))
    client, service, _ = client_for()

    async def broken(**_):
        raise LookupError("This school's sign-in is not connected.")

    service.callback = broken
    for _ in range(3):
        response = client.get(
            "/api/v1/auth/sso/google/callback",
            params={"code": "abc", "state": "nevo-school:google"},
        )
        assert response.status_code == 400

    assert len(recorder.sent) == 1
    subject, lines = recorder.sent[0]
    assert "nevo-school" in subject and "google" in subject
    assert any("locked out" in line for line in lines)


def test_a_lesson_that_fails_to_process_tells_support() -> None:
    from nevo.content_parsing import upload_worker
    from nevo.content_parsing.upload_worker import UploadParsingWorker

    upload_id, token = uuid4(), uuid4()
    job = SimpleNamespace(
        id=upload_id,
        parse_lease_token=token,
        school_id=None,
        stage="reading",
        status="processing",
        failure_reason=None,
    )

    class Session:
        async def get(self, model, key, **_):
            return job if model is upload_worker.UploadJob else None

    class Sessions:
        @asynccontextmanager
        async def begin(self):
            yield Session()

    class BrokenParser:
        async def parse(self, **_):
            raise RuntimeError("the model returned nothing")

    recorder = Recorder()
    worker = UploadParsingWorker(Sessions(), BrokenParser(), alert=recorder)

    async def claim():
        return (upload_id, token, "lesson.txt", b"Text", {"contentIsExtractedText": True}, uuid4())

    async def renew(*_):
        await asyncio.sleep(3600)

    worker._claim = claim
    worker._renew = renew
    assert asyncio.run(worker.process_next()) is True

    assert job.status == "failed"
    assert len(recorder.sent) == 1
    subject, lines = recorder.sent[0]
    assert "Lesson upload failed" in subject
    assert f"Upload: {upload_id}" in lines
    assert "School: none (a /me learner)" in lines
    assert "Failure: RuntimeError" in lines
    # No lesson content reaches the email.
    assert not any("Text" == line for line in lines)
