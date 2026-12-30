"""S193, S194, S191: which version of Nevo's words is current, and when."""

import re
from datetime import date

from nevo.compliance.documents import (
    LEARNER_TERMS,
    PRIVACY_POLICY,
    Edition,
    LegalDocument,
    consent_version,
)
from nevo.compliance.subprocessors import SUBPROCESSORS
from nevo.consent.cross_border import WHERE
from nevo.consent.written import consent_form_lines, render_consent_form
from nevo.domain.accounts.vocabulary import ConsentType

DATA = ConsentType.DATA_PROCESSING
BORDER = ConsentType.CROSS_BORDER_TRANSFER


def test_the_new_documents_are_stored_from_the_first_of_january() -> None:
    assert LEARNER_TERMS.version(date(2026, 12, 31)) == "2026-09-v1"
    assert PRIVACY_POLICY.version(date(2027, 1, 1)) == "1.0"
    assert consent_version(DATA, date(2026, 12, 31)) == "2026-09-v1"


def test_the_consent_outside_nigeria_has_a_version_of_its_own() -> None:
    assert consent_version(BORDER, date(2026, 12, 26)) == "2026-09-v1"
    assert consent_version(BORDER, date(2026, 12, 27)) == "1.0"


def test_correcting_one_document_leaves_the_day_before_as_it_was() -> None:
    corrected = LegalDocument(
        "learner_terms",
        "Terms of Use",
        (*LEARNER_TERMS.editions, Edition("1.1", date(2027, 1, 5))),
    )
    assert corrected.version(date(2027, 1, 4)) == "1.0"
    assert corrected.version(date(2027, 1, 5)) == "1.1"
    assert LEARNER_TERMS.version(date(2027, 1, 5)) == "1.0"


def test_the_paper_form_carries_lydias_words_and_names_no_company() -> None:
    text = " ".join(" ".join(consent_form_lines(school_name="Sunrise Academy")).split())
    assert WHERE in text
    assert not any(name in text for name in ("Anthropic", "OpenAI", "YarnGPT"))


def test_the_whole_form_is_on_the_page() -> None:
    heights = [
        float(y)
        for y in re.findall(rb"1 0 0 1 72 ([\d.-]+) Tm", render_consent_form(school_name="S"))
    ]
    assert len(heights) > 30
    assert 30 <= min(heights) and max(heights) <= 780


def test_every_provider_has_a_heading_and_a_day() -> None:
    own_tools = {row.name for row in SUBPROCESSORS if row.applies == "when_connected"}
    assert own_tools == {row.name for row in SUBPROCESSORS if row.group == "school_connected"}
    openai = next(row for row in SUBPROCESSORS if row.name == "OpenAI")
    assert openai.region == "Any country it operates in"
