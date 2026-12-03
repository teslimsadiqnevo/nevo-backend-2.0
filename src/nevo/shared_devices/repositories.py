from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.db.models.account import User
from nevo.db.models.product import SharedDeviceProfile
from nevo.domain.accounts.vocabulary import UserRole, UserStatus
from nevo.domain.shared_devices.entities import ProvisionedProfile, SharedDeviceProvisioning
from nevo.shared_devices.errors import (
    ForeignDeviceError,
    MissingLoginIdentifierError,
    StudentsNotFoundError,
)

SHARED_DEVICE_SHAPES = ("circle", "triangle", "diamond", "square", "hexagon", "star")
SHARED_DEVICE_COLOURWAYS = ("navy", "near_black", "cream_elevated")
SHARED_DEVICE_AVATARS = tuple(
    (shape, colourway) for shape in SHARED_DEVICE_SHAPES for colourway in SHARED_DEVICE_COLOURWAYS
)


class SqlAlchemySharedDeviceRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def provision(
        self,
        *,
        device_id: UUID,
        school_id: UUID,
        student_ids: list[UUID],
        actor_id: UUID,
    ) -> SharedDeviceProvisioning:
        async with self._sessions.begin() as session:
            students = (
                await session.scalars(
                    select(User).where(
                        User.id.in_(student_ids),
                        User.school_id == school_id,
                        User.role == UserRole.STUDENT,
                        User.status == UserStatus.ACTIVE,
                    )
                )
            ).all()
            students_by_id = {student.id: student for student in students}
            if set(students_by_id) != set(student_ids):
                raise StudentsNotFoundError
            if any(student.login_identifier is None for student in students):
                raise MissingLoginIdentifierError

            foreign_device = await session.scalar(
                select(SharedDeviceProfile.id).where(
                    SharedDeviceProfile.device_id == device_id,
                    SharedDeviceProfile.school_id != school_id,
                )
            )
            if foreign_device is not None:
                raise ForeignDeviceError

            existing = (
                await session.scalars(
                    select(SharedDeviceProfile).where(
                        SharedDeviceProfile.device_id == device_id,
                        SharedDeviceProfile.school_id == school_id,
                    )
                )
            ).all()
            requested = set(student_ids)
            await session.execute(
                delete(SharedDeviceProfile).where(
                    SharedDeviceProfile.device_id == device_id,
                    SharedDeviceProfile.school_id == school_id,
                    SharedDeviceProfile.student_id.not_in(requested),
                )
            )
            retained = {item.student_id: item for item in existing if item.student_id in requested}
            # SCRUM-314: the avatar belongs to the child. A child who already has
            # one keeps it here, so their identity does not change when they pick
            # up a different tablet, and the collision rule applies only where it
            # is useful - choosing one for a child who has none yet, excluding
            # what the other children on this tablet already hold.
            taken = {
                (student.avatar_shape, student.avatar_colourway)
                for student in students_by_id.values()
                if student.avatar_shape and student.avatar_colourway
            }
            unclaimed = iter(combo for combo in SHARED_DEVICE_AVATARS if combo not in taken)
            for student_id in student_ids:
                student = students_by_id[student_id]
                if not (student.avatar_shape and student.avatar_colourway):
                    student.avatar_shape, student.avatar_colourway = next(unclaimed)
                if student_id in retained:
                    continue
                record = SharedDeviceProfile(
                    device_id=device_id,
                    school_id=school_id,
                    student_id=student_id,
                    avatar_shape=student.avatar_shape,
                    avatar_colourway=student.avatar_colourway,
                    provisioned_by_user_id=actor_id,
                )
                session.add(record)
                retained[student_id] = record

            profiles = [
                ProvisionedProfile(
                    student_id=student_id,
                    first_name=students_by_id[student_id].first_name,
                    login_identifier=students_by_id[student_id].login_identifier,
                    avatar_shape=students_by_id[student_id].avatar_shape,
                    avatar_colourway=students_by_id[student_id].avatar_colourway,
                )
                for student_id in student_ids
            ]
            return SharedDeviceProvisioning(device_id=device_id, profiles=profiles)
