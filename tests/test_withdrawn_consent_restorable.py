"""S44: a withdrawn consent says when it can no longer be given back.

canWithdraw / the guardian rule (SCRUM-306) answers "is this yours". It
cannot say "the child's data has been deleted", which is what a parent needs
before pressing "give permission again".
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from nevo.api.parent_rights import restorable
from nevo.db.models.account import ConsentRecord, User
from nevo.domain.accounts.vocabulary import ConsentStatus, ConsentType

NOW = datetime(2026, 12, 28, tzinfo=UTC)
WITHDRAWN = NOW - timedelta(days=30)


def _allowed(status: ConsentStatus = ConsentStatus.WITHDRAWN, **fields: object) -> bool:
    # As the database leaves a child whose parent withdrew: stopped, and due
    # for deletion 180 days later, all from the moment of withdrawal.
    child = {
        "purpose_ended_at": WITHDRAWN,
        "deactivated_at": WITHDRAWN,
        "retention_due_at": WITHDRAWN + timedelta(days=180),
        "retention_purged_at": None,
        "anonymised_at": None,
    } | fields
    record = ConsentRecord(
        consent_type=ConsentType.DATA_PROCESSING,
        status=ConsentStatus.WITHDRAWN,
        last_changed_at=WITHDRAWN,
    )
    return restorable(status, User(**child), [record], now=NOW)


def test_a_withdrawal_can_be_given_back_while_its_deletion_is_only_scheduled() -> None:
    assert _allowed() is True


@pytest.mark.parametrize("status", [ConsentStatus.CONFIRMED, ConsentStatus.PENDING])
def test_only_a_withdrawn_consent_is_restorable(status) -> None:
    assert _allowed(status) is False


@pytest.mark.parametrize(
    "fields",
    [
        {"retention_due_at": NOW},
        {"retention_purged_at": NOW},
        {"anonymised_at": NOW},
    ],
)
def test_a_deletion_that_is_due_or_done_ends_the_way_back(fields) -> None:
    assert _allowed(**fields) is False


@pytest.mark.parametrize(
    "fields",
    [
        {"purpose_ended_at": WITHDRAWN - timedelta(days=1)},
        {"deactivated_at": WITHDRAWN + timedelta(days=1)},
    ],
)
def test_a_child_the_school_removed_is_not_brought_back(fields) -> None:
    assert _allowed(**fields) is False
