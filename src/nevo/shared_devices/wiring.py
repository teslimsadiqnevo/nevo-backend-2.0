from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.shared_devices.repositories import SqlAlchemySharedDeviceRepository
from nevo.shared_devices.service import SharedDeviceService


def build_shared_device_service(sessions: async_sessionmaker[AsyncSession]) -> SharedDeviceService:
    return SharedDeviceService(repository=SqlAlchemySharedDeviceRepository(sessions))
