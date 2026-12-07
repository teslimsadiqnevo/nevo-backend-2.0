from typing import Protocol
from uuid import UUID

from nevo.domain.accounts.vocabulary import NotificationCategory
from nevo.domain.notification_inbox.entities import NotificationPreferenceRecord


class NotificationInboxRepository(Protocol):
    async def unread_exists(self, user_id: UUID) -> bool: ...

    async def mark_all_read(self, user_id: UUID) -> None: ...

    async def archive(self, user_id: UUID, notification_id: UUID) -> None: ...

    async def restore(self, user_id: UUID, notification_id: UUID) -> None: ...

    async def preferences(self, user_id: UUID) -> list[NotificationPreferenceRecord]: ...

    async def save_preferences(
        self, user_id: UUID, items: dict[NotificationCategory, tuple[bool, bool]]
    ) -> None: ...
