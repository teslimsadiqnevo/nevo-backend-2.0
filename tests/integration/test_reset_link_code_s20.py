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


def test_s132_each_account_kind_has_its_own_sign_in_on_the_reset_link():
    from types import SimpleNamespace

    from nevo.auth.individual import sign_in_for
    from nevo.domain.accounts.vocabulary import UserStatus
    from nevo.notifications.links import password_reset_url

    def user(role, account_type="school", status="active"):
        status = UserStatus(status)
        return SimpleNamespace(
            role=role, account_type=account_type, status=status, deactivated_at=None
        )

    assert sign_in_for(user("student", account_type="individual")) == "me"
    assert sign_in_for(user("teacher")) == "teacher"
    assert sign_in_for(user("senco_admin")) == "admin"
    assert sign_in_for(user("teacher", status="invited")) is None
    assert password_reset_url("https://x", token="t", sign_in_for="admin").endswith(
        "?token=t&for=admin"
    )
    assert password_reset_url("https://x", token="t") == "https://x/reset-password?token=t"
