"""S58: a date-of-birth check says who resolved it, parent or school."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime

from nevo.api.age_checks import AgeCheckResponse, _view
from nevo.db.models.consent_assurance import AgeCheck
from nevo.domain.consent.vocabulary import AgeCheckState

NOW = datetime(2026, 12, 1, tzinfo=UTC)


def _check(state: AgeCheckState, **fields: object) -> AgeCheck:
    check = AgeCheck(
        id=uuid.uuid4(),
        student_id=uuid.uuid4(),
        school_id=uuid.uuid4(),
        state=state,
        school_date_of_birth=date(2016, 3, 1),
        parent_date_of_birth=date(2016, 3, 2),
        enrolled_age_band=None,
        hold_reasons=[],
    )
    for name in (
        "resolved_at",
        "resolved_by_user_id",
        "parent_reconfirmed_by",
        "school_rechecked_by",
        "school_notified_at",
        "school_rechecked_at",
        "parent_reconfirmed_at",
        "parent_notified_at",
        "band_checked_on",
        "agreed_date_of_birth",
    ):
        setattr(check, name, fields.get(name))
    return check


def test_a_parent_reconfirmation_is_resolved_by_the_parent() -> None:
    parent, admin = uuid.uuid4(), uuid.uuid4()
    check = _check(
        AgeCheckState.RESOLVED,
        resolved_at=NOW,
        resolved_by_user_id=parent,
        parent_reconfirmed_by=parent,
        school_rechecked_by=admin,
    )
    assert _view(check, None).resolved_by == "parent"


def test_a_resolution_by_school_staff_says_school() -> None:
    admin = uuid.uuid4()
    check = _check(
        AgeCheckState.RESOLVED,
        resolved_at=NOW,
        resolved_by_user_id=admin,
        parent_reconfirmed_by=uuid.uuid4(),
        school_rechecked_by=admin,
    )
    assert _view(check, None).resolved_by == "school"


def test_an_unresolved_check_has_no_resolver() -> None:
    assert _view(_check(AgeCheckState.MISMATCH), None).resolved_by is None
    assert _view(_check(AgeCheckState.MATCHED), None).resolved_by is None
    assert "resolvedBy" in AgeCheckResponse.model_json_schema(by_alias=True)["properties"]
