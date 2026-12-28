"""Every link the backend puts in an email, built in one place.

A parent received a consent email whose link led to a page that does not
exist: the backend sent ``/consent/parent?token=`` and the app serves
``/parent/<token>``. The path lived inline in the service that sent the mail,
so nothing compared it against the app's routes and nothing failed when it
drifted.

The paths below are the app's, checked against the deployed frontend. A change
to one is a change to this file, and the tests next to it are the contract.
"""

from __future__ import annotations

from urllib.parse import quote, urlencode

#: Where a parent answers a consent request.
#:
#: The token is a path segment, not a query parameter. Verified against the
#: deployed app rather than guessed a second time: opening /parent/<x> makes
#: it call GET /api/v1/consents/parent/<x>, so the last segment IS the token.
#: The first attempt at this fix sent /consent/parent?token=..., which the
#: app read as the token "consent" and looked up a consent that cannot exist.
PARENT_CONSENT_PATH = "/parent"

#: Where an invited teacher or admin finishes setting up their account.
JOIN_PATH = "/join"

#: Where an administrator confirms they own the address they registered with.
#:
#: The token is a path segment here too, the same shape as the parent link:
#: /auth/admin/confirm/<token>. Confirmed by the frontend against the route it
#: built, not guessed - the earlier ?token= spelling would have landed on a
#: route that does not exist once the screen ships (SCRUM-151).
ADMIN_EMAIL_CONFIRMATION_PATH = "/auth/admin/confirm"

#: Where a password reset lands.
#:
#: Unverified: the deployed app answers 404 for this and for every spelling of
#: it tried, so the screen appears not to exist yet. Left as it was rather than
#: swapped for a different guess; raised with the frontend.
PASSWORD_RESET_PATH = "/reset-password"

#: Where a parent's one-time withdraw link lands (L40, T20).
#:
#: The app's page has been live at /parent/withdraw/<token> since 6 Dec (Yinka,
#: 9 Dec), so the consent receipt carries the link. Set it back to None to stop
#: sending it; parent_withdraw_url adds the token itself.
PARENT_WITHDRAW_PATH: str | None = "/parent/withdraw"


def _url(base_url: str, path: str, **query: str) -> str:
    link = f"{base_url.rstrip('/')}{path}"
    return f"{link}?{urlencode(query)}" if query else link


def parent_consent_url(base_url: str, *, token: str) -> str:
    """The token goes in the path, the way the app reads it."""

    return _url(base_url, f"{PARENT_CONSENT_PATH}/{quote(token, safe='')}")


def join_url(base_url: str, *, token: str) -> str:
    """The token is in the path here, not the query, as the app expects."""
    return _url(base_url, f"{JOIN_PATH}/{quote(token, safe='')}")


#: Where an invited administrator accepts (S98, AO-160). It posts the token to
#: /admin/team/invitations/accept. Checked against the app's route list
#: (19 Dec) and its own adminActivationLink, which reads ?token=. It was
#: /admin/join/<token>, a page the app never had.
ADMIN_INVITE_PATH = "/auth/admin/activate"


def admin_invite_url(base_url: str, *, token: str) -> str:
    """The token goes in the query here: the page is one form, not one per token."""

    return _url(base_url, ADMIN_INVITE_PATH, token=token)


#: Where a teacher adds a lesson, and lands after connecting their own Drive
#: or OneDrive (S118).
TEACHER_UPLOAD_PATH = "/teacher/lessons/upload"


def teacher_upload_url(base_url: str, **query: str) -> str:
    return _url(base_url, TEACHER_UPLOAD_PATH, **query)


def admin_email_confirmation_url(base_url: str, *, token: str) -> str:
    """The token goes in the path, as the admin confirmation screen reads it."""

    return _url(base_url, f"{ADMIN_EMAIL_CONFIRMATION_PATH}/{quote(token, safe='')}")


def password_reset_url(base_url: str, *, token: str, sign_in_for: str | None = None) -> str:
    """S132: &for= names whose sign-in the page ends on: me, teacher, admin,
    parent or child. Left out when the account has no sign-in to end on."""

    if sign_in_for:
        return _url(base_url, PASSWORD_RESET_PATH, token=token, **{"for": sign_in_for})
    return _url(base_url, PASSWORD_RESET_PATH, token=token)


#: Where a /me learner's nominated guardian answers (Phase 1b).
#:
#: Unverified: the app has no such screen yet. The path is proposed to the
#: frontend, not confirmed - the same shape as the parent link, token in the
#: path, which the app calls back as GET /api/v1/guardian/<token>.
GUARDIAN_CONSENT_PATH = "/guardian"


def guardian_consent_url(base_url: str, *, token: str) -> str:
    return _url(base_url, f"{GUARDIAN_CONSENT_PATH}/{quote(token, safe='')}")


#: Where "Buy another month" in a /me renewal reminder lands. Proposed, not
#: yet confirmed with the frontend.
ME_TIERS_PATH = "/me/tiers"


def me_tiers_url(base_url: str) -> str:
    return _url(base_url, ME_TIERS_PATH)


#: Where a learner sees, and cancels, their renewal.
ME_PLAN_PATH = "/me/plan"


def me_plan_url(base_url: str) -> str:
    return _url(base_url, ME_PLAN_PATH)


#: The /me sign-in page. Checked live on 10 Dec: /me/sign-in answers, while
#: /login and /sign-in are 404 on nevolearning.com.
ME_SIGN_IN_PATH = "/me/sign-in"


def me_sign_in_url(base_url: str) -> str:
    return _url(base_url, ME_SIGN_IN_PATH)


#: Where the waitlist's opening email leads. Checked live on 26 Dec.
ME_SIGN_UP_PATH = "/me/signup"


def me_sign_up_url(base_url: str) -> str:
    return _url(base_url, ME_SIGN_UP_PATH)


#: Document 07, the page Lydia's consent sentence points to. Checked live on 27 Dec.
PROVIDERS_PATH = "/legal/providers"


def providers_url(base_url: str) -> str:
    return _url(base_url, PROVIDERS_PATH)


#: Each school-side sign-in page, from the app's route list (11 Dec), every
#: one checked live that day. One door per kind of account: every admin role
#: shares one, a parent signs in with an emailed code, a child with a PIN.
ADMIN_SIGN_IN_PATH = "/auth/admin"
TEACHER_SIGN_IN_PATH = "/auth/teacher"
PARENT_SIGN_IN_PATH = "/parent-sign-in"
CHILD_SIGN_IN_PATH = "/auth/login"


def sign_in_url(base_url: str, path: str) -> str:
    return _url(base_url, path)


def parent_withdraw_url(base_url: str, *, token: str) -> str | None:
    """The withdraw link's page, or None while the app's route is unconfirmed."""

    if PARENT_WITHDRAW_PATH is None:
        return None
    return _url(base_url, f"{PARENT_WITHDRAW_PATH}/{quote(token, safe='')}")
