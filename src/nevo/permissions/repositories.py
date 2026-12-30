from dataclasses import replace
from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.compliance.documents import PRIVACY_POLICY
from nevo.db.models.account import School, User
from nevo.db.models.auth import AuthSession
from nevo.db.models.permission import (
    Admin,
    AdminInvitation,
    AdminScopeAssignment,
    LearningSupportGrant,
)
from nevo.domain.accounts.vocabulary import AuthMethod, UserRole, UserStatus
from nevo.domain.permissions.entities import (
    AcceptedInvitation,
    AdminTeamMember,
    InvitationDraft,
    PermissionSnapshot,
)
from nevo.domain.permissions.vocabulary import AdminAccessLevel, PermissionScope
from nevo.permissions.errors import (
    AdminSeatLimitReachedError,
    LastAdminLearningSupportHolderError,
    LastLearningSupportHolderError,
    LastOversightAdminError,
    LastSeniorAdminError,
    LearningSupportGrantActiveError,
    TeamMemberAlreadyExistsError,
)


class SqlAlchemyPermissionRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def snapshot(self, user_id: UUID) -> PermissionSnapshot | None:
        async with self._sessions() as session:
            row = (
                await session.execute(
                    select(User, School.auth_method, Admin.id, Admin.access_level)
                    .outerjoin(School, School.id == User.school_id)
                    .outerjoin(Admin, Admin.user_id == User.id)
                    .where(User.id == user_id)
                )
            ).one_or_none()
            if row is None:
                return None
            user, school_auth_method, admin_id, admin_access_level = row
            scopes = await self._active_scopes(session, admin_id)
        return PermissionSnapshot(
            user_id=user.id,
            school_id=user.school_id,
            role=user.role.value,
            status=user.status.value,
            school_auth_method=school_auth_method.value if school_auth_method is not None else None,
            assigned_scopes=scopes,
            admin_access_level=admin_access_level,
            email_confirmed=user.email_confirmed_at is not None,
            email=user.email,
        )

    async def list_team(self, school_id: UUID) -> list[AdminTeamMember]:
        async with self._sessions() as session:
            rows = (
                await session.execute(
                    select(Admin, User)
                    .join(User, User.id == Admin.user_id)
                    .where(Admin.school_id == school_id, User.anonymised_at.is_(None))
                    .order_by(User.last_name, User.first_name, User.email)
                )
            ).all()
            admin_ids = [admin.id for admin, _ in rows]
            scopes_by_admin = await self._scopes_for_admins(session, admin_ids)
            user_ids = [user.id for _, user in rows]
            last_active_rows = (
                await session.execute(
                    select(AuthSession.user_id, func.max(AuthSession.last_seen_at))
                    .where(AuthSession.user_id.in_(user_ids))
                    .group_by(AuthSession.user_id)
                )
            ).all()
            last_active = dict(last_active_rows)
            support_rows = (
                await session.execute(
                    select(LearningSupportGrant, User)
                    .join(User, User.id == LearningSupportGrant.granted_by_user_id)
                    .where(
                        LearningSupportGrant.holder_user_id.in_(user_ids),
                        LearningSupportGrant.revoked_at.is_(None),
                    )
                )
            ).all()
            support_by_user = {
                grant.holder_user_id: (grant, granter) for grant, granter in support_rows
            }

        return [
            self._team_member(
                admin,
                user,
                scopes_by_admin.get(admin.id, frozenset()),
                last_active_at=last_active.get(user.id),
                learning_support=support_by_user.get(user.id),
            )
            for admin, user in rows
        ]

    async def admin_seat_limit(self, school_id: UUID) -> int:
        async with self._sessions() as session:
            limit = await session.scalar(
                select(School.admin_seat_limit).where(School.id == school_id)
            )
        return int(limit or 5)

    async def create_invitation(self, draft: InvitationDraft) -> InvitationDraft:
        try:
            async with self._sessions.begin() as session:
                school = await session.scalar(
                    select(School).where(School.id == draft.school_id).with_for_update()
                )
                existing = await session.scalar(
                    select(User)
                    .where(func.lower(User.email) == draft.email)
                    .with_for_update()
                    .limit(1)
                )
                if school is None:
                    raise TeamMemberAlreadyExistsError
                seats_used = await session.scalar(
                    select(func.count(Admin.id))
                    .join(User, User.id == Admin.user_id)
                    .where(
                        Admin.school_id == draft.school_id,
                        User.status.in_((UserStatus.ACTIVE, UserStatus.INVITED)),
                    )
                )
                if existing is None and int(seats_used or 0) >= school.admin_seat_limit:
                    raise AdminSeatLimitReachedError
                if existing is not None:
                    if (
                        existing.status is not UserStatus.INVITED
                        or existing.school_id != draft.school_id
                    ):
                        raise TeamMemberAlreadyExistsError
                    admin = await session.scalar(
                        select(Admin).where(Admin.user_id == existing.id).with_for_update()
                    )
                    if admin is None:
                        raise TeamMemberAlreadyExistsError
                    await session.execute(
                        update(AdminInvitation)
                        .where(
                            AdminInvitation.user_id == existing.id,
                            AdminInvitation.accepted_at.is_(None),
                            AdminInvitation.revoked_at.is_(None),
                        )
                        .values(revoked_at=draft.created_at)
                    )
                    await self._replace_assignment_rows(
                        session,
                        admin_id=admin.id,
                        scopes=draft.scopes,
                        changed_by_user_id=draft.invited_by_user_id,
                        changed_at=draft.created_at,
                    )
                    existing.role = UserRole(draft.role)
                    stored = replace(
                        draft,
                        user_id=existing.id,
                        admin_id=admin.id,
                    )
                else:
                    stored = draft
                    session.add(
                        User(
                            id=stored.user_id,
                            school_id=stored.school_id,
                            role=UserRole(stored.role),
                            auth_method=AuthMethod.EMAIL_PASSWORD,
                            email=stored.email,
                            status=UserStatus.INVITED,
                        )
                    )
                    session.add(
                        Admin(
                            id=stored.admin_id,
                            user_id=stored.user_id,
                            school_id=stored.school_id,
                            created_by_user_id=stored.invited_by_user_id,
                            created_at=stored.created_at,
                            updated_at=stored.created_at,
                        )
                    )
                    for scope in stored.scopes:
                        session.add(
                            AdminScopeAssignment(
                                admin_id=stored.admin_id,
                                scope=scope,
                                granted_by_user_id=stored.invited_by_user_id,
                                granted_at=stored.created_at,
                            )
                        )
                session.add(
                    AdminInvitation(
                        id=stored.invitation_id,
                        user_id=stored.user_id,
                        school_id=stored.school_id,
                        role=UserRole(stored.role),
                        token_digest=stored.token_digest,
                        invited_by_user_id=stored.invited_by_user_id,
                        created_at=stored.created_at,
                        expires_at=stored.expires_at,
                    )
                )
                await session.flush()
                return stored
        except IntegrityError as error:
            raise TeamMemberAlreadyExistsError from error

    async def accept_invitation(
        self,
        *,
        token_digest: str,
        password_hash: str,
        accepted_at: datetime,
    ) -> AcceptedInvitation | None:
        async with self._sessions.begin() as session:
            invitation = await session.scalar(
                select(AdminInvitation)
                .where(AdminInvitation.token_digest == token_digest)
                .with_for_update()
            )
            if (
                invitation is None
                or invitation.accepted_at is not None
                or invitation.revoked_at is not None
                or invitation.expires_at <= accepted_at
            ):
                return None

            user = await session.scalar(
                select(User).where(User.id == invitation.user_id).with_for_update()
            )
            if user is None or user.status is not UserStatus.INVITED:
                return None

            user.password_hash = password_hash
            user.auth_method = AuthMethod.EMAIL_PASSWORD
            user.status = UserStatus.ACTIVE
            user.deactivated_at = None
            # The form cannot be sent without agreeing to them (S201).
            user.terms_version = PRIVACY_POLICY.version()
            user.terms_accepted_at = accepted_at
            invitation.accepted_at = accepted_at
            return AcceptedInvitation(
                user_id=user.id,
                school_id=invitation.school_id,
                role=user.role.value,
            )

    async def replace_scopes(
        self,
        *,
        school_id: UUID,
        target_user_id: UUID,
        scopes: frozenset[PermissionScope],
        changed_by_user_id: UUID,
        changed_at: datetime,
    ) -> AdminTeamMember | None:
        async with self._sessions.begin() as session:
            await session.execute(select(School.id).where(School.id == school_id).with_for_update())
            row = (
                await session.execute(
                    select(Admin, User)
                    .join(User, User.id == Admin.user_id)
                    .where(
                        Admin.school_id == school_id,
                        User.id == target_user_id,
                    )
                    .with_for_update()
                )
            ).one_or_none()
            if row is None:
                return None
            admin, user = row
            current = await self._active_scopes_for_update(session, admin.id)
            removed = current - scopes

            if PermissionScope.SENCO in removed:
                support_grant = await session.scalar(
                    select(LearningSupportGrant.id).where(
                        LearningSupportGrant.school_id == school_id,
                        LearningSupportGrant.holder_user_id == target_user_id,
                        LearningSupportGrant.revoked_at.is_(None),
                    )
                )
                if support_grant is not None:
                    raise LearningSupportGrantActiveError

            if PermissionScope.OVERSIGHT in removed:
                oversight_count = await session.scalar(
                    select(func.count())
                    .select_from(AdminScopeAssignment)
                    .join(Admin, Admin.id == AdminScopeAssignment.admin_id)
                    .join(User, User.id == Admin.user_id)
                    .where(
                        Admin.school_id == school_id,
                        User.status == UserStatus.ACTIVE,
                        AdminScopeAssignment.scope == PermissionScope.OVERSIGHT,
                        AdminScopeAssignment.revoked_at.is_(None),
                    )
                )
                if oversight_count is None or oversight_count <= 1:
                    raise LastOversightAdminError

            await self._replace_assignment_rows(
                session,
                admin_id=admin.id,
                scopes=scopes,
                changed_by_user_id=changed_by_user_id,
                changed_at=changed_at,
                current=current,
            )
            await session.flush()
            return self._team_member(admin, user, scopes)

    async def set_team_member_active(
        self,
        *,
        school_id: UUID,
        target_user_id: UUID,
        active: bool,
        changed_at: datetime,
    ) -> AdminTeamMember | None:
        async with self._sessions.begin() as session:
            await session.execute(select(School.id).where(School.id == school_id).with_for_update())
            row = (
                await session.execute(
                    select(Admin, User)
                    .join(User, User.id == Admin.user_id)
                    .where(Admin.school_id == school_id, User.id == target_user_id)
                    .with_for_update()
                )
            ).one_or_none()
            if row is None:
                return None
            admin, user = row
            scopes = await self._active_scopes_for_update(session, admin.id)
            if active and user.status is UserStatus.ACTIVE:
                return self._team_member(admin, user, scopes)
            if not active and user.status is UserStatus.DEACTIVATED:
                return self._team_member(admin, user, scopes)
            if user.status not in {UserStatus.ACTIVE, UserStatus.DEACTIVATED}:
                return None
            if user.anonymised_at is not None:
                # Cleared thirty days after they left: they are invited afresh.
                return None
            if not active and PermissionScope.OVERSIGHT in scopes:
                oversight_count = await session.scalar(
                    select(func.count())
                    .select_from(AdminScopeAssignment)
                    .join(Admin, Admin.id == AdminScopeAssignment.admin_id)
                    .join(User, User.id == Admin.user_id)
                    .where(
                        Admin.school_id == school_id,
                        User.status == UserStatus.ACTIVE,
                        AdminScopeAssignment.scope == PermissionScope.OVERSIGHT,
                        AdminScopeAssignment.revoked_at.is_(None),
                    )
                )
                if int(oversight_count or 0) <= 1:
                    raise LastOversightAdminError
            if not active:
                holds_learning_support = await session.scalar(
                    select(LearningSupportGrant.id).where(
                        LearningSupportGrant.school_id == school_id,
                        LearningSupportGrant.holder_user_id == target_user_id,
                        LearningSupportGrant.revoked_at.is_(None),
                    )
                )
                if holds_learning_support is not None:
                    holder_count = await session.scalar(
                        select(func.count())
                        .select_from(LearningSupportGrant)
                        .join(User, User.id == LearningSupportGrant.holder_user_id)
                        .where(
                            LearningSupportGrant.school_id == school_id,
                            LearningSupportGrant.revoked_at.is_(None),
                            User.status == UserStatus.ACTIVE,
                        )
                    )
                    if int(holder_count or 0) <= 1:
                        raise LastLearningSupportHolderError
                    # L86: the target is an administrator (this path only
                    # deactivates admins), so another active administrator
                    # must still hold it.
                    other_admin_holders = await session.scalar(
                        select(func.count())
                        .select_from(LearningSupportGrant)
                        .join(User, User.id == LearningSupportGrant.holder_user_id)
                        .where(
                            LearningSupportGrant.school_id == school_id,
                            LearningSupportGrant.revoked_at.is_(None),
                            LearningSupportGrant.holder_user_id != target_user_id,
                            User.status == UserStatus.ACTIVE,
                            User.role.in_([UserRole.OTHER_ADMIN, UserRole.SENCO_ADMIN]),
                        )
                    )
                    if int(other_admin_holders or 0) == 0:
                        raise LastAdminLearningSupportHolderError
            user.status = UserStatus.ACTIVE if active else UserStatus.DEACTIVATED
            user.deactivated_at = None if active else changed_at
            if not active:
                await session.execute(
                    update(AuthSession)
                    .where(
                        AuthSession.user_id == user.id,
                        AuthSession.revoked_at.is_(None),
                    )
                    .values(
                        revoked_at=changed_at,
                        revocation_reason="admin_revoked",
                    )
                )
            await session.flush()
            return self._team_member(admin, user, scopes)

    async def set_admin_access_level(
        self,
        *,
        school_id: UUID,
        target_user_id: UUID,
        access_level: AdminAccessLevel,
        changed_by_user_id: UUID,
        changed_at: datetime,
    ) -> AdminTeamMember | None:
        async with self._sessions.begin() as session:
            if await session.get(School, school_id, with_for_update=True) is None:
                return None
            row = (
                await session.execute(
                    select(Admin, User)
                    .join(User, User.id == Admin.user_id)
                    .where(Admin.school_id == school_id, User.id == target_user_id)
                    .with_for_update(of=Admin)
                )
            ).one_or_none()
            if row is None:
                return None
            admin, user = row
            if (
                access_level is AdminAccessLevel.STANDARD
                and admin.access_level is AdminAccessLevel.SENIOR
                and user.status is UserStatus.ACTIVE
            ):
                other_senior = await session.scalar(
                    select(Admin.id)
                    .join(User, User.id == Admin.user_id)
                    .where(
                        Admin.school_id == school_id,
                        Admin.user_id != target_user_id,
                        Admin.access_level == AdminAccessLevel.SENIOR,
                        User.status == UserStatus.ACTIVE,
                    )
                    .limit(1)
                )
                if other_senior is None:
                    raise LastSeniorAdminError
            if admin.access_level != access_level and access_level is AdminAccessLevel.SENIOR:
                granter = await session.get(User, changed_by_user_id)
                admin.senior_promoted_by = changed_by_user_id
                admin.senior_promoted_by_name = (
                    (
                        " ".join(part for part in (granter.first_name, granter.last_name) if part)
                        or granter.email
                        or str(changed_by_user_id)
                    )
                    if granter
                    else str(changed_by_user_id)
                )
                admin.senior_promoted_at = changed_at
            admin.access_level = access_level
            scopes = await self._active_scopes_for_update(session, admin.id)
            await session.flush()
            support = (
                await session.execute(
                    select(LearningSupportGrant, User)
                    .join(User, User.id == LearningSupportGrant.granted_by_user_id)
                    .where(
                        LearningSupportGrant.holder_user_id == target_user_id,
                        LearningSupportGrant.revoked_at.is_(None),
                    )
                )
            ).one_or_none()
            return self._team_member(admin, user, scopes, learning_support=support)

    @staticmethod
    async def _active_scopes_for_update(
        session: AsyncSession,
        admin_id: UUID,
    ) -> frozenset[PermissionScope]:
        assignments = await session.scalars(
            select(AdminScopeAssignment)
            .where(
                AdminScopeAssignment.admin_id == admin_id,
                AdminScopeAssignment.revoked_at.is_(None),
            )
            .with_for_update()
        )
        return frozenset(assignment.scope for assignment in assignments)

    @classmethod
    async def _replace_assignment_rows(
        cls,
        session: AsyncSession,
        *,
        admin_id: UUID,
        scopes: frozenset[PermissionScope],
        changed_by_user_id: UUID,
        changed_at: datetime,
        current: frozenset[PermissionScope] | None = None,
    ) -> None:
        active = (
            current
            if current is not None
            else await cls._active_scopes_for_update(session, admin_id)
        )
        removed = active - scopes
        added = scopes - active
        if removed:
            await session.execute(
                update(AdminScopeAssignment)
                .where(
                    AdminScopeAssignment.admin_id == admin_id,
                    AdminScopeAssignment.scope.in_(removed),
                    AdminScopeAssignment.revoked_at.is_(None),
                )
                # granted_at can come from the database clock while changed_at
                # comes from this process's clock. On a hosted database those
                # differ by milliseconds, which is enough to revoke "before"
                # the grant and trip the revoked_after_grant constraint.
                .values(
                    revoked_at=func.greatest(
                        changed_at,
                        AdminScopeAssignment.granted_at,
                    )
                )
            )
        for scope in added:
            session.add(
                AdminScopeAssignment(
                    admin_id=admin_id,
                    scope=scope,
                    granted_by_user_id=changed_by_user_id,
                    granted_at=changed_at,
                )
            )

    @staticmethod
    async def _active_scopes(
        session: AsyncSession,
        admin_id: UUID | None,
    ) -> frozenset[PermissionScope]:
        if admin_id is None:
            return frozenset()
        scopes = await session.scalars(
            select(AdminScopeAssignment.scope).where(
                AdminScopeAssignment.admin_id == admin_id,
                AdminScopeAssignment.revoked_at.is_(None),
            )
        )
        return frozenset(scopes)

    @staticmethod
    async def _scopes_for_admins(
        session: AsyncSession,
        admin_ids: list[UUID],
    ) -> dict[UUID, frozenset[PermissionScope]]:
        if not admin_ids:
            return {}
        rows = (
            await session.execute(
                select(
                    AdminScopeAssignment.admin_id,
                    AdminScopeAssignment.scope,
                ).where(
                    AdminScopeAssignment.admin_id.in_(admin_ids),
                    AdminScopeAssignment.revoked_at.is_(None),
                )
            )
        ).all()
        grouped: dict[UUID, set[PermissionScope]] = {}
        for admin_id, scope in rows:
            grouped.setdefault(admin_id, set()).add(scope)
        return {admin_id: frozenset(scopes) for admin_id, scopes in grouped.items()}

    @staticmethod
    def _team_member(
        admin: Admin,
        user: User,
        scopes: frozenset[PermissionScope],
        *,
        last_active_at: datetime | None = None,
        learning_support: tuple[LearningSupportGrant, User] | None = None,
    ) -> AdminTeamMember:
        grant, granter = learning_support or (None, None)
        return AdminTeamMember(
            user_id=user.id,
            admin_id=admin.id,
            school_id=admin.school_id,
            email=user.email,
            first_name=user.first_name,
            last_name=user.last_name,
            role=user.role.value,
            status=user.status.value,
            scopes=scopes,
            founding=admin.created_by_user_id is None,
            last_active_at=last_active_at,
            access_level=admin.access_level,
            senior_promoted_by=admin.senior_promoted_by,
            senior_promoted_by_name=admin.senior_promoted_by_name,
            senior_promoted_at=admin.senior_promoted_at,
            learning_support=grant is not None,
            learning_support_granted_at=grant.granted_at if grant else None,
            learning_support_granted_by=grant.granted_by_user_id if grant else None,
            learning_support_granted_by_name=(
                " ".join(part for part in (granter.first_name, granter.last_name) if part)
                or granter.email
                if granter
                else None
            ),
        )
