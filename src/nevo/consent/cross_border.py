"""The cross-border transfer request: its own question, after data processing (S65).

Lydia, 10 Dec: no longer held. It goes as its own request, separate from data
processing, and withdrawing it does not stop the child's access, because the
product works without it.

What sends it: a parent who agrees to data processing is sent the
cross-border request straight after, to the same contact, as its own link.
A school can still send it by hand (S61's resend takes a consentType).

The email needs its own words. The data-processing email says the child's
learning "begins as soon as you give permission", which is untrue here: by
now it has begun, and this answer does not change that.

WHERE is Lydia's, word for word (26 Dec; section 1.1 of document 07). It stays
true when a provider moves because the provider page carries the detail, so
never name a shorter list of countries here. The link to that page goes beneath
it, as she asked. The automatic send waits for her answer to L241, what a no
should change.
"""

from __future__ import annotations

#: The automatic send after data processing. Off until L241 is answered.
REQUEST_ON = False

SUBJECT = "One more question about your child's Nevo account"
HEADING = "Where your child's work is kept"
CTA = "Review and respond"
WHERE = (
    "Nevo is run from Nigeria, but the computers that do the work sit outside Nigeria. "
    "The main places are Ireland, Germany, the United Kingdom, the Netherlands and the "
    "United States. Some of the companies that help us run Nevo can carry out their part "
    "of the work in any country they operate in, so we keep a provider page that lists "
    "every one of them and where each operates, and we update it whenever something "
    "moves. I agree to my child's information being handled in this way."
)


def paragraphs(child_name: str | None, providers_url: str) -> list[str]:
    opening = child_name or "Your child"
    later = child_name or "your child"
    return [
        f"Thank you for your answer. {opening} can now use Nevo.",
        "We have one more question, asked separately. We need to know whether you agree to this:",
        WHERE,
        f"Our provider page: {providers_url}",
        f"Saying no does not stop {later} using Nevo.",
    ]


def footnote(expiry: str) -> str:
    return f"{expiry}If you did not expect this, you can ignore this message."


def text(consent_url: str, child_name: str | None, expiry: str, providers_url: str) -> str:
    return (
        "\n\n".join(
            [
                *paragraphs(child_name, providers_url),
                f"Review and respond here: {consent_url}",
            ]
        )
        + "\n\n"
        + footnote(expiry)
    )
