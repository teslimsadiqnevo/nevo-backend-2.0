"""IEP export composition: who wrote each part of the document.

Moved out of `nevo.api.learning_support_records` verbatim (logic unchanged).
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.api.product_common import can_access_student
from nevo.db.models.account import User
from nevo.db.models.export import IepExport
from nevo.db.models.learning_support import ExportAnnotation


class ExportAlreadyFinal(Exception):
    pass


async def student_for_record(session: AsyncSession, actor: User, student_id: UUID) -> User:
    if not await can_access_student(session, actor, student_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Student not found")
    student = await session.get(User, student_id)
    if student is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Student not found")
    return student


async def export_for_actor(session: AsyncSession, actor: User, export_id: UUID) -> IepExport:
    export = await session.get(IepExport, export_id)
    if export is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Export not found")
    await student_for_record(session, actor, export.student_id)
    return export


async def add_annotation(
    session: AsyncSession, actor: User, export_id: UUID, body: str
) -> ExportAnnotation:
    """A member of staff adds their own note to a child's document.

    The author and the timestamp are stamped here rather than accepted from
    the client: a note on a child's record that says whatever the caller
    claimed about who wrote it is not a record of anything.
    """

    export = await export_for_actor(session, actor, export_id)
    if export.status.value == "final":
        raise ExportAlreadyFinal()
    row = ExportAnnotation(
        export_id=export_id,
        student_id=export.student_id,
        author_user_id=actor.id,
        author_name=" ".join(part for part in (actor.first_name, actor.last_name) if part),
        author_role=actor.role.value,
        body=body.strip(),
        created_at=datetime.now(UTC),
    )
    session.add(row)
    await session.commit()
    return row


async def composition_annotations(
    session: AsyncSession, export_id: UUID
) -> list[ExportAnnotation]:
    rows = await session.scalars(
        select(ExportAnnotation)
        .where(ExportAnnotation.export_id == export_id)
        .order_by(ExportAnnotation.created_at)
    )
    return list(rows)
