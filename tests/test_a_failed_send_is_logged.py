"""A send Resend refuses, or cannot be reached for, leaves a line in the logs.

Most callers catch the failure and carry on, which is right (a sign-up is not
failed over the email provider) but left nothing anywhere to say an email
never went. 10 Dec: "emails aren't dropping" had no trace to start from.
"""

from __future__ import annotations

import logging

import httpx
import pytest
from pydantic import SecretStr

from nevo.notifications.email import (
    EmailDeliveryUnavailableError,
    EmailSettings,
    ResendEmailDelivery,
)


class _Refusing:
    async def __aenter__(self) -> _Refusing:
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    async def post(self, *_: object, **__: object) -> httpx.Response:
        return httpx.Response(
            403,
            json={"name": "validation_error", "message": "The domain is not verified."},
            request=httpx.Request("POST", "https://api.resend.com/emails"),
        )


class _Unreachable(_Refusing):
    async def post(self, *_: object, **__: object) -> httpx.Response:
        raise httpx.ConnectError("refused")


def _mailer(key: str | None = "re_test") -> ResendEmailDelivery:
    return ResendEmailDelivery(EmailSettings(resend_api_key=SecretStr(key) if key else None))


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("client", "expected"), [(_Refusing, "domain is not verified"), (_Unreachable, "ConnectError")]
)
async def test_a_failed_send_says_why_in_the_log(monkeypatch, caplog, client, expected):
    monkeypatch.setattr(httpx, "AsyncClient", lambda **_: client())

    with caplog.at_level(logging.ERROR), pytest.raises(EmailDeliveryUnavailableError):
        await _mailer().send(to="parent@example.com", subject="Your code", text="t")

    line = caplog.text
    assert "Email not sent" in line and expected in line and "Your code" in line
    assert "parent@example.com" not in line, "no address in the log"
    assert "re_test" not in line, "never the key"


@pytest.mark.anyio
async def test_an_unconfigured_mailer_says_so(caplog):
    with caplog.at_level(logging.ERROR), pytest.raises(EmailDeliveryUnavailableError):
        await _mailer(None).send(to="parent@example.com", subject="Your code", text="t")

    assert "not configured" in caplog.text
