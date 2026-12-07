"""S45 and S24: the weekly notice and safeguarding each have a switch of their own.

The teachers' weekly notice was filed under attention, so the settings
screen's "Weekly summary" switch (L109) governed nothing and muting
attention silenced it. A new safeguarding entry was filed under attention
too, so it shared a switch with modality shifts.
"""

from __future__ import annotations

import uuid

from nevo.notification_inbox.service import _known_category
from nevo.db.models.frontend_support import Notification, _category_follows_type
from nevo.domain.accounts.vocabulary import (
    NotificationCategory,
    NotificationType,
    notification_category,
)


def _stored(notification_type: str) -> str:
    record = Notification(
        recipient_id=uuid.uuid4(),
        recipient_role="teacher",
        type=notification_type,
        title="t",
        description="d",
    )
    _category_follows_type(None, None, record)
    return record.category


def test_the_weekly_notice_has_its_own_category() -> None:
    assert notification_category(NotificationType.ATTENTION_SUMMARY) == (
        NotificationCategory.WEEKLY_SUMMARY
    )
    assert NotificationCategory.WEEKLY_SUMMARY.value == "weekly_summary"
    assert _stored("attention_summary") == "weekly_summary"


def test_safeguarding_has_its_own_category() -> None:
    assert notification_category(NotificationType.SAFEGUARDING_FLAG) == (
        NotificationCategory.SAFEGUARDING
    )
    assert NotificationCategory.SAFEGUARDING.value == "safeguarding"
    assert _stored("safeguarding_flag") == "safeguarding"


def test_both_switches_can_be_saved() -> None:
    assert _known_category("weekly_summary") is NotificationCategory.WEEKLY_SUMMARY
    assert _known_category("safeguarding") is NotificationCategory.SAFEGUARDING


def test_the_other_attention_kinds_stay_under_attention() -> None:
    for kind in (NotificationType.MODALITY_SHIFT, NotificationType.CONCEPT_SUPPORT_NEEDED):
        assert notification_category(kind) == NotificationCategory.ATTENTION
