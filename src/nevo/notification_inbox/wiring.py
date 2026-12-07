from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.notification_inbox.repositories import SqlAlchemyNotificationInboxRepository
from nevo.notification_inbox.service import NotificationInboxService


def build_notification_inbox_service(
    sessions: async_sessionmaker[AsyncSession],
) -> NotificationInboxService:
    return NotificationInboxService(
        repository=SqlAlchemyNotificationInboxRepository(sessions)
    )
