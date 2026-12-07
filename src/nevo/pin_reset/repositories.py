from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.db.models.account import School, StudentClassEnrollment, User
from nevo.db.models.frontend_support import Notification
from nevo.db.models.teacher_assignment import TeacherClassAssignment
from nevo.domain.accounts.vocabulary import UserRole, UserStatus


class SqlAlchemyPinResetRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def notify_helpers(self, *, school_code: str, login_identifier: str) -> None:
        async with self._sessions.begin() as session:
            school = await session.scalar(
                select(School).where(func.lower(School.school_code) == school_code.casefold())
            )
            if school is None:
                return
            student = await session.scalar(
                select(User).where(
                    User.school_id == school.id,
                    User.role == UserRole.STUDENT,
                    or_(
                        func.lower(User.login_identifier) == login_identifier.casefold(),
                        func.lower(User.admission_number) == login_identifier.casefold(),
                    ),
                )
            )
            if student is None:
                return
            await self._notify_admins(session, school_id=school.id, student=student)
            await self._notify_class_teachers(session, student=student)

    async def _notify_admins(
        self, session: AsyncSession, *, school_id: object, student: User
    ) -> None:
        admins = (
            await session.scalars(
                select(User).where(
                    User.school_id == school_id,
                    User.role.in_({UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN}),
                    User.status == UserStatus.ACTIVE,
                )
            )
        ).all()
        for admin in admins:
            session.add(
                Notification(
                    recipient_id=admin.id,
                    recipient_role=admin.role.value,
                    type="pin_reset_requested",
                    category="account",
                    title="Student needs a new PIN",
                    description=(f"{student.first_name or 'A student'} requested help signing in."),
                    navigates_to=f"/admin/students/{student.id}",
                )
            )

    async def _notify_class_teachers(self, session: AsyncSession, *, student: User) -> None:
        assignments = (
            await session.execute(
                select(TeacherClassAssignment.teacher_id, TeacherClassAssignment.class_id)
                .join(
                    StudentClassEnrollment,
                    StudentClassEnrollment.class_id == TeacherClassAssignment.class_id,
                )
                .join(User, User.id == TeacherClassAssignment.teacher_id)
                .where(
                    StudentClassEnrollment.student_id == student.id,
                    TeacherClassAssignment.removed_at.is_(None),
                    User.status == UserStatus.ACTIVE,
                )
                .order_by(TeacherClassAssignment.class_id)
            )
        ).all()
        notified: set[object] = set()
        for teacher_id, class_id in assignments:
            if teacher_id in notified:
                continue
            notified.add(teacher_id)
            session.add(
                Notification(
                    recipient_id=teacher_id,
                    recipient_role=UserRole.TEACHER.value,
                    type="pin_reset_requested",
                    category="account",
                    title="Student needs a new PIN",
                    description=f"{student.first_name or 'A student'} requested help signing in.",
                    navigates_to=f"/teacher/students/{student.id}/clear-pin?class={class_id}",
                )
            )
