"""Nevo's legal documents: which version is current, and which one was agreed to.

Lydia's documents take effect on 1 January 2027 as version 1.0 (S192), and each
is numbered on its own from there (S207). What a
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

EFFECTIVE = date(2027, 1, 1)

#: What a consent, or a learner's terms, was stored as before 1 January.
EARLIER_NOTICE = "2026-09-v1"

#: The first day anyone was asked in the words of nevo.consent.cross_border.
#: Changing those words means a new version here, from the day it changes.
CROSS_BORDER_FROM = date(2026, 12, 27)


def today() -> date:
    return datetime.now(UTC).astimezone(LAGOS).date()


@dataclass(frozen=True, slots=True)
class Edition:
    version: str
    #: The day the document itself says it takes effect.
    effective: date
    #: The first day an acceptance is stored as this version, where that is
    #: earlier than the day it takes effect.
    stored_from: date | None = None


@dataclass(frozen=True, slots=True)
class LegalDocument:
    """One document and every version of it, oldest first.

    Each has a number of its own (S207): correcting one adds an Edition to it
    and leaves the others where they are. An edition already in force is never
    edited, because people are on record as having accepted it.
    """

    key: str
    title: str
    editions: tuple[Edition, ...] = (Edition("1.0", EFFECTIVE),)

    def edition(self, on: date | None = None) -> Edition | None:
        """The version in force that day; None before the first."""

        day = on or today()
        held = [item for item in self.editions if day >= (item.stored_from or item.effective)]
        return held[-1] if held else None

    def version(self, on: date | None = None) -> str:
        edition = self.edition(on)
        return edition.version if edition else EARLIER_NOTICE


LEARNER_TERMS = LegalDocument("learner_terms", "Terms of Use")
ACCEPTABLE_USE = LegalDocument("acceptable_use", "Acceptable Use Policy")
SCHOOL_TERMS = LegalDocument("school_terms", "Terms of Service")
PRIVACY_POLICY = LegalDocument("privacy_policy", "Privacy Policy")
CONSENT_STATEMENT = LegalDocument("consent_statement", "Consent statement")
#: "2026-10" was the old draft, which called Nevo the school's processor. A
#: school setting up before 1 January accepts 1.0 for the time after it.
DATA_SHARING = LegalDocument(
    "data_sharing_agreement",
    "Data Sharing Agreement",
    (Edition("1.0", EFFECTIVE, stored_from=date.min),),
)
#: The same statement's words on handling outside Nigeria, numbered apart.
CROSS_BORDER_STATEMENT = LegalDocument(
    CONSENT_STATEMENT.key,
    CONSENT_STATEMENT.title,
    (Edition("1.0", EFFECTIVE, stored_from=CROSS_BORDER_FROM),),
)


def consent_document(consent_type: ConsentType) -> LegalDocument:
    """The words a parent agrees to for this consent."""

    if consent_type is ConsentType.CROSS_BORDER_TRANSFER:
        return CROSS_BORDER_STATEMENT
    return CONSENT_STATEMENT


def consent_version(consent_type: ConsentType, on: date | None = None) -> str:
    return consent_document(consent_type).version(on)
