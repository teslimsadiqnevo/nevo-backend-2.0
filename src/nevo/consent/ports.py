from datetime import date, datetime
from typing import Protocol
from uuid import UUID

from nevo.domain.accounts.vocabulary import ConsentMethod, ConsentStatus, ConsentType
from nevo.domain.consent.entities import (
    ConsentAlreadyGiven,
    ConsentRecordView,
    ParentAccount,
    ParentChildView,
    ParentConsentCompletion,
    ParentConsentRequestDraft,
    ParentInvitationView,
    ParentLinkView,
    ParentRightLogEntry,
    ParentRightOutcome,
    QueuedParentConsentRequest,
)
from nevo.domain.consent.vocabulary import ParentRightType


class ConsentRepository(Protocol):
    async def confirm_by_school(
        self,
        *,
        school_id: UUID,
        student_id: UUID,
        consent_types: frozenset[ConsentType],
        confirmed_by_user_id: UUID,
        confirmed_via: ConsentMethod,
        confirmed_at: datetime,
    ) -> list[ConsentRecordView]: ...

    async def create_parent_request(
        self,
        draft: ParentConsentRequestDraft,
    ) -> QueuedParentConsentRequest: ...

    async def complete_parent_request(
        self,
        *,
        token_digest: str,
        withdraw_token_digest: str | None = None,
        withdraw_url: str | None = None,
        completed_at: datetime,
        granted_types: frozenset[ConsentType],
        child_date_of_birth: date | None = None,
        parent_relationship: str | None = None,
        parent_name: str | None = None,
        notice_version: str | None = None,
    ) -> ParentConsentCompletion | None: ...

    async def activate_parent_account(
        self,
        *,
        token_digest: str,
        password_hash: str,
        now: datetime,
    ) -> ParentAccount | None: ...

    async def parent_for_login(
        self,
        *,
        contact: str,
        token_digest: str | None,
        now: datetime | None = None,
    ) -> ParentAccount | None: ...

    async def children_for_parent(
        self,
        parent_id: UUID,
    ) -> list[ParentChildView]: ...

    async def parent_invitation(
        self,
        *,
        token_digest: str,
        now: datetime,
    ) -> ParentInvitationView | None: ...

    async def consent_already_given(
        self,
        *,
        token_digest: str,
    ) -> ConsentAlreadyGiven | None: ...

    async def exercise_parent_right(
        self,
        *,
        token_digest: str,
        request_type: ParentRightType,
        reason: str | None,
        now: datetime,
    ) -> ParentRightOutcome | None: ...

    async def parent_links(
        self,
        *,
        school_id: UUID,
        student_id: UUID,
    ) -> list[ParentLinkView]: ...

    async def add_guardian(
        self,
        *,
        school_id: UUID,
        student_id: UUID,
        name: str,
        email: str,
        added_by_user_id: UUID | None = None,
    ) -> ParentLinkView: ...

    async def parent_rights_log(
        self,
        *,
        school_id: UUID,
        student_id: UUID | None,
        request_type: ParentRightType | None,
        limit: int,
        offset: int,
        status: str | None = None,
    ) -> tuple[list[ParentRightLogEntry], int, dict[str, int]]: ...

    async def has_confirmed_consent(
        self,
        *,
        student_id: UUID,
        consent_type: ConsentType,
    ) -> bool: ...

    async def request_origin(self, invitation_id: UUID) -> tuple[UUID, UUID] | None:
        """The (school_id, requested_by_user_id) of a parent request, if it exists."""
        ...

    async def consent_status(
        self,
        *,
        student_id: UUID,
        consent_type: ConsentType,
    ) -> ConsentStatus: ...

    async def ensure_pending(
        self,
        *,
        student_id: UUID,
        consent_types: frozenset[ConsentType],
    ) -> None: ...


class ConsentTokenService(Protocol):
    def issue(self) -> tuple[str, str]: ...

    def digest(self, token: str) -> str: ...
