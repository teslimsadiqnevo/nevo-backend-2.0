"""S20: a refused password reset carries detail.code reset_link_invalid."""

import pytest

from tests.integration.test_me_identity import URL

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]


def test_an_unknown_reset_link_says_reset_link_invalid(me):
    client, _, _ = me
    refused = client.post(
        "/api/v1/auth/password-reset/complete",
        json={"token": "never-issued-" + "x" * 40, "password": "a brand new passphrase"},
    )
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"]["code"] == "reset_link_invalid"
    assert refused.json()["detail"]["message"]
