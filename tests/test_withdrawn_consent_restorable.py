"""S44: a withdrawn consent says when it can no longer be given back.

canWithdraw / the guardian rule (SCRUM-306) answers "is this yours". It
cannot say "the child's data is being, or has been, deleted", which is what
a parent needs before pressing "give permission again".
"""

from __future__ import annotations

import inspect
from datetime import UTC, datetime

from nevo.api import parent_rights
from nevo.db.models.account import User
from nevo.domain.accounts.vocabulary import ConsentStatus

NOW = datetime(2026, 12, 1, tzinfo=UTC)


def _student(**fields: object) -> User:
    student = User()
    for name in ("retention_due_at", "retention_purged_at", "anonymised_at"):
        setattr(student, name, fields.get(name))
    return student


def test_only_a_withdrawn_consent_with_no_purge_is_restorable() -> None:
    clear = _student()
    assert parent_rights.restorable(ConsentStatus.WITHDRAWN, clear) is True
    # Nothing to give back on a consent that is not withdrawn.
    assert parent_rights.restorable(ConsentStatus.CONFIRMED, clear) is False
    assert parent_rights.restorable(ConsentStatus.PENDING, clear) is False


def test_a_scheduled_or_finished_purge_ends_the_way_back() -> None:
    for fields in (
        {"retention_due_at": NOW},
        {"retention_purged_at": NOW},
        {"anonymised_at": NOW},
    ):
        assert parent_rights.restorable(ConsentStatus.WITHDRAWN, _student(**fields)) is False


def test_the_list_carries_it_and_the_restore_route_enforces_it() -> None:
    assert "restorable" in parent_rights.ConsentHeld.model_fields
    source = inspect.getsource(parent_rights.restore_consent)
    assert "consent_not_restorable" in source
