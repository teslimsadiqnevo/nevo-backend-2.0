from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.personal_settings.repositories import SqlAlchemyPersonalSettingsRepository
from nevo.personal_settings.service import PersonalSettingsService


def build_personal_settings_service(
    sessions: async_sessionmaker[AsyncSession],
) -> PersonalSettingsService:
    return PersonalSettingsService(repository=SqlAlchemyPersonalSettingsRepository(sessions))
