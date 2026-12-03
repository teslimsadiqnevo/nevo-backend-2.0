"""This school's own words, for the example rows in an import template."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.db.models.account import Class
from nevo.db.models.subject import CanonicalSubject, SchoolSubject


async def example_class_names(session: AsyncSession, school_id: UUID | None) -> list[str]:
    """Class names the school already uses, for the example row.

    An example made of the school's own words is understood without
    instructions. An invented one gets copied literally, and then a school has
    a class called JSS 1A that it never taught.
    """

    rows = await session.scalars(
        select(Class.name)
        .where(Class.school_id == school_id, Class.archived_at.is_(None))
        .order_by(Class.name)
        .limit(2)
    )
    return list(rows)


async def example_subjects(session: AsyncSession, school_id: UUID | None) -> list[str]:
    """Subjects already on this school's list, for the same reason."""

    rows = await session.execute(
        select(SchoolSubject.name, CanonicalSubject.display_name)
        .outerjoin(CanonicalSubject, CanonicalSubject.id == SchoolSubject.canonical_subject_id)
        .where(SchoolSubject.school_id == school_id)
        .limit(2)
    )
    names = [canonical or own for own, canonical in rows]
    if names:
        return names
    # A school that has not added any yet gets two from Nevo's list rather than
    # an empty cell, which teaches nothing about the format.
    canonical = await session.scalars(
        select(CanonicalSubject.display_name).order_by(CanonicalSubject.display_name).limit(2)
    )
    return list(canonical)
