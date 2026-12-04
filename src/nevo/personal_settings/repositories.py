from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.db.models.account import User
from nevo.domain.personal_settings.entities import PersonalSettingsSnapshot


class SqlAlchemyPersonalSettingsRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def snapshot(self, user_id: UUID) -> PersonalSettingsSnapshot:
        async with self._sessions() as session:
            user = await session.get(User, user_id)
            return PersonalSettingsSnapshot(
                user_id=user_id,
                preferences=dict(user.preferences),
                avatar_tone=user.avatar_tone,
            )

    async def save(
        self, user_id: UUID, *, preferences: dict[str, object], avatar_tone: str | None
    ) -> PersonalSettingsSnapshot:
        async with self._sessions.begin() as session:
            user = await session.get(User, user_id)
            user.preferences = preferences
            user.avatar_tone = avatar_tone
            return PersonalSettingsSnapshot(
                user_id=user_id,
                preferences=dict(user.preferences),
                avatar_tone=user.avatar_tone,
            )
