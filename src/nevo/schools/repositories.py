from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.db.models.account import Class, School
from nevo.domain.schools.entities import SchoolClassSummary, SchoolLookup


def _lookup(school: School, classes: list[Class]) -> SchoolLookup:
    return SchoolLookup(
        school_id=school.id,
        school_name=school.name,
        slug=school.school_url_slug,
        auth_method=school.auth_method,
        classes=[
            SchoolClassSummary(id=item.id, name=item.name, year_group=item.year_group)
            for item in classes
        ],
    )


class SqlAlchemySchoolLookupRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def _classes_for(self, session: AsyncSession, school_id: object) -> list[Class]:
        return list(
            await session.scalars(
                select(Class)
                .where(Class.school_id == school_id, Class.archived_at.is_(None))
                .order_by(Class.name)
            )
        )

    async def by_school_code(self, school_code: str) -> SchoolLookup | None:
        async with self._sessions() as session:
            school = await session.scalar(
                select(School).where(func.lower(School.school_code) == school_code.casefold())
            )
            if school is None:
                return None
            classes = await self._classes_for(session, school.id)
            return _lookup(school, classes)

    async def by_slug(self, slug: str) -> SchoolLookup | None:
        async with self._sessions() as session:
            school = await session.scalar(
                select(School).where(func.lower(School.school_url_slug) == slug.casefold())
            )
            if school is None:
                return None
            classes = await self._classes_for(session, school.id)
            return _lookup(school, classes)
