from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.e2e_fixtures.repositories import SqlAlchemyE2eFixturesRepository
from nevo.e2e_fixtures.service import E2eFixturesService


def build_e2e_fixtures_service(
    sessions: async_sessionmaker[AsyncSession],
) -> E2eFixturesService:
    return E2eFixturesService(repository=SqlAlchemyE2eFixturesRepository(sessions))
