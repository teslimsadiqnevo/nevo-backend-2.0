from nevo.domain.schools.entities import SchoolLookup
from nevo.schools.ports import SchoolLookupRepository


class SchoolLookupService:
    def __init__(self, *, repository: SchoolLookupRepository) -> None:
        self._repository = repository

    async def by_school_code(self, school_code: str) -> SchoolLookup | None:
        return await self._repository.by_school_code(school_code)

    async def by_slug(self, slug: str) -> SchoolLookup | None:
        return await self._repository.by_slug(slug)
