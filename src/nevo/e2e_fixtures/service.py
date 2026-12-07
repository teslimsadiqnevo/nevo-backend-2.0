from typing import Protocol
from uuid import UUID

from nevo.domain.e2e_fixtures.entities import E2eFixtureSnapshot


class E2eFixturesRepository(Protocol):
    async def write_fixtures(self, *, school_id: UUID, reset: bool) -> E2eFixtureSnapshot: ...


class E2eFixturesService:
    def __init__(self, *, repository: E2eFixturesRepository) -> None:
        self._repository = repository

    async def write_fixtures(self, *, school_id: UUID, reset: bool) -> E2eFixtureSnapshot:
        return await self._repository.write_fixtures(school_id=school_id, reset=reset)
