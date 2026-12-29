from dataclasses import replace
from datetime import date, datetime
from uuid import UUID, uuid4

from nevo.consent.errors import PermissionIsWholeError
from nevo.domain.accounts.vocabulary import (
    ConsentMethod,
    ConsentStatus,
    ConsentType,
    UserStatus,
)
from nevo.domain.consent.entities import (
    ConsentRecordView,
    ParentAccount,
    ParentChildView,
    ParentConsentCompletion,
    ParentConsentRequestDraft,
    ParentInvitationView,
    ParentLinkView,
    ParentRightOutcome,
    QueuedParentConsentRequest,
)
from nevo.domain.consent.vocabulary import (
    LEARNING_PERMISSION,
    REQUIRED_LEARNING_CONSENT,
    AgeCheckState,
    ConsentConfirmationSource,
    ConsentDeliveryStatus,
    ParentRightType,
    permission_status,
    splits_permission,
)


class MemoryConsentRepository:
    def __init__(self) -> None:
        self.records: dict[tuple[UUID, ConsentType], ConsentRecordView] = {}
        self.links: dict[UUID, ParentLinkView] = {}
        self.requests: dict[str, ParentConsentRequestDraft] = {}
        self.completed_tokens: set[str] = set()
        self.pending_initializations: list[tuple[UUID, frozenset[ConsentType]]] = []
        self.rights: list[tuple[UUID, ParentRightType, str | None]] = []
        self.activated: set[str] = set()
        self.children: dict[UUID, list[ParentChildView]] = {}
        self.student_first_names: dict[UUID, str] = {}
        self.school_names: dict[UUID, str] = {}
        self.school_phone: str | None = None
        self.school_email: str | None = None

    async def confirm_by_school(
        self,
        *,
        school_id: UUID,
        student_id: UUID,
        consent_types: frozenset[ConsentType],
        confirmed_by_user_id: UUID,
        confirmed_via: ConsentMethod,
        confirmed_at: datetime,
    ) -> list[ConsentRecordView]:
        del school_id, confirmed_by_user_id
        records = []
        for consent_type in consent_types:
            record = ConsentRecordView(
                id=uuid4(),
                student_id=student_id,
                consent_type=consent_type,
                status=ConsentStatus.CONFIRMED,
                confirmation_source=ConsentConfirmationSource.SCHOOL,
                confirmed_via=confirmed_via,
                confirmed_at=confirmed_at,
            )
            self.records[(student_id, consent_type)] = record
            records.append(record)
        return records

    async def create_parent_request(
        self,
        draft: ParentConsentRequestDraft,
    ) -> QueuedParentConsentRequest:
        self.requests[draft.token_digest] = draft
        for consent_type in draft.consent_types:
            self.records.setdefault(
                (draft.student_id, consent_type),
                ConsentRecordView(
                    id=uuid4(),
                    student_id=draft.student_id,
                    consent_type=consent_type,
                    status=ConsentStatus.PENDING,
                    confirmation_source=None,
                    confirmed_via=None,
                    confirmed_at=None,
                ),
            )
        self.links[draft.parent_link_id] = ParentLinkView(
            id=draft.parent_link_id,
            school_id=draft.school_id,
            student_id=draft.student_id,
            parent_id=None,
            parent_name=draft.parent_name,
            parent_contact=draft.parent_contact,
            contact_method=draft.contact_method,
            account_created=False,
        )
        return QueuedParentConsentRequest(
            invitation_id=draft.invitation_id,
            parent_link_id=draft.parent_link_id,
            student_id=draft.student_id,
            consent_types=draft.consent_types,
            delivery_status=ConsentDeliveryStatus.QUEUED,
            expires_at=draft.expires_at,
        )

    async def complete_parent_request(
        self,
        *,
        token_digest: str,
        completed_at: datetime,
        granted_types: frozenset[ConsentType] = frozenset(),
        withdraw_token_digest: str | None = None,
        withdraw_url: str | None = None,
        child_date_of_birth: date | None = None,
        parent_relationship: str | None = None,
        #: The parent's own spelling of their name, which the real repository
        #: keeps in preference to the school's. SCRUM-189.
        parent_name: str | None = None,
    ) -> ParentConsentCompletion | None:
        draft = self.requests.get(token_digest)
        if draft is None or token_digest in self.completed_tokens:
            return None
        if splits_permission(draft.consent_types & granted_types):
            raise PermissionIsWholeError
        self.completed_tokens.add(token_digest)
        parent_id = uuid4()
        link = self.links[draft.parent_link_id]
        self.links[link.id] = replace(
            link,
            parent_id=parent_id,
            account_created=True,
        )
        granted = draft.consent_types & granted_types
        declined = draft.consent_types - granted_types
        for consent_type in granted:
            self.records[(draft.student_id, consent_type)] = ConsentRecordView(
                id=uuid4(),
                student_id=draft.student_id,
                consent_type=consent_type,
                status=ConsentStatus.CONFIRMED,
                confirmation_source=ConsentConfirmationSource.PARENT,
                confirmed_via=ConsentMethod.DIGITAL,
                confirmed_at=completed_at,
            )
        return ParentConsentCompletion(
            invitation_id=draft.invitation_id,
            parent_link_id=draft.parent_link_id,
            parent_id=parent_id,
            student_id=draft.student_id,
            confirmed_types=frozenset(granted),
            declined_types=frozenset(declined),
            age_check=(
                AgeCheckState.AWAITING_PARENT
                if child_date_of_birth is None
                else AgeCheckState.MATCHED
            ),
            completed_at=completed_at,
        )

    async def parent_links(
        self,
        *,
        school_id: UUID,
        student_id: UUID,
    ) -> list[ParentLinkView]:
        return [
            link
            for link in self.links.values()
            if link.school_id == school_id and link.student_id == student_id
        ]

    async def activate_parent_account(
        self,
        *,
        token_digest: str,
        password_hash: str,
        now: datetime,
    ) -> ParentAccount | None:
        draft = self.requests.get(token_digest)
        if draft is None or draft.expires_at <= now:
            return None
        link = self.links[draft.parent_link_id]
        already = link.parent_id is not None and draft.token_digest in self.activated
        parent_id = link.parent_id or uuid4()
        self.links[link.id] = replace(link, parent_id=parent_id, account_created=True)
        self.activated.add(draft.token_digest)
        self.children.setdefault(parent_id, []).append(
            ParentChildView(
                student_id=draft.student_id,
                first_name=self.student_first_names.get(draft.student_id),
                last_name=None,
                status=UserStatus.ACTIVE,
                school_id=draft.school_id,
                school_name=self.school_names.get(draft.school_id, "The school"),
            )
        )
        return ParentAccount(
            user_id=parent_id,
            contact=draft.parent_contact,
            contact_method=draft.contact_method,
            student_id=draft.student_id,
            already_active=already,
        )

    async def parent_for_login(
        self,
        *,
        contact: str,
        token_digest: str | None,
        now: datetime | None = None,
    ) -> ParentAccount | None:
        del now
        for draft in self.requests.values():
            if draft.parent_contact.casefold() == contact.strip().casefold():
                return ParentAccount(
                    user_id=self.links[draft.parent_link_id].parent_id or uuid4(),
                    contact=draft.parent_contact,
                    contact_method=draft.contact_method,
                    student_id=draft.student_id,
                    already_active=True,
                )
        return None

    async def children_for_parent(self, parent_id: UUID) -> list[ParentChildView]:
        return self.children.get(parent_id, [])

    async def permission_status(self, *, student_id: UUID) -> ConsentStatus:
        return permission_status(
            {
                kind: record.status
                for (learner, kind), record in self.records.items()
                if learner == student_id
            }
        )

    def set_permission(
        self, student_id: UUID, status: ConsentStatus, confirmed_at: datetime | None = None
    ) -> None:
        """Both halves of the one permission, at this status."""

        for kind in LEARNING_PERMISSION:
            self.records[(student_id, kind)] = ConsentRecordView(
                id=uuid4(),
                student_id=student_id,
                consent_type=kind,
                status=status,
                confirmation_source=None,
                confirmed_via=None,
                confirmed_at=confirmed_at,
            )

    async def parent_invitation(
        self,
        *,
        token_digest: str,
        now: datetime,
    ) -> ParentInvitationView | None:
        draft = self.requests.get(token_digest)
        if draft is None or draft.expires_at <= now:
            return None
        record = self.records.get((draft.student_id, REQUIRED_LEARNING_CONSENT))
        status = await self.permission_status(student_id=draft.student_id)
        if status is ConsentStatus.NOT_SENT:
            status = ConsentStatus.PENDING
        return ParentInvitationView(
            invitation_id=draft.invitation_id,
            student_id=draft.student_id,
            student_first_name=self.student_first_names.get(
                draft.student_id,
                "your child",
            ),
            school_name=self.school_names.get(draft.school_id, "The school"),
            school_phone=self.school_phone,
            school_email=self.school_email,
            parent_name=draft.parent_name,
            parent_contact=draft.parent_contact,
            parent_contact_method=draft.contact_method,
            status=status,
            consent_types=draft.consent_types,
            expires_at=draft.expires_at,
            decided_at=(
                record.confirmed_at
                if record is not None and status is not ConsentStatus.PENDING
                else None
            ),
        )

    async def consent_already_given(self, *, token_digest: str) -> None:
        del token_digest
        return None

    async def exercise_parent_right(
        self,
        *,
        token_digest: str,
        request_type: ParentRightType,
        reason: str | None,
        now: datetime,
    ) -> ParentRightOutcome | None:
        draft = self.requests.get(token_digest)
        if draft is None or draft.expires_at <= now:
            return None
        self.rights.append((draft.student_id, request_type, reason))
        link = self.links[draft.parent_link_id]
        if link.parent_id is None:
            # The real table checks that these two move together.
            self.links[link.id] = replace(
                link,
                parent_id=uuid4(),
                account_created=True,
            )
        if request_type is ParentRightType.WITHDRAW_CONSENT:
            record = self.records.get((draft.student_id, REQUIRED_LEARNING_CONSENT))
            if record is not None:
                self.records[(draft.student_id, REQUIRED_LEARNING_CONSENT)] = replace(
                    record,
                    status=ConsentStatus.WITHDRAWN,
                )
        return ParentRightOutcome(
            request_id=uuid4(),
            request_type=request_type,
            status="open",
            reason_recorded=bool(reason),
        )

    async def ensure_pending(
        self,
        *,
        student_id: UUID,
        consent_types: frozenset[ConsentType],
    ) -> None:
        self.pending_initializations.append((student_id, consent_types))
        for consent_type in consent_types:
            self.records.setdefault(
                (student_id, consent_type),
                ConsentRecordView(
                    id=uuid4(),
                    student_id=student_id,
                    consent_type=consent_type,
                    status=ConsentStatus.PENDING,
                    confirmation_source=None,
                    confirmed_via=None,
                    confirmed_at=None,
                ),
            )


class FixedConsentTokenService:
    token = "parent-consent-token-that-is-long-enough"
    digest_value = "fixed-token-digest"

    def issue(self) -> tuple[str, str]:
        return self.token, self.digest_value

    def digest(self, token: str) -> str:
        return self.digest_value if token == self.token else f"digest:{token}"
