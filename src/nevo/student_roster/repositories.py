import secrets
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from nevo.db.models.account import Class, ConsentRecord, StudentClassEnrollment, User
from nevo.db.models.auth import AuthAuditEvent, AuthSession
from nevo.db.models.consent import GuardianInvitation, ParentLink
from nevo.db.models.product import EnrollmentHistory
from nevo.db.models.teacher_assignment import TeacherClassAssignment
from nevo.domain.accounts.age_bands import coerce_band
from nevo.domain.accounts.vocabulary import AuthMethod, UserRole, UserStatus
from nevo.domain.student_roster.entities import (
    EnrollmentResult,
    EnrollStudentRequest,
    GuardianInfo,
    PinClearResult,
    StudentDetail,
    StudentSignInDetail,
    StudentSummary,
)
from nevo.student_roster.errors import (
    AdmissionNumberInUseError,
    ConsentWithdrawnError,
    RetentionPurgedError,
    StudentEmailAlreadyInUseError,
    StudentNotFoundError,
)


def _name(user: User) -> str:
    return " ".join(part.strip() for part in (user.first_name, user.last_name) if part) or ""


def _removed_at(student: User) -> datetime | None:
    return student.purpose_ended_at or student.anonymised_at


class SqlAlchemyStudentRosterRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def list_students(
        self,
        school_id: UUID,
        *,
        class_id: UUID | None,
        include_inactive: bool,
    ) -> list[StudentSummary]:
        async with self._sessions() as session:
            query = select(User).where(
                User.school_id == school_id,
                User.role == UserRole.STUDENT,
            )
            if not include_inactive:
                query = query.where(User.status != UserStatus.DEACTIVATED)
            if class_id:
                query = query.join(StudentClassEnrollment).where(
                    StudentClassEnrollment.class_id == class_id
                )
            students = (await session.scalars(query.order_by(User.first_name))).all()
            guardians = await self._guardian_names(session, [item.id for item in students])
            return [
                StudentSummary(
                    id=item.id,
                    name=_name(item),
                    guardian_names=guardians.get(item.id, []),
                    login_identifier=item.login_identifier,
                    admission_number=item.admission_number,
                    status=item.status,
                    age_band=coerce_band(item.age_band, item.date_of_birth),
                )
                for item in students
            ]

    async def _guardian_names(
        self, session: AsyncSession, student_ids: list[UUID]
    ) -> dict[UUID, list[str]]:
        """Each child's guardians by name, oldest link first. L48."""

        if not student_ids:
            return {}
        parent = aliased(User)
        rows = await session.execute(
            select(
                ParentLink.student_id, ParentLink.parent_name, parent.first_name, parent.last_name
            )
            .outerjoin(parent, parent.id == ParentLink.parent_id)
            .where(ParentLink.student_id.in_(student_ids))
            .order_by(ParentLink.created_at)
        )
        found: dict[UUID, list[str]] = {}
        for student_id, entered, first, last in rows:
            own = " ".join(part.strip() for part in (first, last) if part and part.strip())
            name = own or " ".join((entered or "").split())
            if name and name not in found.setdefault(student_id, []):
                found[student_id].append(name)
        return found

    async def student_detail(self, student_id: UUID) -> StudentDetail | None:
        async with self._sessions() as session:
            student = await session.get(User, student_id)
            if student is None:
                return None
            class_ids = (
                await session.scalars(
                    select(StudentClassEnrollment.class_id).where(
                        StudentClassEnrollment.student_id == student_id
                    )
                )
            ).all()
            added_by = (
                await session.get(User, student.added_by_user_id)
                if student.added_by_user_id
                else None
            )
            return StudentDetail(
                id=student.id,
                enrolled_at=student.created_at,
                added_by_user_id=student.added_by_user_id,
                added_by_name=_name(added_by) if added_by is not None else None,
                removed_at=_removed_at(student),
                guardians=await self._guardians(session, student.id),
                date_of_birth=student.date_of_birth,
                first_name=student.first_name,
                last_name=student.last_name,
                login_identifier=student.login_identifier,
                admission_number=student.admission_number,
                email=student.email,
                status=student.status,
                age_band=coerce_band(student.age_band, student.date_of_birth),
                class_ids=list(class_ids),
                first_use=student.is_first_use,
            )

    async def _guardians(self, session: AsyncSession, student_id: UUID) -> list[GuardianInfo]:
        return await guardian_details(session, student_id)

    async def sign_in_details(
        self, school_id: UUID, *, class_id: UUID | None
    ) -> list[StudentSignInDetail] | None:
        from nevo.db.models.account import School

        async with self._sessions() as session:
            school = await session.get(School, school_id)
            if school is None:
                return None
            query = (
                select(User, Class)
                .outerjoin(StudentClassEnrollment, StudentClassEnrollment.student_id == User.id)
                .outerjoin(Class, Class.id == StudentClassEnrollment.class_id)
                .where(
                    User.school_id == school_id,
                    User.role == UserRole.STUDENT,
                    User.status == UserStatus.ACTIVE,
                    User.admission_number.is_not(None),
                )
            )
            if class_id is not None:
                query = query.where(Class.id == class_id)
            rows = (await session.execute(query.order_by(Class.name, User.first_name))).all()
            return [
                StudentSignInDetail(
                    student_id=student.id,
                    first_name=student.first_name,
                    last_name=student.last_name,
                    admission_number=student.admission_number or "",
                    school_code=school.school_code,
                    class_id=school_class.id if school_class else None,
                    class_name=school_class.name if school_class else None,
                )
                for student, school_class in rows
            ]

    async def enroll_student(
        self,
        school_id: UUID,
        payload: EnrollStudentRequest,
        *,
        created_by_user_id: UUID,
        may_start: bool,
    ) -> EnrollmentResult:
        async with self._sessions() as session:
            admission_number = " ".join(payload.admission_number.split())
            taken = await session.scalar(
                select(User.id).where(
                    User.school_id == school_id,
                    func.lower(User.admission_number) == admission_number.casefold(),
                )
            )
            if taken is not None:
                raise AdmissionNumberInUseError(admission_number)
            identifier = f"NV-{secrets.token_hex(3).upper()}"
            student = User(
                school_id=school_id,
                role=UserRole.STUDENT,
                auth_method=AuthMethod.PIN,
                first_name=payload.first_name,
                admission_number=admission_number,
                last_name=payload.last_name,
                login_identifier=identifier,
                age_band=payload.age_band,
                date_of_birth=payload.date_of_birth,
                status=UserStatus.ACTIVE if may_start else UserStatus.INVITED,
                added_by_user_id=created_by_user_id,
            )
            session.add(student)
            await session.flush()
            session.add(StudentClassEnrollment(student_id=student.id, class_id=payload.class_id))
            if payload.parent_email:
                from nevo.domain.consent.vocabulary import ParentContactMethod

                session.add(
                    ParentLink(
                        school_id=school_id,
                        student_id=student.id,
                        parent_name="",
                        parent_contact=payload.parent_email.casefold(),
                        contact_method=ParentContactMethod.EMAIL,
                        added_by_user_id=created_by_user_id,
                    )
                )
            session.add(
                EnrollmentHistory(
                    student_id=student.id,
                    to_class_id=payload.class_id,
                    action="enrolled",
                    actor_user_id=created_by_user_id,
                )
            )
            try:
                await session.commit()
            except IntegrityError as error:
                await session.rollback()
                raise StudentEmailAlreadyInUseError from error
            return EnrollmentResult(student_id=student.id, login_identifier=identifier)

    async def move_student(
        self, school_id: UUID, student_id: UUID, class_id: UUID, *, actor_user_id: UUID
    ) -> bool:
        async with self._sessions() as session:
            student = await session.get(User, student_id)
            if student is None or student.school_id != school_id:
                return False
            old_class_id = await session.scalar(
                select(StudentClassEnrollment.class_id)
                .where(StudentClassEnrollment.student_id == student_id)
                .limit(1)
            )
            await session.execute(
                delete(StudentClassEnrollment).where(
                    StudentClassEnrollment.student_id == student_id
                )
            )
            session.add(StudentClassEnrollment(student_id=student_id, class_id=class_id))
            session.add(
                EnrollmentHistory(
                    student_id=student_id,
                    from_class_id=old_class_id,
                    to_class_id=class_id,
                    action="moved",
                    actor_user_id=actor_user_id,
                )
            )
            await session.commit()
            return True

    async def set_student_status(self, school_id: UUID, student_id: UUID, *, active: bool) -> None:
        async with self._sessions() as session:
            student = await session.get(User, student_id)
            if (
                student is None
                or student.school_id != school_id
                or student.role is not UserRole.STUDENT
            ):
                raise StudentNotFoundError
            if active:
                if student.retention_purged_at is not None:
                    raise RetentionPurgedError
                withdrawn = await session.scalar(
                    select(ConsentRecord.id).where(
                        ConsentRecord.subject_user_id == student.id,
                        ConsentRecord.consent_type == "data_processing",
                        ConsentRecord.status == "withdrawn",
                    )
                )
                if withdrawn is not None:
                    raise ConsentWithdrawnError
                student.purpose_ended_at = None
            student.status = UserStatus.ACTIVE if active else UserStatus.DEACTIVATED
            student.deactivated_at = None if active else datetime.now(UTC)
            await session.commit()

    async def anonymize_student(self, school_id: UUID, student_id: UUID) -> bool:
        from nevo.retention.anonymisation import anonymise_student

        async with self._sessions() as session:
            student = await session.get(User, student_id)
            if (
                student is None
                or student.school_id != school_id
                or student.role is not UserRole.STUDENT
            ):
                return False
            anonymise_student(student, now=datetime.now(UTC))
            await session.commit()
            return True

    async def clear_pin(self, student_id: UUID, *, teacher_id: UUID) -> PinClearResult | None:
        async with self._sessions() as session:
            student = await session.get(User, student_id)
            teacher = await session.get(User, teacher_id)
            if (
                student is None
                or teacher is None
                or student.role is not UserRole.STUDENT
                or student.school_id != teacher.school_id
            ):
                return None
            class_ids = list(
                await session.scalars(
                    select(StudentClassEnrollment.class_id)
                    .join(
                        TeacherClassAssignment,
                        TeacherClassAssignment.class_id == StudentClassEnrollment.class_id,
                    )
                    .where(
                        StudentClassEnrollment.student_id == student.id,
                        TeacherClassAssignment.teacher_id == teacher_id,
                        TeacherClassAssignment.removed_at.is_(None),
                    )
                )
            )
            if not class_ids:
                return None
            if student.pin_hash is None and student.pin_cleared_at is not None:
                return PinClearResult(
                    student_id=student.id,
                    cleared_at=student.pin_cleared_at,
                    already_cleared=True,
                    class_ids=class_ids,
                )
            now = datetime.now(UTC)
            student.pin_hash = None
            student.pin_cleared_at = now
            student.auth_method = AuthMethod.PIN
            await session.execute(
                update(AuthSession)
                .where(AuthSession.user_id == student.id, AuthSession.revoked_at.is_(None))
                .values(revoked_at=now, revocation_reason="pin_cleared")
            )
            session.add(
                AuthAuditEvent(
                    event_type="pin_cleared",
                    occurred_at=now,
                    user_id=student.id,
                    details={
                        "clearedBy": str(teacher_id),
                        "clearedByRole": teacher.role.value,
                        "classIds": [str(item) for item in class_ids],
                    },
                )
            )
            await session.commit()
            return PinClearResult(
                student_id=student.id,
                cleared_at=now,
                already_cleared=False,
                class_ids=class_ids,
            )


async def guardian_details(session: AsyncSession, student_id: UUID) -> list[GuardianInfo]:
    """Each guardian linked to the child, oldest link first. S31.

    Shared by the student record and the parent-links read, so both say the
    same relationship, primary contact and last-active for the same guardian.
    """

    links = list(
        await session.scalars(
            select(ParentLink)
            .where(ParentLink.student_id == student_id)
            .order_by(ParentLink.created_at, ParentLink.id)
        )
    )
    guardians: list[GuardianInfo] = []
    for index, link in enumerate(links):
        parent = await session.get(User, link.parent_id) if link.parent_id else None
        relationship = await session.scalar(
            select(ConsentRecord.parent_relationship)
            .where(
                ConsentRecord.consent_holder_parent_link_id == link.id,
                ConsentRecord.parent_relationship.is_not(None),
            )
            .limit(1)
        ) or await session.scalar(
            select(GuardianInvitation.guardian_relationship)
            .where(
                GuardianInvitation.student_id == student_id,
                func.lower(GuardianInvitation.contact) == link.parent_contact.lower(),
                GuardianInvitation.guardian_relationship.is_not(None),
            )
            .limit(1)
        )
        last_active = (
            await session.scalar(
                select(func.max(AuthSession.last_seen_at)).where(
                    AuthSession.user_id == link.parent_id
                )
            )
            if link.parent_id
            else None
        )
        own = " ".join(
            part.strip()
            for part in ((parent.first_name, parent.last_name) if parent else ())
            if part and part.strip()
        )
        guardians.append(
            GuardianInfo(
                parent_link_id=link.id,
                name=own or " ".join(link.parent_name.split()) or None,
                relationship=relationship,
                primary_contact=index == 0,
                account_created=link.account_created,
                last_active_at=last_active,
            )
        )
    return guardians
