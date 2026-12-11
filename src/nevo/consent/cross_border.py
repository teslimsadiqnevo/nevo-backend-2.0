"""The cross-border transfer request: its own question, after data processing (S65).

Lydia, 10 Dec: no longer held. Everything's place is known (the app in
Dublin, the database in Frankfurt, lesson files in London), it goes as its
own request, separate from data processing, and withdrawing it does not stop
the child's access, because the product works without it.

What sends it: a parent who agrees to data processing is sent the
cross-border request straight after, to the same contact, as its own link.
A school can still send it by hand (S61's resend takes a consentType).

The email needs its own words. The data-processing email says the child's
learning "begins as soon as you give permission", which is untrue here: by
now it has begun, and this answer does not change that. The wording below is
a DRAFT for Lydia; the automatic send stays off until she gives hers
(REQUEST_ON). A school's manual resend uses these words too, which is more
truthful than the data-processing email it used to send.
"""

from __future__ import annotations

#: The automatic send after data processing. Off until Lydia gives the email's
#: words (asked 11 Dec); True turns it on.
REQUEST_ON = False

SUBJECT = "One more question about your child's Nevo account"
HEADING = "Where your child's work is kept"
CTA = "Review and respond"


def paragraphs(child_name: str | None) -> list[str]:
    opening = child_name or "Your child"
    later = child_name or "your child"
    return [
        f"Thank you for your answer. {opening} can now use Nevo.",
        "We have one more question, asked separately. Nevo keeps your child's work "
        "outside Nigeria: the app runs in Ireland, its records are stored in Germany, "
        "and lesson files are kept in the United Kingdom. We need to know whether you "
        "agree to that.",
        f"Saying no does not stop {later} using Nevo.",
    ]


def footnote(expiry: str) -> str:
    return f"{expiry}If you did not expect this, you can ignore this message."


def text(consent_url: str, child_name: str | None, expiry: str) -> str:
    return (
        "\n\n".join([*paragraphs(child_name), f"Review and respond here: {consent_url}"])
        + "\n\n"
        + footnote(expiry)
    )
