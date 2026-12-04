from uuid import UUID

from nevo.domain.accounts.vocabulary import NotificationCategory
from nevo.domain.notification_inbox.entities import (
    NotificationPreferenceRecord,
    NotificationPreferenceUpdate,
)
from nevo.notification_inbox.errors import NotificationNotFoundError
from nevo.notification_inbox.ports import NotificationInboxRepository


def _known_category(value: str) -> NotificationCategory | None:
    try:
        return NotificationCategory(value)
    except ValueError:
        return None


class NotificationInboxService:
    def __init__(self, *, repository: NotificationInboxRepository) -> None:
        self._repository = repository

    async def unread_exists(self, user_id: UUID) -> bool:
        return await self._repository.unread_exists(user_id)

    async def mark_all_read(self, user_id: UUID) -> None:
        await self._repository.mark_all_read(user_id)

    async def archive(self, user_id: UUID, notification_id: UUID) -> None:
        try:
            await self._repository.archive(user_id, notification_id)
        except NotificationNotFoundError:
            raise

    async def restore(self, user_id: UUID, notification_id: UUID) -> None:
        await self._repository.restore(user_id, notification_id)

    async def preferences(self, user_id: UUID) -> list[NotificationPreferenceRecord]:
        return await self._repository.preferences(user_id)

    async def update_preferences(
        self, user_id: UUID, items: list[tuple[str, bool, bool]]
    ) -> tuple[list[NotificationPreferenceRecord], NotificationPreferenceUpdate]:
        """Save preferences, row by row.

        An unknown category is rejected on its own line rather than failing
        the whole request - a settings screen posts every toggle in one
        call, so all-or-nothing meant one unrecognised category discarded
        the user's other, valid changes with nothing saved and nothing to
        show for it.
        """
        valid: dict[NotificationCategory, tuple[bool, bool]] = {}
        saved: list[str] = []
        rejected: list[dict[str, str]] = []
        for category_value, in_app, email in items:
            category = _known_category(category_value)
            if category is None:
                rejected.append({"category": category_value, "reason": "unknown_category"})
                continue
            valid[category] = (in_app, email)
            saved.append(category.value)
        if valid:
            await self._repository.save_preferences(user_id, valid)
        updated = await self._repository.preferences(user_id)
        return updated, NotificationPreferenceUpdate(saved=saved, rejected=rejected)
