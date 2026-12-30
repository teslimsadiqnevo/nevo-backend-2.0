from datetime import datetime
from uuid import UUID

from sqlalchemy import ScalarSelect, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.db.models.account import Class, User
from nevo.db.models.auth import AuthSession
from nevo.db.models.permission import LearningSupportGrant
from nevo.db.models.subject import SchoolSubject, TeacherSubject
from nevo.db.models.teacher_assignment import TeacherClassAssignment
from nevo.domain.accounts.vocabulary import UserRole, UserStatus
from nevo.domain.teacher_directory.entities import (
    LearningSupportMetadata,
    TeacherDetail,
    TeacherSummary,
)
from nevo.subjects.resolution import display_names


def _teacher_name(user: User) -> str:
    return " ".join(part for part in (user.first_name, user.last_name) if part) or "Nevo user"


async def _learning_support_metadata(
    session: AsyncSession,
    user_ids: list[UUID],
) -> dict[UUID, LearningSupportMetadata]:
    if not user_ids:
        return {}
    grants = list(
        await session.scalars(
            select(LearningSupportGrant)
            .join(User, User.id == LearningSupportGrant.holder_user_id)
            .where(
                LearningSupportGrant.holder_user_id.in_(user_ids),
                LearningSupportGrant.revoked_at.is_(None),
                User.status == UserStatus.ACTIVE,
                User.role.in_((UserRole.TEACHER, UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN)),
            )
        )
    )
    result: dict[UUID, LearningSupportMetadata] = {}
    for grant in grants:
        granter = await session.get(User, grant.granted_by_user_id)
        result[grant.holder_user_id] = LearningSupportMetadata(
            granted_at=grant.granted_at,
            granted_by_user_id=grant.granted_by_user_id,
            granted_by_name=_teacher_name(granter) if granter else None,
        )
    return result


async def _subject_names_by_teacher(
    session: AsyncSession, teacher_ids: list[UUID]
) -> dict[UUID, list[str]]:
    """Each teacher's subjects for the whole page: one query, then one name lookup.

    The same source and the same display names as the teacher detail, so the
    list and the detail never disagree. S7.
    """
    if not teacher_ids:
        return {}
    rows = (
        await session.execute(
            select(TeacherSubject.teacher_id, SchoolSubject.id, SchoolSubject.name)
            .join(SchoolSubject, SchoolSubject.id == TeacherSubject.school_subject_id)
            .where(TeacherSubject.teacher_id.in_(teacher_ids))
            .order_by(SchoolSubject.name)
        )
    ).all()
    names = await display_names(session, list({subject_id for _, subject_id, _ in rows}))
    grouped: dict[UUID, list[str]] = {}
    for teacher_id, subject_id, name in rows:
        grouped.setdefault(teacher_id, []).append(names.get(subject_id, name))
    return grouped


async def _class_names_by_teacher(
    session: AsyncSession, teacher_ids: list[UUID]
) -> dict[UUID, list[str]]:
    """Which classes each teacher holds, in one query for the whole page.

    The count beside it comes from the same assignments, so the two agree by
    construction - including the removed_at filter, without which a teacher
    taken off a class would still be shown teaching it. T14.
    """
    if not teacher_ids:
        return {}
    rows = (
        await session.execute(
            select(TeacherClassAssignment.teacher_id, Class.name)
            .join(Class, Class.id == TeacherClassAssignment.class_id)
            .where(
                TeacherClassAssignment.teacher_id.in_(teacher_ids),
                TeacherClassAssignment.removed_at.is_(None),
                Class.archived_at.is_(None),
            )
            .distinct()
        )
    ).all()
    found: dict[UUID, set[str]] = {}
    for teacher_id, name in rows:
        if name:
            found.setdefault(teacher_id, set()).add(name)
    return {teacher_id: sorted(names) for teacher_id, names in found.items()}


class SqlAlchemyTeacherDirectoryRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def list_teachers(
        self,
        school_id: UUID,
        *,
        search: str | None,
    ) -> list[TeacherSummary]:
        async with self._sessions() as session:
            # Each counted on its own. Joined, every session a teacher has had
            # was multiplied by every class they hold and then sorted: 5.7 s on
            # the live database (S210).
            classes: ScalarSelect[int] = (
                select(func.count(func.distinct(TeacherClassAssignment.class_id)))
                .where(
                    TeacherClassAssignment.teacher_id == User.id,
                    TeacherClassAssignment.removed_at.is_(None),
                )
                .scalar_subquery()
            )
            last_active: ScalarSelect[datetime | None] = (
                select(func.max(AuthSession.last_seen_at))
                .where(AuthSession.user_id == User.id)
                .scalar_subquery()
            )
            query = select(User, classes, last_active).where(
                User.school_id == school_id,
                User.role == UserRole.TEACHER,
                # One whose account was cleared has no name left to list.
                User.anonymised_at.is_(None),
            )
            if search:
                value = f"%{search.casefold()}%"
                query = query.where(
                    func.lower(func.concat(User.first_name, " ", User.last_name)).like(value)
                )
            teachers = (await session.execute(query.order_by(User.first_name))).all()
            teacher_ids = [item.id for item, _, _ in teachers]
            support = await _learning_support_metadata(session, teacher_ids)
            teaches = await _class_names_by_teacher(session, teacher_ids)
            subjects = await _subject_names_by_teacher(session, teacher_ids)
            return [
                TeacherSummary(
                    id=item.id,
                    first_name=item.first_name,
                    last_name=item.last_name,
                    email=item.email,
                    status=item.status.value,
                    class_count=class_count,
                    teaches=teaches.get(item.id, []),
                    subjects=subjects.get(item.id, []),
                    last_active_at=last_active_at,
                    learning_support=support.get(item.id),
                )
                for item, class_count, last_active_at in teachers
            ]

    async def get_teacher(self, school_id: UUID, teacher_id: UUID) -> TeacherDetail | None:
        async with self._sessions() as session:
            teacher = await session.get(User, teacher_id)
            if (
                teacher is None
                or teacher.school_id != school_id
                or teacher.role is not UserRole.TEACHER
            ):
                return None
            assignments = (
                await session.scalars(
                    select(TeacherClassAssignment).where(
                        TeacherClassAssignment.teacher_id == teacher.id,
                        TeacherClassAssignment.removed_at.is_(None),
                    )
                )
            ).all()
            subject_rows = list(
                await session.scalars(
                    select(SchoolSubject)
                    .join(TeacherSubject, TeacherSubject.school_subject_id == SchoolSubject.id)
                    .where(TeacherSubject.teacher_id == teacher.id)
                    .order_by(SchoolSubject.name)
                )
            )
            subject_names = await display_names(session, [item.id for item in subject_rows])
            last_active_at = await session.scalar(
                select(func.max(AuthSession.last_seen_at)).where(AuthSession.user_id == teacher.id)
            )
            support = await _learning_support_metadata(session, [teacher.id])
            return TeacherDetail(
                id=teacher.id,
                first_name=teacher.first_name,
                last_name=teacher.last_name,
                email=teacher.email,
                status=teacher.status.value,
                class_ids=[item.class_id for item in assignments],
                class_count=len({item.class_id for item in assignments}),
                last_active_at=last_active_at,
                subjects=[subject_names.get(item.id, item.name) for item in subject_rows],
                learning_support=support.get(teacher.id),
            )

    async def restore_teacher(self, school_id: UUID, teacher_id: UUID) -> bool:
        async with self._sessions.begin() as session:
            teacher = await session.get(User, teacher_id)
            if (
                teacher is None
                or teacher.school_id != school_id
                or teacher.role is not UserRole.TEACHER
                # Cleared thirty days after they left: they are invited afresh.
                or teacher.anonymised_at is not None
            ):
                return False
            teacher.status = UserStatus.ACTIVE
            teacher.deactivated_at = None
            return True
