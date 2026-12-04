from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.db.models.account import Class, School, StudentClassEnrollment, User
from nevo.db.models.product import DpaAcceptance
from nevo.db.models.signal_event import LessonSession
from nevo.domain.accounts.vocabulary import UserRole, UserStatus
from nevo.domain.school_profile.entities import (
    ClassActivity,
    DpaAcceptanceRecord,
    SchoolNarrative,
    SchoolOverview,
    SchoolProfile,
)


def _school_type(profile: dict[str, object]) -> str | None:
    value = profile.get("schoolType") if isinstance(profile, dict) else None
    return str(value) if value else None


def _to_profile(school: School) -> SchoolProfile:
    profile = school.profile if isinstance(school.profile, dict) else {}
    return SchoolProfile(
        id=school.id,
        name=school.name,
        code=school.school_code,
        slug=school.school_url_slug,
        profile=profile,
        academic_config=school.academic_config,
        retention_policy=school.retention_policy,
        retention_days=school.data_retention_days,
        school_type=_school_type(profile),
        founding_partner=school.is_founding_partner,
        admin_seat_limit=school.admin_seat_limit,
        updated_at=school.updated_at,
        contract_start=school.contract_start,
        contract_end=school.contract_end,
    )


async def _accepted_by_name(session: AsyncSession, user_id: UUID) -> str:
    user = await session.get(User, user_id)
    if user is None:
        return "Former administrator"
    name = " ".join(part for part in (user.first_name, user.last_name) if part)
    return name or "Nevo user"


async def _to_dpa_record(session: AsyncSession, acceptance: DpaAcceptance) -> DpaAcceptanceRecord:
    return DpaAcceptanceRecord(
        id=acceptance.id,
        school_id=acceptance.school_id,
        version=acceptance.version,
        accepted_by_user_id=acceptance.accepted_by_user_id,
        accepted_by_name=await _accepted_by_name(session, acceptance.accepted_by_user_id),
        accepted_at=acceptance.accepted_at,
    )


class SqlAlchemySchoolProfileRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def get(self, school_id: UUID) -> SchoolProfile | None:
        async with self._sessions() as session:
            school = await session.get(School, school_id)
            return _to_profile(school) if school is not None else None

    async def update(
        self,
        school_id: UUID,
        *,
        name: str | None,
        profile: dict[str, object] | None,
        academic_config: dict[str, object] | None,
        retention_policy: dict[str, object] | None,
        has_name: bool,
        has_profile: bool,
        has_academic_config: bool,
        has_retention_policy: bool,
    ) -> SchoolProfile | None:
        async with self._sessions.begin() as session:
            school = await session.get(School, school_id)
            if school is None:
                return None
            if has_name:
                school.name = name
            if has_profile:
                school.profile = profile
            if has_academic_config:
                school.academic_config = academic_config
            if has_retention_policy:
                school.retention_policy = retention_policy
            await session.flush()
            return _to_profile(school)

    async def overview(self, school_id: UUID) -> SchoolOverview:
        async with self._sessions() as session:

            async def students_with(user_status: UserStatus) -> int:
                return int(
                    await session.scalar(
                        select(func.count(User.id)).where(
                            User.school_id == school_id,
                            User.role == UserRole.STUDENT,
                            User.status == user_status,
                        )
                    )
                    or 0
                )

            async def staff(role: UserRole) -> int:
                return int(
                    await session.scalar(
                        select(func.count(User.id)).where(
                            User.school_id == school_id,
                            User.role == role,
                            User.status != UserStatus.DEACTIVATED,
                        )
                    )
                    or 0
                )

            classes = int(
                await session.scalar(
                    select(func.count(Class.id)).where(
                        Class.school_id == school_id,
                        Class.archived_at.is_(None),
                    )
                )
                or 0
            )
            class_activity_rows = (
                await session.execute(
                    select(Class.id, Class.name, func.max(LessonSession.started_at))
                    .outerjoin(
                        StudentClassEnrollment,
                        StudentClassEnrollment.class_id == Class.id,
                    )
                    .outerjoin(
                        LessonSession,
                        LessonSession.student_id == StudentClassEnrollment.student_id,
                    )
                    .where(Class.school_id == school_id, Class.archived_at.is_(None))
                    .group_by(Class.id, Class.name)
                    .order_by(Class.name)
                )
            ).all()
            return SchoolOverview(
                school_id=school_id,
                active_students=await students_with(UserStatus.ACTIVE),
                invited_students=await students_with(UserStatus.INVITED),
                teachers=await staff(UserRole.TEACHER),
                senco_admins=await staff(UserRole.SENCO_ADMIN),
                other_admins=await staff(UserRole.OTHER_ADMIN),
                classes=classes,
                class_activity=[
                    ClassActivity(
                        class_id=class_id,
                        class_name=class_name,
                        last_activity_at=last_activity_at,
                    )
                    for class_id, class_name, last_activity_at in class_activity_rows
                ],
            )

    async def narrative_counts(self, school_id: UUID) -> SchoolNarrative:
        async with self._sessions() as session:
            student_count = int(
                await session.scalar(
                    select(func.count(User.id)).where(
                        User.school_id == school_id,
                        User.role == UserRole.STUDENT,
                        User.status == UserStatus.ACTIVE,
                    )
                )
                or 0
            )
            class_count = int(
                await session.scalar(
                    select(func.count(Class.id)).where(
                        Class.school_id == school_id,
                        Class.archived_at.is_(None),
                    )
                )
                or 0
            )
            sessions_count = int(
                await session.scalar(
                    select(func.count(LessonSession.id))
                    .join(User, User.id == LessonSession.student_id)
                    .where(User.school_id == school_id)
                )
                or 0
            )
            return SchoolNarrative(
                active_student_count=student_count,
                active_class_count=class_count,
                lesson_session_count=sessions_count,
            )

    async def latest_dpa_acceptance(self, school_id: UUID) -> DpaAcceptanceRecord | None:
        async with self._sessions() as session:
            acceptance = await session.scalar(
                select(DpaAcceptance)
                .where(DpaAcceptance.school_id == school_id)
                .order_by(DpaAcceptance.accepted_at.desc())
                .limit(1)
            )
            return await _to_dpa_record(session, acceptance) if acceptance is not None else None

    async def create_dpa_acceptance(
        self,
        *,
        school_id: UUID,
        version: str,
        accepted_by_user_id: UUID,
        accepted_at: datetime,
    ) -> DpaAcceptanceRecord:
        async with self._sessions.begin() as session:
            existing = await session.scalar(
                select(DpaAcceptance).where(
                    DpaAcceptance.school_id == school_id,
                    DpaAcceptance.version == version,
                )
            )
            if existing is None:
                existing = DpaAcceptance(
                    school_id=school_id,
                    version=version,
                    accepted_by_user_id=accepted_by_user_id,
                    accepted_at=accepted_at,
                )
                session.add(existing)
                await session.flush()
            return await _to_dpa_record(session, existing)
