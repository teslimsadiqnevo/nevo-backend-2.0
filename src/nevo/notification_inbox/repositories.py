from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.db.models.frontend_support import Notification
from nevo.db.models.product import NotificationPreference
from nevo.domain.accounts.vocabulary import NotificationCategory
from nevo.domain.notification_inbox.entities import NotificationPreferenceRecord
from nevo.notification_inbox.errors import NotificationNotFoundError


class SqlAlchemyNotificationInboxRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def unread_exists(self, user_id: UUID) -> bool:
        async with self._sessions() as session:
            exists = await session.scalar(
                select(Notification.id)
                .where(
                    Notification.recipient_id == user_id,
                    Notification.read.is_(False),
                    Notification.archived_at.is_(None),
                )
                .limit(1)
            )
            return exists is not None

    async def mark_all_read(self, user_id: UUID) -> None:
        async with self._sessions.begin() as session:
            records = (
                await session.scalars(
                    select(Notification).where(
                        Notification.recipient_id == user_id,
                        Notification.read.is_(False),
                    )
                )
            ).all()
            for record in records:
                record.read = True

    async def archive(self, user_id: UUID, notification_id: UUID) -> None:
        async with self._sessions.begin() as session:
            record = await session.get(Notification, notification_id)
            if record is None or record.recipient_id != user_id:
                raise NotificationNotFoundError()
            record.archived_at = datetime.now(UTC)

    async def restore(self, user_id: UUID, notification_id: UUID) -> None:
        async with self._sessions.begin() as session:
            result = await session.execute(
                update(Notification)
                .where(
                    Notification.id == notification_id,
                    Notification.recipient_id == user_id,
                )
                .values(archived_at=None)
            )
            # CursorResult carries rowcount; the Result the stubs promise does not.
            if result.rowcount == 0:  # type: ignore[attr-defined]
                raise NotificationNotFoundError()

    async def preferences(self, user_id: UUID) -> list[NotificationPreferenceRecord]:
        async with self._sessions() as session:
            records = (
                await session.scalars(
                    select(NotificationPreference).where(
                        NotificationPreference.user_id == user_id
                    )
                )
            ).all()
            return [
                NotificationPreferenceRecord(
                    category=item.category, in_app=item.in_app, email=item.email
                )
                for item in records
            ]

    async def save_preferences(
        self, user_id: UUID, items: dict[NotificationCategory, tuple[bool, bool]]
    ) -> None:
        async with self._sessions.begin() as session:
            existing = {
                record.category: record
                for record in (
                    await session.scalars(
                        select(NotificationPreference).where(
                            NotificationPreference.user_id == user_id
                        )
                    )
                ).all()
            }
            for category, (in_app, email) in items.items():
                record = existing.get(category.value)
                if record is None:
                    record = NotificationPreference(user_id=user_id, category=category.value)
                    session.add(record)
                    existing[category.value] = record
                record.in_app = in_app
                record.email = email
