"""Consent on paper, recorded as the parent's.

A school with four hundred children will not get four hundred email replies.
The paper route exists so those children can learn - and the record it writes
has to identify the parent, which the school-confirmation route never did.
"""

from __future__ import annotations

import pytest

from nevo.compliance.documents import PRIVACY_POLICY
from nevo.consent.written import consent_form_lines, render_consent_form
from nevo.db.models.account import ConsentRecord
from nevo.main import app


@pytest.fixture(scope="module")
def spec() -> dict:
    return app.openapi()


def test_the_record_can_say_who_signed_and_what_they_were_shown() -> None:
    columns = {column.name for column in ConsentRecord.__table__.columns}

    # The definition of a consent record: identity, relationship, date,
    # method, and the version of the notice. The last was the easy one to miss.
    assert {
        "parent_name_on_form",
        "parent_relationship",
        "signed_on",
        "notice_version",
        "confirmed_via",
    } <= columns


def test_who_uploaded_the_form_is_kept_apart_from_who_consented() -> None:
    columns = {column.name for column in ConsentRecord.__table__.columns}

    assert {"uploaded_by_user_id", "uploaded_at", "evidence_storage_path"} <= columns


def test_the_database_refuses_written_consent_that_names_nobody() -> None:
    constraints = {constraint.name for constraint in ConsentRecord.__table__.constraints}

    assert "ck_consent_records_written_consent_identifies_the_parent" in constraints


def test_the_form_is_one_permission_that_covers_handling_outside_nigeria() -> None:
    lines = consent_form_lines(school_name="Sunrise Academy")
    text = "\n".join(lines)

    # A school's own generic slip does not mention processing outside Nigeria,
    # which is the reason Nevo supplies the form at all.
    assert "This is one permission." in text
    assert text.count("Signed:") == 1
    # What a no means, before the signature.
    assert text.index("your child cannot use") < text.index("Signed:")
    assert "outside" in text
    # Lydia's words, never a shorter list of companies (S194).
    assert "provider page" in text and "Anthropic" not in text


def test_the_form_names_the_notice_version_a_parent_signed_against() -> None:
    assert PRIVACY_POLICY.version() in "\n".join(consent_form_lines(school_name="Sunrise Academy"))


def test_the_form_says_withdrawal_is_no_harder_than_consenting() -> None:
    text = "\n".join(consent_form_lines(school_name="Sunrise Academy"))

    assert "withdraw" in text


def test_the_form_is_a_pdf_a_school_can_print() -> None:
    assert render_consent_form(school_name="Sunrise Academy").startswith(b"%PDF")


def test_a_school_can_download_the_form_and_upload_a_signed_one(spec: dict) -> None:
    assert "get" in spec["paths"]["/api/v1/consents/form"]
    assert "post" in spec["paths"]["/api/v1/students/{student_id}/consents/written"]


def test_the_response_says_whether_the_parent_was_told(spec: dict) -> None:
    fields = spec["components"]["schemas"]["WrittenConsentResponse"]["properties"]

    # A parent who signed on paper and is never told has no route to withdraw.
    assert "parentNotified" in fields
    assert {"parentName", "parentRelationship", "signedOn", "noticeVersion"} <= set(fields)


def test_the_form_makes_no_learning_styles_claim() -> None:
    # L125, 2 Dec: the learning-styles line came off the child's side on
    # 17 Oct and must not survive in the legal text. Lydia's words replace it.
    from nevo.consent.written import consent_form_lines

    text = " ".join(consent_form_lines(school_name="Brightwater Academy"))
    assert "learns best" not in text
    assert (
        "Nevo changes how a lesson is taught as your child works through it, based on "
        "what they answer and how they go about it."
    ) in text
