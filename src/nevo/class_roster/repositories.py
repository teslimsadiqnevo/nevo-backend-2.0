import secrets
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.db.models.account import Class, School, StudentClassEnrollment, User
from nevo.db.models.content import Lesson
from nevo.db.models.product import LessonProgress
from nevo.db.models.teacher_assignment import TeacherClassAssignment
from nevo.domain.accounts.classes import (
    academic_session,
    normalise_class_name,
    parse_class_name,
    school_academic_session,
)
from nevo.domain.class_roster.entities import (
    BulkClassResult,
    ClassDetail,
    ClassOptions,
    ClassRejection,
    ClassSummary,
    ClassTeacherRef,
    ClassWriteRequest,
    CreatedClass,
    UnfinishedClassCheck,
)
from nevo.subjects.resolution import set_class_subjects, subjects_for_class, subjects_for_classes


def _display_name(user: User) -> str:
    chosen = (user.preferred_name or "").strip()
    if chosen:
        return chosen
    name = " ".join(part for part in (user.first_name, user.last_name) if part)
    return name or user.email or user.login_identifier or "Nevo user"


def _term_label(school: School | None) -> str | None:
    if school is None:
        return None
    from nevo.api.onboarding import _current_term_label

    return _current_term_label(school)


def _class_row(
    payload: ClassWriteRequest,
    *,
    school_id: UUID,
    source: str = "manual",
    default_session: str | None = None,
) -> Class:
    parsed = parse_class_name(payload.name)
    return Class(
        school_id=school_id,
        name=parsed.name,
        year_group=payload.year_group or parsed.year_group,
        section=payload.section or parsed.section,
        academic_session=(
            payload.academic_session
            or default_session
            or academic_session(datetime.now(UTC).date())
        ),
        capacity=payload.capacity,
        class_code=secrets.token_hex(3).upper(),
        source=source,
    )


async def _existing_class_name(
    session: AsyncSession, *, school_id: UUID, row: Class
) -> Class | None:
    return await session.scalar(
        select(Class).where(
            Class.school_id == school_id,
            Class.academic_session == row.academic_session,
            Class.normalised_name == normalise_class_name(row.name),
            Class.archived_at.is_(None),
        )
    )


async def _default_session(session: AsyncSession, school_id: UUID) -> str:
    school = await session.get(School, school_id)
    return school_academic_session(
        school.academic_config if school is not None else None, datetime.now(UTC).date()
    )


async def _student_counts(session: AsyncSession, class_ids: list[UUID]) -> dict[UUID, int]:
    if not class_ids:
        return {}
    rows = await session.execute(
        select(
            StudentClassEnrollment.class_id,
            func.count(StudentClassEnrollment.id),
        )
        .where(StudentClassEnrollment.class_id.in_(class_ids))
        .group_by(StudentClassEnrollment.class_id)
    )
    return {class_id: int(total) for class_id, total in rows}


async def _teachers_by_class(
    session: AsyncSession, class_ids: list[UUID]
) -> dict[UUID, list[ClassTeacherRef]]:
    if not class_ids:
        return {}
    rows = await session.execute(
        select(
            TeacherClassAssignment.class_id,
            User.id,
            User.first_name,
            User.last_name,
            User.role,
        )
        .join(User, User.id == TeacherClassAssignment.teacher_id)
        .where(
            TeacherClassAssignment.class_id.in_(class_ids),
            TeacherClassAssignment.removed_at.is_(None),
        )
        .order_by(User.first_name, User.last_name)
    )
    by_class: dict[UUID, list[ClassTeacherRef]] = {}
    for class_id, teacher_id, first_name, last_name, role in rows:
        holders = by_class.setdefault(class_id, [])
        if any(holder.id == teacher_id for holder in holders):
            continue
        holders.append(
            ClassTeacherRef(
                id=teacher_id,
                name=" ".join(part for part in (first_name, last_name) if part) or "Nevo user",
                role=role.value if hasattr(role, "value") else str(role),
            )
        )
    return by_class


class SqlAlchemyClassRosterRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def class_options(self, school_id: UUID) -> ClassOptions:
        async with self._sessions() as session:
            default = await _default_session(session, school_id)
            used = (
                await session.execute(
                    select(Class.section, Class.academic_session).where(
                        Class.school_id == school_id, Class.archived_at.is_(None)
                    )
                )
            ).all()
            sections = list("ABCDEF")
            for section, _ in used:
                tidy = (section or "").strip().upper()
                if tidy and tidy not in sections:
                    sections.append(tidy)
            try:
                start = int(default.split("/")[0])
            except ValueError:
                start = int(academic_session(datetime.now(UTC).date()).split("/")[0])
            years = {f"{year}/{year + 1}" for year in (start - 1, start, start + 1)}
            years.update(item for _, item in used if item)
            return ClassOptions(
                sections=sections,
                academic_sessions=sorted(years, reverse=True),
                default_academic_session=default,
            )

    async def list_classes(
        self, school_id: UUID, *, include_archived: bool
    ) -> list[ClassSummary]:
        async with self._sessions() as session:
            query = select(Class).where(Class.school_id == school_id)
            if not include_archived:
                query = query.where(Class.archived_at.is_(None))
            classes = (await session.scalars(query.order_by(Class.name))).all()
            class_ids = [item.id for item in classes]
            counts = await _student_counts(session, class_ids)
            teachers = await _teachers_by_class(session, class_ids)
            subjects_by_class = await subjects_for_classes(session, class_ids)
            school = await session.get(School, school_id)
            term = _term_label(school)
            return [
                ClassSummary(
                    id=item.id,
                    name=item.name,
                    code=item.class_code,
                    year_group=item.year_group,
                    section=item.section,
                    academic_session=item.academic_session,
                    term=term,
                    capacity=item.capacity,
                    source=item.source,
                    subjects=subjects_by_class.get(item.id, []),
                    student_count=counts.get(item.id, 0) or 0,
                    teachers=teachers.get(item.id, []),
                    archived_at=item.archived_at,
                )
                for item in classes
            ]

    async def create_class(
        self, school_id: UUID, payload: ClassWriteRequest, *, created_by_user_id: UUID
    ) -> CreatedClass:
        from nevo.class_roster.errors import DuplicateClassError

        async with self._sessions.begin() as session:
            default_session = await _default_session(session, school_id)
            row = _class_row(payload, school_id=school_id, default_session=default_session)
            existing = await _existing_class_name(session, school_id=school_id, row=row)
            if existing is not None:
                raise DuplicateClassError(
                    existing_id=existing.id,
                    existing_name=existing.name,
                    existing_academic_session=existing.academic_session,
                    attempted_name=row.name,
                )
            session.add(row)
            await session.flush()
            if payload.subjects:
                await set_class_subjects(
                    session,
                    school_id=school_id,
                    class_id=row.id,
                    typed=payload.subjects,
                    created_by_user_id=created_by_user_id,
                )
            return CreatedClass(id=row.id, code=row.class_code)

    async def create_classes(
        self,
        school_id: UUID,
        items: list[ClassWriteRequest],
        *,
        created_by_user_id: UUID,
    ) -> BulkClassResult:
        created: list[CreatedClass] = []
        rejected: list[ClassRejection] = []
        seen: dict[tuple[str, str], int] = {}
        async with self._sessions.begin() as session:
            default_session = await _default_session(session, school_id)
            for index, item in enumerate(items):
                row = _class_row(item, school_id=school_id, default_session=default_session)
                key = (row.academic_session, normalise_class_name(row.name))
                if key in seen:
                    rejected.append(
                        ClassRejection(
                            index=index,
                            field="name",
                            value=item.name,
                            reason=(
                                f"The same class is on this list twice, at row "
                                f"{seen[key] + 1} and row {index + 1}."
                            ),
                        )
                    )
                    continue
                existing = await _existing_class_name(session, school_id=school_id, row=row)
                if existing is not None:
                    rejected.append(
                        ClassRejection(
                            index=index,
                            field="name",
                            value=item.name,
                            reason=(
                                f"{existing.name} already exists for "
                                f"{existing.academic_session}."
                            ),
                        )
                    )
                    continue
                seen[key] = index
                session.add(row)
                await session.flush()
                if item.subjects:
                    await set_class_subjects(
                        session,
                        school_id=school_id,
                        class_id=row.id,
                        typed=item.subjects,
                        created_by_user_id=created_by_user_id,
                    )
                created.append(CreatedClass(id=row.id, code=row.class_code))
        return BulkClassResult(created=created, rejected=rejected)

    async def update_class(
        self,
        school_id: UUID,
        class_id: UUID,
        payload: ClassWriteRequest,
        *,
        created_by_user_id: UUID,
    ) -> tuple[UUID, str] | None:
        async with self._sessions.begin() as session:
            school_class = await session.get(Class, class_id)
            if school_class is None or school_class.school_id != school_id:
                return None
            school_class.name = payload.name
            school_class.year_group = payload.year_group
            if "section" in payload.fields_set:
                school_class.section = payload.section
            if "capacity" in payload.fields_set:
                school_class.capacity = payload.capacity
            if "academic_session" in payload.fields_set and payload.academic_session is not None:
                school_class.academic_session = payload.academic_session
            if payload.subjects is not None:
                await set_class_subjects(
                    session,
                    school_id=school_id,
                    class_id=school_class.id,
                    typed=payload.subjects,
                    created_by_user_id=created_by_user_id,
                )
            return school_class.id, school_class.name

    async def class_detail(self, school_id: UUID, class_id: UUID) -> ClassDetail | None:
        async with self._sessions() as session:
            school_class = await session.get(Class, class_id)
            if school_class is None or school_class.school_id != school_id:
                return None
            students = await session.scalar(
                select(func.count(StudentClassEnrollment.id)).where(
                    StudentClassEnrollment.class_id == class_id
                )
            )
            subjects = await subjects_for_class(session, class_id)
            school = await session.get(School, school_class.school_id)
            return ClassDetail(
                id=school_class.id,
                name=school_class.name,
                code=school_class.class_code,
                year_group=school_class.year_group,
                section=school_class.section,
                academic_session=school_class.academic_session,
                term=_term_label(school),
                source=school_class.source,
                subjects=subjects,
                student_count=students or 0,
                archived_at=school_class.archived_at,
            )

    async def archive_class(self, school_id: UUID, class_id: UUID) -> bool:
        async with self._sessions.begin() as session:
            school_class = await session.get(Class, class_id)
            if school_class is None or school_class.school_id != school_id:
                return False
            school_class.archived_at = datetime.now(UTC)
            return True

    async def restore_class(self, school_id: UUID, class_id: UUID) -> bool:
        async with self._sessions.begin() as session:
            school_class = await session.get(Class, class_id)
            if school_class is None or school_class.school_id != school_id:
                return False
            school_class.archived_at = None
            return True

    async def unfinished_checks(self, class_id: UUID) -> list[UnfinishedClassCheck]:
        async with self._sessions() as session:
            now = datetime.now(UTC)
            rows = (
                await session.execute(
                    select(LessonProgress, User, Lesson)
                    .join(User, User.id == LessonProgress.student_id)
                    .join(Lesson, Lesson.id == LessonProgress.lesson_id)
                    .join(StudentClassEnrollment, StudentClassEnrollment.student_id == User.id)
                    .where(
                        StudentClassEnrollment.class_id == class_id,
                        LessonProgress.status != "completed",
                        LessonProgress.check_position.is_not(None),
                        LessonProgress.check_resumable_until > now,
                    )
                    .order_by(User.first_name, User.last_name, Lesson.title)
                )
            ).all()
            return [
                UnfinishedClassCheck(
                    student_id=student.id,
                    student_name=_display_name(student),
                    lesson_id=lesson.id,
                    lesson_title=lesson.title,
                    check_position=progress.check_position,
                    resumable_until=progress.check_resumable_until,
                )
                for progress, student, lesson in rows
            ]
