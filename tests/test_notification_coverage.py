"""Every kind of notification is actually produced by something.

NotificationType declared nine kinds and two were ever written: an admin
welcome and a PIN reset request. The other seven had categories, preference
switches and a delivery worker waiting for them, and nothing raised any of
them - so a teacher could mute a notification that did not exist and wait for
one that was never coming.
"""

from __future__ import annotations

import subprocess

import pytest

from nevo.domain.accounts.vocabulary import NotificationType

#: Raised by code, with where to look. A kind that cannot be pointed at a
#: trigger is a kind nobody receives.
TRIGGERED: dict[NotificationType, str] = {
    NotificationType.ADMIN_WELCOME: "a school finishes registration",
    NotificationType.PIN_RESET_REQUESTED: "a student asks for a PIN reset",
    NotificationType.INVOICE_ISSUED: "an invoice is issued",
    NotificationType.SSO_NEEDS_ATTENTION: "a roster sync is refused by the provider",
    NotificationType.ROSTER_SYNC_COMPLETED: "a roster sync finishes cleanly",
    NotificationType.ROSTER_SYNC_NEEDS_ATTENTION: "a sync leaves classes unmapped",
    NotificationType.CONSENT_ACTION_REQUIRED: "a consent request goes out to a parent",
    NotificationType.ATTENTION_SUMMARY: "the weekly digest job runs",
    NotificationType.MODALITY_SHIFT: "a lesson finishes in which delivery changed",
    NotificationType.PAYMENT_CLEARED: "a payment settles an invoice",
    NotificationType.PAYMENT_REVERSED: "the bank returns or reverses a school's payment",
    NotificationType.DEACTIVATED_STUDENT_SUPPORT_REQUESTED: (
        "a teacher asks an administrator to review a deactivated learner"
    ),
    NotificationType.CONCEPT_SUPPORT_NEEDED: (
        "a teacher raises a concern and no learning support holder is named, "
        "so it falls back to the school's admins"
    ),
    NotificationType.SAFEGUARDING_FLAG: (
        "a new block or safeguard entry reaches a school's safeguarding list"
    ),
    NotificationType.SCHOOL_UPDATE: "a teacher or admin sends parents an update (S101)",
}

#: The four a child can receive, declared ahead of the code that raises them.
#:
#: Deliberately listed here rather than claimed as triggered. A child's bell
#: was always empty because every kind addressed an adult, so the types had to
#: exist before the console could render anything at all - but a type with no
#: producer is exactly what this file exists to catch, so each one stays on
#: this list until something raises it. Ask B34.
AWAITING_A_TRIGGER: set[NotificationType] = {
    NotificationType.LESSON_ASSIGNED,
    NotificationType.REVIEW_DUE,
    NotificationType.TEACHER_REPLIED,
    NotificationType.SIGN_IN_CHANGED,
}


def test_every_kind_is_accounted_for() -> None:
    # A new kind must land in one list or the other, rather than quietly
    # joining the seven that nothing produced.
    assert set(TRIGGERED) | AWAITING_A_TRIGGER == set(NotificationType)
    assert not set(TRIGGERED) & AWAITING_A_TRIGGER


@pytest.mark.parametrize("notification_type", sorted(TRIGGERED, key=lambda t: t.value))
def test_a_triggered_kind_appears_in_the_source(notification_type: NotificationType) -> None:
    # Python source only. Searching everything once matched compiled .pyc
    # files, which contain every name in vocabulary.py, so this passed for any
    # kind wherever bytecode existed and failed on a clean checkout. Code
    # raises a kind by its member name as often as by its value.
    found = subprocess.run(
        [
            "grep",
            "-rlE",
            "--include=*.py",
            f"{notification_type.value}|NotificationType\\.{notification_type.name}\\b",
            "src/nevo/",
        ],
        capture_output=True,
        text=True,
    ).stdout
    callers = [
        line
        for line in found.splitlines()
        if "vocabulary.py" not in line and "dispatch.py" not in line
    ]

    assert callers, f"{notification_type.value} is claimed as triggered and is not raised"
