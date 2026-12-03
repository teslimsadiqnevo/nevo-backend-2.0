from typing import Protocol

from nevo.domain.schools.entities import SchoolLookup


class SchoolLookupRepository(Protocol):
    async def by_school_code(self, school_code: str) -> SchoolLookup | None: ...

    async def by_slug(self, slug: str) -> SchoolLookup | None: ...
