"""The paths in emails, asserted against the app's real routes.

A parent's consent link pointed at a page that does not exist for as long as
nothing wrote the expected URL down. These are that record: if a path changes
here without the app changing, this fails.
"""

from nevo.notifications.links import (
    admin_email_confirmation_url,
    admin_invite_url,
    join_url,
    me_sign_up_url,
    parent_consent_url,
    password_reset_url,
    teacher_upload_url,
)

BASE = "https://www.nevolearning.com"


def test_parent_consent_link_carries_the_token_in_the_path() -> None:
    # Verified against the deployed app: /parent/<x> makes it request
    # GET /api/v1/consents/parent/<x>, so the last segment is the token.
    # Sending ?token= instead made it look up a consent named "consent".
    assert parent_consent_url(BASE, token="abc123") == "https://www.nevolearning.com/parent/abc123"


def test_join_link_carries_the_token_in_the_path() -> None:
    assert join_url(BASE, token="abc123") == "https://www.nevolearning.com/join/abc123"


def test_admin_confirmation_link_carries_the_token_in_the_path() -> None:
    # The route the frontend built is /auth/admin/confirm/[token], so the
    # token is a path segment here as it is in the parent link.
    assert (
        admin_email_confirmation_url(BASE, token="abc123")
        == "https://www.nevolearning.com/auth/admin/confirm/abc123"
    )


def test_password_reset_link() -> None:
    assert (
        password_reset_url(BASE, token="abc123")
        == "https://www.nevolearning.com/reset-password?token=abc123"
    )


def test_a_trailing_slash_on_the_base_url_does_not_double_up() -> None:
    assert parent_consent_url(BASE + "/", token="t") == f"{BASE}/parent/t"


def test_a_token_needing_escaping_survives_both_forms() -> None:
    token = "a b/c+d"
    assert parent_consent_url(BASE, token=token) == f"{BASE}/parent/a%20b%2Fc%2Bd"
    assert join_url(BASE, token=token) == f"{BASE}/join/a%20b%2Fc%2Bd"
    assert (
        admin_email_confirmation_url(BASE, token=token)
        == f"{BASE}/auth/admin/confirm/a%20b%2Fc%2Bd"
    )


def test_admin_invite_link_opens_the_activation_page() -> None:
    # AO-160: the app's adminActivationLink is /auth/admin/activate?token=.
    assert admin_invite_url(BASE, token="a b/c") == f"{BASE}/auth/admin/activate?token=a+b%2Fc"


def test_a_connected_drive_lands_on_the_upload_page() -> None:
    assert (
        teacher_upload_url(BASE, connected="google_drive")
        == f"{BASE}/teacher/lessons/upload?connected=google_drive"
    )


def test_the_waitlist_email_opens_the_sign_up_page() -> None:
    assert me_sign_up_url(BASE) == f"{BASE}/me/signup"
