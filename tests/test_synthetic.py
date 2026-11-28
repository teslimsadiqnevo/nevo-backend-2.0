"""nevo.synthetic: what makes seeded data unable to reach a real person."""

import httpx
import pytest
from pydantic import SecretStr

from nevo.notifications.email import EmailSettings, ResendEmailDelivery
from nevo.synthetic import is_live_paystack_key, is_reserved_address


@pytest.mark.parametrize(
    ("address", "reserved"),
    [
        ("seeded@nevo.test", True),
        ("Guardian@Nevo.TEST", True),
        ("a@x.invalid", True),
        ("a@x.localhost", True),
        ("a@x.example", True),
        ("head@example.com", False),
        ("ada@gmail.com", False),
        ("", False),
        (None, False),
    ],
)
def test_reserved_addresses(address, reserved):
    assert is_reserved_address(address) is reserved


def test_only_sk_test_is_test_mode():
    assert is_live_paystack_key("sk_live_abc")
    assert not is_live_paystack_key("sk_test_abc")
    assert not is_live_paystack_key(None)


@pytest.mark.anyio
async def test_the_mailer_never_asks_resend_to_send_to_a_seeded_address(monkeypatch):
    calls: list[object] = []

    async def post(self, *args, **kwargs):
        calls.append(args)
        return httpx.Response(200, json={"id": "x"})

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    mailer = ResendEmailDelivery(EmailSettings(resend_api_key=SecretStr("re_test")))

    await mailer.send(to="guardian@nevo.test", subject="s", text="t")
    assert calls == []

    await mailer.send(to="head@example.com", subject="s", text="t")
    assert len(calls) == 1
