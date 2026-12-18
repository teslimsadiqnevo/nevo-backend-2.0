from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.db.models.account import Class, School
from nevo.db.models.billing import BillingContact
from nevo.db.models.sso import SchoolSsoConfiguration
from nevo.domain.schools.entities import SchoolClassSummary, SchoolLookup


def _lookup(
    school: School,
    classes: list[Class],
    *,
    sso_provider: str | None = None,
    place: str | None = None,
) -> SchoolLookup:
    return SchoolLookup(
        school_id=school.id,
        school_name=school.name,
        slug=school.school_url_slug,
        auth_method=school.auth_method,
        classes=[
            SchoolClassSummary(id=item.id, name=item.name, year_group=item.year_group)
            for item in classes
        ],
        sso_provider=sso_provider,
        place=place,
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
            provider = await session.scalar(
                select(SchoolSsoConfiguration.provider).where(
                    SchoolSsoConfiguration.school_id == school.id,
                    SchoolSsoConfiguration.enabled.is_(True),
                )
            )
            contact = await session.scalar(
                select(BillingContact).where(BillingContact.school_id == school.id)
            )
            place = (
                ", ".join(part for part in (contact.city, contact.region) if part)
                if contact is not None
                else None
            )
            return _lookup(
                school,
                classes,
                sso_provider=getattr(provider, "value", provider),
                place=place or None,
            )
