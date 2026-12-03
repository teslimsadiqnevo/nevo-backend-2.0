from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.pin_reset.repositories import SqlAlchemyPinResetRepository
from nevo.pin_reset.service import PinResetService


def build_pin_reset_service(sessions: async_sessionmaker[AsyncSession]) -> PinResetService:
    return PinResetService(repository=SqlAlchemyPinResetRepository(sessions))
