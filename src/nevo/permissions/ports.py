from datetime import datetime
from typing import Protocol
from uuid import UUID

from nevo.domain.permissions.vocabulary import AdminAccessLevel, PermissionScope
from nevo.domain.permissions.entities import (
    AcceptedInvitation,
    AdminTeamMember,
    InvitationDraft,
    PermissionSnapshot,
)


class PermissionRepository(Protocol):
    async def snapshot(self, user_id: UUID) -> PermissionSnapshot | None: ...

    async def list_team(self, school_id: UUID) -> list[AdminTeamMember]: ...

    async def admin_seat_limit(self, school_id: UUID) -> int: ...

    async def create_invitation(
        self,
        draft: InvitationDraft,
    ) -> InvitationDraft: ...

    async def accept_invitation(
        self,
        *,
        token_digest: str,
        password_hash: str,
        accepted_at: datetime,
    ) -> AcceptedInvitation | None: ...

    async def replace_scopes(
        self,
        *,
        school_id: UUID,
        target_user_id: UUID,
        scopes: frozenset[PermissionScope],
        changed_by_user_id: UUID,
        changed_at: datetime,
    ) -> AdminTeamMember | None: ...

    async def set_team_member_active(
        self,
        *,
        school_id: UUID,
        target_user_id: UUID,
        active: bool,
        changed_at: datetime,
    ) -> AdminTeamMember | None: ...

    async def set_admin_access_level(
        self,
        *,
        school_id: UUID,
        target_user_id: UUID,
        access_level: AdminAccessLevel,
    ) -> AdminTeamMember | None: ...


class InvitationTokenService(Protocol):
    def issue(self) -> tuple[str, str]: ...

    def digest(self, token: str) -> str: ...


class PasswordHasher(Protocol):
    def hash_password(self, password: str) -> str: ...
