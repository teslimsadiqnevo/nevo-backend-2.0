import secrets
from uuid import uuid4

from sqlalchemy import func, insert, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.db.models.account import School, User
from nevo.db.models.frontend_support import Notification
from nevo.db.models.permission import Admin, AdminScopeAssignment, LearningSupportGrant
from nevo.domain.accounts.codes import new_school_code
from nevo.domain.accounts.vocabulary import AuthMethod, NotificationType, UserRole, UserStatus
from nevo.domain.permissions.vocabulary import AdminAccessLevel, PermissionScope
from nevo.domain.school_registration.entities import SchoolRegistration
from nevo.school_registration.errors import EmailAlreadyRegisteredError


class SqlAlchemySchoolRegistrationRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def register(
        self, *, school_name: str, admin_name: str, email: str, password_hash: str
    ) -> SchoolRegistration:
        normalised_email = email.casefold()
        async with self._sessions() as session:
            existing_id = await session.scalar(
                select(User.id).where(func.lower(User.email) == normalised_email)
            )
            if existing_id:
                raise EmailAlreadyRegisteredError

            school_id, user_id, admin_id = uuid4(), uuid4(), uuid4()
            slug_base = "-".join(school_name.casefold().split())[:80] or "school"
            school = School(
                id=school_id,
                name=school_name,
                school_code=new_school_code(),
                school_url_slug=f"{slug_base}-{secrets.token_hex(2)}",
                auth_method=AuthMethod.EMAIL_PASSWORD,
            )
            # A blank name is a 422, not a 500. split() on an empty string
            # returns an empty list and names[0] would raise, which is a
            # server fault reported for a client mistake.
            names = admin_name.split(maxsplit=1) or [""]
            user = User(
                id=user_id,
                school_id=school_id,
                role=UserRole.OTHER_ADMIN,
                auth_method=AuthMethod.EMAIL_PASSWORD,
                first_name=names[0],
                last_name=names[1] if len(names) > 1 else None,
                email=normalised_email,
                password_hash=password_hash,
                status=UserStatus.ACTIVE,
            )
            # These models intentionally use raw UUID foreign keys rather than
            # ORM relationships. Flush each dependency tier so SQLAlchemy
            # cannot schedule the admin row before the user it references.
            session.add(school)
            await session.flush()
            session.add(user)
            await session.flush()
            session.add(
                Notification(
                    recipient_id=user_id,
                    recipient_role=UserRole.OTHER_ADMIN.value,
                    type=NotificationType.ADMIN_WELCOME.value,
                    title="Your school workspace is ready",
                    description="You can now add your team, classes, and learners.",
                    navigates_to="/admin/dashboard",
                    category="account",
                )
            )
            session.add(
                Admin(
                    id=admin_id,
                    user_id=user_id,
                    school_id=school_id,
                    access_level=AdminAccessLevel.SENIOR,
                )
            )
            await session.flush()
            # One statement for every scope. Seven separate inserts meant
            # seven round trips to the database, which is most of what
            # registration used to spend its time on.
            await session.execute(
                insert(AdminScopeAssignment),
                [
                    {
                        "admin_id": admin_id,
                        "scope": scope,
                        "granted_by_user_id": user_id,
                    }
                    for scope in PermissionScope
                ],
            )
            session.add(
                LearningSupportGrant(
                    school_id=school_id,
                    holder_user_id=user_id,
                    granted_by_user_id=user_id,
                )
            )
            try:
                await session.commit()
            except IntegrityError as error:
                # Two registrations for the same address can both pass the
                # check above before either commits. The loser is a
                # duplicate, not a server fault.
                await session.rollback()
                raise EmailAlreadyRegisteredError from error

            # The first email Nevo ever sends anyone. The account is the
            # highest permission in its tenant, and until this is answered it
            # can read the console and write nothing to it.
            from nevo.auth.email_confirmation import issue_confirmation

            _, confirmation_token = await issue_confirmation(session, user)
            await session.commit()

            return SchoolRegistration(
                school_id=school_id,
                admin_id=user_id,
                school_code=school.school_code,
                admin_email=str(user.email),
                admin_first_name=user.first_name,
                confirmation_token=confirmation_token,
            )
