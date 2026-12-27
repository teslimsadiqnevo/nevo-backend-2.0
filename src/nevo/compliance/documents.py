"""Nevo's legal documents: which version is current, and which one was agreed to.

Lydia's documents take effect on 1 January 2027 as version 1.0 (S192). What a
person accepted is stored with the version that was in force that day, so an
acceptance from before the first of January keeps the older version and can be
told apart from one after it.

Two things do not wait for that day:

- the data sharing agreement, which a school setting up now accepts for the
  time after 1 January (S193);
- the consent to handling outside Nigeria, whose words changed on 27 December
  and which carries a version of its own (S194). Document 07 (2.3): changing
  those words is a new version of the consent, and everyone who agreed to the
  older ones is shown the new ones and asked again.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

from nevo.domain.accounts.vocabulary import ConsentType

LAGOS = ZoneInfo("Africa/Lagos")

VERSION = "1.0"
EFFECTIVE = date(2027, 1, 1)

#: What a consent, or a learner's terms, was stored as before 1 January.
EARLIER_NOTICE = "2026-09-v1"

#: The first day anyone was asked in the words of nevo.consent.cross_border.
#: Changing those words means a new version here, from the day it changes.
CROSS_BORDER_FROM = date(2026, 12, 27)

#: The data sharing agreement a school accepts. "2026-10" was the old draft,
#: which called Nevo the school's processor.
DATA_SHARING_VERSION = VERSION


def today() -> date:
    return datetime.now(UTC).astimezone(LAGOS).date()


def notice_version(on: date | None = None) -> str:
    """The privacy notice, consent statement and learner terms in force that day."""

    return VERSION if (on or today()) >= EFFECTIVE else EARLIER_NOTICE


def consent_version(consent_type: ConsentType, on: date | None = None) -> str:
    """The version of the words a parent agrees to for this consent."""

    if consent_type is ConsentType.CROSS_BORDER_TRANSFER:
        return VERSION if (on or today()) >= CROSS_BORDER_FROM else EARLIER_NOTICE
    return notice_version(on)


@dataclass(frozen=True, slots=True)
class LegalDocument:
    key: str
    title: str


LEARNER_TERMS = LegalDocument("learner_terms", "Terms of Use")
ACCEPTABLE_USE = LegalDocument("acceptable_use", "Acceptable Use Policy")
SCHOOL_TERMS = LegalDocument("school_terms", "Terms of Service")
DATA_SHARING = LegalDocument("data_sharing_agreement", "Data Sharing Agreement")
CONSENT_STATEMENT = LegalDocument("consent_statement", "Consent statement")
