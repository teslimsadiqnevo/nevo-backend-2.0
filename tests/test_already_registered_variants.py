"""ME-K21 for every kind of account an address can belong to.

Signing up on /me with an address already in use gets an email, never an
error on screen. Lydia's wording is the /me learner's; every other account
gets a variant whose button opens the sign-in page that will let it in, and
an account that has no page to go to (closed, or invited and not yet set up)
gets no button at all.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from nevo.auth.individual import already_registered_kind
from nevo.domain.accounts.vocabulary import UserRole, UserStatus
from nevo.notifications import me_copy
from nevo.notifications.links import sign_in_url

BASE = "https://nevolearning.com"


def _user(role=UserRole.TEACHER, status=UserStatus.ACTIVE, account_type="school", closed=False):
    return SimpleNamespace(
        role=role,
        status=status,
        account_type=account_type,
        deactivated_at=datetime(2026, 12, 1, tzinfo=UTC) if closed else None,
        first_name="Ada",
    )


@pytest.mark.parametrize(
    ("user", "kind", "page"),
    [
        (_user(UserRole.STUDENT, account_type="individual"), "me", "/me/sign-in"),
        (_user(UserRole.OTHER_ADMIN), "school_staff", "/auth/admin"),
        (_user(UserRole.SENCO_ADMIN), "school_staff", "/auth/admin"),
        (_user(UserRole.TEACHER), "school_staff", "/auth/teacher"),
        (_user(UserRole.TEACHER, UserStatus.INVITED), "staff_invited", None),
        (_user(UserRole.OTHER_ADMIN, UserStatus.INVITED), "staff_invited", None),
        (_user(UserRole.PARENT_GUARDIAN), "parent", "/parent-sign-in"),
        # Consent creates an invited parent; an emailed code still lets them in.
        (_user(UserRole.PARENT_GUARDIAN, UserStatus.INVITED), "parent", "/parent-sign-in"),
        (_user(UserRole.STUDENT), "school_child", "/auth/login"),
        (_user(UserRole.TEACHER, UserStatus.DEACTIVATED), "closed", None),
        (_user(UserRole.TEACHER, closed=True), "closed", None),
        (_user(UserRole.STUDENT, account_type="individual", closed=True), "closed", None),
    ],
)
def test_every_account_is_sent_to_the_door_that_opens_for_it(user, kind, page) -> None:
    assert already_registered_kind(user) == (kind, page)


@pytest.mark.parametrize(
    "kind", ["me", "school_staff", "staff_invited", "parent", "school_child", "closed"]
)
def test_every_variant_keeps_lydias_shape(kind) -> None:
    email = me_copy.already_registered_email(kind, first_name="Ada")
    url = sign_in_url(BASE, "/somewhere") if email.cta else None
    text = email.text(url)

    assert email.paragraphs[0] == "Hello Ada,"
    assert "could not create a new" in email.paragraphs[1]
    assert "someone tried" not in text
    assert "ignore this email" in text
    assert "—" not in text, "no em dashes (the copy sheet's rule)"
    if email.cta:
        assert f"Sign in: {url}" in text
    else:
        assert "Sign in:" not in text


def test_the_me_learner_still_gets_lydias_words_exactly() -> None:
    email = me_copy.already_registered_email("me", first_name="Ada")

    assert email.paragraphs == me_copy.already_registered_paragraphs(first_name="Ada")
    assert email.subject == "You already have a Nevo account"


def test_a_school_or_family_account_is_told_how_to_use_nevo_on_their_own() -> None:
    for kind in ("school_staff", "staff_invited", "parent", "school_child"):
        text = me_copy.already_registered_email(kind, first_name=None).text(None)
        assert "different email address" in text, kind
    closed = me_copy.already_registered_email("closed", first_name=None).text(None)
    assert "support@nevolearning.com" in closed and "Hello there," in closed
