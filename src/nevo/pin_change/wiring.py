from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.auth.config import AuthSettings
from nevo.auth.wiring import build_credential_hasher
from nevo.pin_change.repositories import SqlAlchemyPinChangeRepository
from nevo.pin_change.service import PinChangeService


def build_pin_change_service(sessions: async_sessionmaker[AsyncSession]) -> PinChangeService:
    hasher = build_credential_hasher(AuthSettings())  # type: ignore[call-arg]
    return PinChangeService(
        repository=SqlAlchemyPinChangeRepository(sessions, hasher=hasher)
    )
