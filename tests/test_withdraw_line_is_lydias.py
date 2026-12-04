"""Lydia, 4 Dec: the receipt's withdraw line, word for word.

The permanent route comes first and the link second, so a parent skimming it
never reads the link's thirty days as a limit on the right to withdraw.
"""

from nevo.consent.service import PARENT_CONSENT_LIFETIME
from nevo.consent.withdraw_links import WITHDRAW_LINK_LIFETIME
from nevo.consent.worker import receipt_html, receipt_message

URL = "https://app.nevolearning.com/parent/withdraw/abc"
LINE = (
    "You can withdraw this consent at any time from your Nevo parent account, "
    "or from this link for the next 30 days: " + URL
)


def test_the_receipt_says_it_in_lydias_words() -> None:
    assert LINE in receipt_message(withdraw_url=URL)
    assert "within 7 days" not in receipt_message(withdraw_url=URL)
    assert URL in receipt_html(withdraw_url=URL)


def test_the_link_lives_as_long_as_the_consent_link() -> None:
    assert WITHDRAW_LINK_LIFETIME == PARENT_CONSENT_LIFETIME
    assert WITHDRAW_LINK_LIFETIME.days == 30
