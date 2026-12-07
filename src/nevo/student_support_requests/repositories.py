import logging
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.db.models.account import StudentClassEnrollment, User
from nevo.db.models.frontend_support import Notification
from nevo.db.models.permission import Admin, AdminScopeAssignment
from nevo.db.models.teacher_assignment import TeacherClassAssignment
from nevo.domain.accounts.vocabulary import (
    NotificationCategory,
    NotificationType,
    UserRole,
    UserStatus,
)
from nevo.domain.permissions.vocabulary import IMPLICIT_SCOPES_BY_ROLE, PermissionScope
from nevo.student_support_requests.errors import (
    DeactivatedStudentNotFoundError,
    NoAdminAvailableError,
)

logger = logging.getLogger(__name__)


def _display_name(user: User) -> str:
    chosen = (user.preferred_name or "").strip()
    if chosen:
        return chosen
    name = " ".join(part for part in (user.first_name, user.last_name) if part)
    return name or user.email or user.login_identifier or "Nevo user"


class SqlAlchemyStudentSupportRequestRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def request_admin_support(
        self,
        *,
        student_id: UUID,
        teacher_id: UUID,
        school_id: UUID,
        note: str | None,
    ) -> tuple[str, int]:
        async with self._sessions() as session:
            student = await session.get(User, student_id)
            if (
                student is None
                or student.school_id != school_id
                or student.role is not UserRole.STUDENT
                or student.status is not UserStatus.DEACTIVATED
            ):
                raise DeactivatedStudentNotFoundError
            assigned = await session.scalar(
                select(TeacherClassAssignment.id)
                .join(
                    StudentClassEnrollment,
                    StudentClassEnrollment.class_id == TeacherClassAssignment.class_id,
                )
                .where(
                    TeacherClassAssignment.teacher_id == teacher_id,
                    TeacherClassAssignment.removed_at.is_(None),
                    StudentClassEnrollment.student_id == student_id,
                )
            )
            if assigned is None:
                raise DeactivatedStudentNotFoundError

            admins = await self._admins_who_handle_the_roster(session, school_id=school_id)
            if not admins:
                raise NoAdminAvailableError
            target = f"/admin/students/{student_id}"
            existing = (
                set(
                    await session.scalars(
                        select(Notification.recipient_id).where(
                            Notification.recipient_id.in_([admin.id for admin in admins]),
                            Notification.type
                            == NotificationType.DEACTIVATED_STUDENT_SUPPORT_REQUESTED.value,
                            Notification.navigates_to == target,
                            Notification.read.is_(False),
                            Notification.archived_at.is_(None),
                        )
                    )
                )
                if admins
                else set()
            )
            pending = [admin for admin in admins if admin.id not in existing]
            student_name = _display_name(student)
            for admin in pending:
                session.add(
                    Notification(
                        recipient_id=admin.id,
                        recipient_role=admin.role.value,
                        type=NotificationType.DEACTIVATED_STUDENT_SUPPORT_REQUESTED.value,
                        title="A teacher needs help with a learner account",
                        description=(
                            f"{student_name}'s deactivated account needs an administrator's review."
                            + (
                                f" Teacher's note: {note.strip()}"
                                if note and note.strip()
                                else ""
                            )
                        ),
                        navigates_to=target,
                        category=NotificationCategory.ACCOUNT.value,
                    )
                )
            if pending:
                await session.commit()
            status = "notified" if pending else "already_notified"
            return status, len(admins)

    async def _admins_who_handle_the_roster(
        self,
        session,
        *,
        school_id: UUID,
    ) -> list[User]:
        admins = list(
            await session.scalars(
                select(User).where(
                    User.school_id == school_id,
                    User.role.in_([UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN]),
                    User.status == UserStatus.ACTIVE,
                )
            )
        )
        if not admins:
            return []
        scoped_user_ids = set(
            await session.scalars(
                select(Admin.user_id)
                .join(AdminScopeAssignment, AdminScopeAssignment.admin_id == Admin.id)
                .where(
                    Admin.school_id == school_id,
                    AdminScopeAssignment.scope == PermissionScope.ROSTER,
                    AdminScopeAssignment.revoked_at.is_(None),
                )
            )
        )
        holders = [
            admin
            for admin in admins
            if admin.id in scoped_user_ids
            or PermissionScope.ROSTER in IMPLICIT_SCOPES_BY_ROLE.get(admin.role.value, frozenset())
        ]
        if holders:
            return holders
        logger.info(
            "No roster-scope administrator at school %s; telling every administrator instead",
            school_id,
        )
        return admins
