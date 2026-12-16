"""PAYSTACK_MODE picks the key; a live payment is never lost to a switch."""

import asyncio
import hashlib
import hmac

import pytest

from nevo.payments.config import PaystackSettings
from nevo.payments.errors import PaymentProviderRejectedError
from nevo.payments.paystack import PaystackClient

LIVE = "sk_live_" + "l" * 40
TEST = "sk_test_" + "t" * 40


def _settings(**values: str) -> PaystackSettings:
    return PaystackSettings(**values)  # type: ignore[arg-type]


def _signed(payload: bytes, key: str) -> str:
    return hmac.new(key.encode(), payload, hashlib.sha512).hexdigest()


def test_the_mode_picks_which_of_the_two_keys_is_used():
    both = {"PAYSTACK_LIVE_SECRET_KEY": LIVE, "PAYSTACK_TEST_SECRET_KEY": TEST}
    assert PaystackClient(_settings(**both, PAYSTACK_MODE="live")).secret() == LIVE
    test = PaystackClient(_settings(**both, PAYSTACK_MODE="test"))
    assert test.secret() == TEST and test.test_mode
    assert _settings(**both).mode == "live"  # unset means live


def test_the_old_single_key_still_works_in_its_own_slot():
    assert _settings(PAYSTACK_SECRET_KEY=LIVE).secret_key.get_secret_value() == LIVE
    only_test = _settings(PAYSTACK_SECRET_KEY=TEST)
    assert only_test.mode == "test" and only_test.secret_key.get_secret_value() == TEST
    moved = _settings(PAYSTACK_SECRET_KEY=LIVE, PAYSTACK_TEST_SECRET_KEY=TEST, PAYSTACK_MODE="test")
    assert moved.secret_key.get_secret_value() == TEST
    assert moved.key_for("live").get_secret_value() == LIVE


@pytest.mark.parametrize(
    ("values", "mode"),
    [
        ({"PAYSTACK_LIVE_SECRET_KEY": TEST, "PAYSTACK_MODE": "live"}, "live"),
        ({"PAYSTACK_TEST_SECRET_KEY": LIVE, "PAYSTACK_MODE": "test"}, "test"),
    ],
)
def test_a_key_in_the_wrong_slot_is_refused_not_used(values, mode):
    settings = _settings(**values)
    assert settings.mode == mode
    assert settings.secret_key is None
    assert not PaystackClient(settings).configured


def test_a_live_webhook_lands_in_either_mode_a_test_one_only_in_test():
    payload = b'{"event":"charge.success"}'
    for mode in ("live", "test"):
        client = PaystackClient(
            _settings(
                PAYSTACK_LIVE_SECRET_KEY=LIVE, PAYSTACK_TEST_SECRET_KEY=TEST, PAYSTACK_MODE=mode
            )
        )
        assert client.webhook_secret_for(payload, _signed(payload, LIVE)) == LIVE
        test_signed = client.webhook_secret_for(payload, _signed(payload, TEST))
        assert test_signed == (TEST if mode == "test" else None)
        assert client.webhook_secret_for(payload, "forged") is None


def _recording(client, found_by):
    asked = []

    async def verify(reference, *, secret=None):
        asked.append(secret or client.secret())
        if (secret or client.secret()) != found_by:
            raise PaymentProviderRejectedError("Transaction reference not found")
        return "found"

    client.verify_transaction = verify
    return asked


def test_a_live_checkout_is_still_found_after_switching_to_test():
    client = PaystackClient(
        _settings(
            PAYSTACK_LIVE_SECRET_KEY=LIVE, PAYSTACK_TEST_SECRET_KEY=TEST, PAYSTACK_MODE="test"
        )
    )
    asked = _recording(client, found_by=LIVE)
    assert asyncio.run(client.verify_anywhere("nevo-me-1")) == "found"
    assert asked == [TEST, LIVE]


def test_in_live_mode_a_test_payment_is_never_looked_up():
    client = PaystackClient(
        _settings(
            PAYSTACK_LIVE_SECRET_KEY=LIVE, PAYSTACK_TEST_SECRET_KEY=TEST, PAYSTACK_MODE="live"
        )
    )
    asked = _recording(client, found_by=TEST)
    with pytest.raises(PaymentProviderRejectedError):
        asyncio.run(client.verify_anywhere("nevo-me-1"))
    assert asked == [LIVE]
