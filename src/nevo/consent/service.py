import logging
import re
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

from nevo.consent import cross_border
from nevo.consent.errors import (
    ConsentAlreadyGivenError,
    ConsentError,
    ConsentPendingError,
    ConsentRequiredError,
    ConsentUnavailableError,
    ConsentWithdrawnError,
    InvalidConsentMethodError,
    InvalidParentContactError,
    ParentLinkNotFoundError,
    StudentConsentAccessError,
)
from nevo.consent.ports import ConsentRepository, ConsentTokenService
from nevo.consent.written import NOTICE_VERSION
from nevo.domain.accounts.vocabulary import (
    ConsentMethod,
    ConsentStatus,
    ConsentType,
)
from nevo.domain.auth.entities import AuthPrincipal
from nevo.domain.consent.entities import (
    ConsentActor,
    ConsentAlreadyGiven,
    ConsentGate,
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
from nevo.domain.consent.vocabulary import (
    REQUIRED_LEARNING_CONSENT,
    ParentContactMethod,
    ParentRightType,
)
from nevo.notifications.links import parent_consent_url, parent_withdraw_url

#: Thirty days, per the agreement. If nobody answers in that time the learner
#: is not activated and their roster data goes thirty days later.
PARENT_CONSENT_LIFETIME = timedelta(days=30)

#: What a parent is asked for by default: the consent a learner cannot start
#: without, alone. One request asks one thing: the parent page answers each
#: consent separately and refuses a request that asks about two (Lydia's
#: ruling). From 4 Nov activation asked for this and the transfer outside
#: Nigeria together, and every such link showed only "This request needs to
#: come from your school again" (S42). Lydia's L108, 1 Dec: data processing
#: alone at activation; the transfer is asked as its own request.
DEFAULT_REQUESTED_CONSENT = frozenset({ConsentType.DATA_PROCESSING})
logger = logging.getLogger(__name__)
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class ConsentService:
    def __init__(
        self,
        *,
        repository: ConsentRepository,
        token_service: ConsentTokenService,
        public_base_url: str,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._repository = repository
        self._token_service = token_service
        self._public_base_url = public_base_url.rstrip("/")
        self._now = now or (lambda: datetime.now(UTC))

    async def confirm_by_school(
        self,
        actor: ConsentActor,
        *,
        student_id: UUID,
        consent_types: frozenset[ConsentType],
        confirmed_via: ConsentMethod,
    ) -> list[ConsentRecordView]:
        if confirmed_via is ConsentMethod.DIGITAL:
            raise InvalidConsentMethodError
        return await self._repository.confirm_by_school(
            school_id=actor.school_id,
            student_id=student_id,
            consent_types=self._required_types(consent_types),
            confirmed_by_user_id=actor.user_id,
            confirmed_via=confirmed_via,
            confirmed_at=self._now(),
        )

    async def request_parent_consent(
        self,
        actor: ConsentActor,
        *,
        student_id: UUID,
        parent_name: str,
        parent_contact: str,
        contact_method: ParentContactMethod,
        consent_types: frozenset[ConsentType],
    ) -> QueuedParentConsentRequest:
        if len(consent_types) > 1:
            # The parent page answers one consent per request and refuses a
            # link that asks about two: sending one to a parent is S42.
            raise ValueError("A parent consent request asks about one consent type")
        normalized_name = " ".join(parent_name.split())
        normalized_contact = self._normalize_contact(
            parent_contact,
            contact_method,
        )
        token, token_digest = self._token_service.issue()
        now = self._now()
        invitation_id = uuid4()
        parent_link_id = uuid4()
        draft = ParentConsentRequestDraft(
            invitation_id=invitation_id,
            parent_link_id=parent_link_id,
            school_id=actor.school_id,
            student_id=student_id,
            parent_name=normalized_name,
            parent_contact=normalized_contact,
            contact_method=contact_method,
            consent_types=self._required_types(consent_types),
            token_digest=token_digest,
            consent_url=parent_consent_url(self._public_base_url, token=token),
            requested_by_user_id=actor.user_id,
            created_at=now,
            expires_at=now + PARENT_CONSENT_LIFETIME,
        )
        return await self._repository.create_parent_request(draft)

    async def resend_parent_consent(
        self,
        actor: ConsentActor,
        *,
        student_id: UUID,
        parent_link_id: UUID,
        consent_type: ConsentType = ConsentType.DATA_PROCESSING,
    ) -> QueuedParentConsentRequest:
        """Send this guardian's consent request again, to the contact on file.

        S61, L114: the teachers' invitations have Resend, and a parent's
        request had only "type the parent in again". A fresh link replaces
        any unanswered one; the refusal rule and the one-consent-per-request
        rule apply exactly as on the first send, because this is that send.
        """

        links = await self._repository.parent_links(
            school_id=actor.school_id,
            student_id=student_id,
        )
        link = next((item for item in links if item.id == parent_link_id), None)
        if link is None:
            raise ParentLinkNotFoundError
        if await self._repository.has_confirmed_consent(
            student_id=student_id,
            consent_type=consent_type,
        ):
            raise ConsentAlreadyGivenError
        return await self.request_parent_consent(
            actor,
            student_id=student_id,
            parent_name=link.parent_name,
            parent_contact=link.parent_contact,
            contact_method=link.contact_method,
            consent_types=frozenset({consent_type}),
        )

    async def complete_parent_consent(
        self,
        *,
        token: str,
        granted_types: frozenset[ConsentType],
        child_date_of_birth: date | None = None,
        parent_relationship: str | None = None,
        parent_name: str | None = None,
    ) -> ParentConsentCompletion | None:
        """Record what the parent ticked, and only what they ticked.

        The receipt carries a one-time withdraw link for what was granted
        (L40, 2 Dec: in the email confirming consent, and from the parent's
        page at any time). None while the app's page for it is unconfirmed,
        so no parent is sent a link to a page that does not exist.
        """

        withdraw_token, withdraw_digest = self._token_service.issue()
        withdraw_url = parent_withdraw_url(self._public_base_url, token=withdraw_token)
        completion = await self._repository.complete_parent_request(
            token_digest=self._token_service.digest(token),
            withdraw_token_digest=withdraw_digest if withdraw_url else None,
            withdraw_url=withdraw_url,
            completed_at=self._now(),
            granted_types=granted_types,
            child_date_of_birth=child_date_of_birth,
            parent_relationship=parent_relationship,
            parent_name=parent_name,
            notice_version=NOTICE_VERSION,
        )
        if completion is not None and ConsentType.DATA_PROCESSING in completion.confirmed_types:
            await self._ask_cross_border(completion)
        return completion

    async def _ask_cross_border(self, completion: ParentConsentCompletion) -> None:
        """S65: the cross-border question, as its own link, once data processing is given.

        Never allowed to fail the parent's answer, which is already recorded:
        a request that could not be queued is logged, and the school can send
        it by hand. Off until Lydia gives the email's words (cross_border).
        """

        if not cross_border.REQUEST_ON:
            return
        try:
            origin = await self._repository.request_origin(completion.invitation_id)
            if origin is None:
                return
            school_id, requested_by = origin
            await self.resend_parent_consent(
                ConsentActor(user_id=requested_by, school_id=school_id),
                student_id=completion.student_id,
                parent_link_id=completion.parent_link_id,
                consent_type=ConsentType.CROSS_BORDER_TRANSFER,
            )
        except ConsentAlreadyGivenError:
            return
        except Exception:
            logger.exception(
                "Cross-border request not queued after consent %s", completion.invitation_id
            )

    async def parent_invitation(
        self,
        *,
        token: str,
    ) -> ParentInvitationView | None:
        """Read the consent screen's own content back out of a parent token."""
        return await self._repository.parent_invitation(
            token_digest=self._token_service.digest(token),
            now=self._now(),
        )

    def token_digest(self, token: str) -> str:
        """The stored form of a parent token, for routes that read their own rows."""
        return self._token_service.digest(token)

    def now(self) -> datetime:
        return self._now()

    async def consent_already_given(self, *, token: str) -> ConsentAlreadyGiven | None:
        """For a link that no longer works: had its parent already agreed?

        Asked only once the link has been refused, so it never stands in for
        the live read. None for an unknown token, or one whose question is
        still open, so a dead link that was never answered stays a dead link.
        """
        return await self._repository.consent_already_given(
            token_digest=self._token_service.digest(token),
        )

    async def exercise_parent_right(
        self,
        *,
        token: str,
        request_type: ParentRightType,
        reason: str | None,
    ) -> ParentRightOutcome | None:
        return await self._repository.exercise_parent_right(
            token_digest=self._token_service.digest(token),
            request_type=request_type,
            reason=(reason or "").strip() or None,
            now=self._now(),
        )

    async def activate_parent_account(
        self,
        *,
        token: str,
        password_hash: str,
    ) -> ParentAccount | None:
        """Turn the parent row consent created into one that can sign in."""
        return await self._repository.activate_parent_account(
            token_digest=self._token_service.digest(token),
            password_hash=password_hash,
            now=self._now(),
        )

    async def parent_for_login(
        self,
        *,
        contact: str,
        token: str | None,
    ) -> ParentAccount | None:
        return await self._repository.parent_for_login(
            contact=contact,
            token_digest=self._token_service.digest(token) if token else None,
            now=self._now(),
        )

    async def children_for_parent(self, parent_id: UUID) -> list[ParentChildView]:
        return await self._repository.children_for_parent(parent_id)

    async def parent_links(
        self,
        actor: ConsentActor,
        *,
        student_id: UUID,
    ) -> list[ParentLinkView]:
        return await self._repository.parent_links(
            school_id=actor.school_id,
            student_id=student_id,
        )

    async def add_guardian(
        self,
        actor: ConsentActor,
        *,
        student_id: UUID,
        first_name: str,
        last_name: str,
        email: str,
    ) -> ParentLinkView:
        """Another guardian for a learner, with their own parent account (T18)."""

        name = " ".join(f"{first_name} {last_name}".split())
        contact = self._normalize_contact(email, ParentContactMethod.EMAIL)
        return await self._repository.add_guardian(
            school_id=actor.school_id,
            student_id=student_id,
            name=name,
            email=contact,
            added_by_user_id=actor.user_id,
        )

    async def parent_rights_log(
        self,
        actor: ConsentActor,
        *,
        student_id: UUID | None = None,
        request_type: ParentRightType | None = None,
        limit: int = 20,
        offset: int = 0,
        status: str | None = None,
    ) -> tuple[list[ParentRightLogEntry], int, dict[str, int]]:
        """Every right parents have exercised over this school's learners.

        A school has to be able to show what was asked of it and when, and
        until now the records were written and never readable.
        """

        return await self._repository.parent_rights_log(
            school_id=actor.school_id,
            student_id=student_id,
            request_type=request_type,
            limit=min(max(limit, 1), 100),
            offset=max(offset, 0),
            status=status,
        )

    async def student_gate(
        self,
        principal: AuthPrincipal,
    ) -> ConsentGate:
        if principal.role != "student":
            raise StudentConsentAccessError
        try:
            status = await self._repository.consent_status(
                student_id=principal.user_id,
                consent_type=REQUIRED_LEARNING_CONSENT,
            )
        except ConsentError:
            raise
        except Exception as error:
            raise ConsentUnavailableError from error
        # Report the stored status rather than collapsing everything that is
        # not confirmed into "pending". A withdrawn learner and one nobody has
        # asked about yet need different screens.
        return ConsentGate(
            student_id=principal.user_id,
            granted=status is ConsentStatus.CONFIRMED,
            blocked=status is not ConsentStatus.CONFIRMED,
            required_type=REQUIRED_LEARNING_CONSENT,
            status=status,
        )

    async def require_student_consent(
        self,
        principal: AuthPrincipal,
    ) -> ConsentGate:
        gate = await self.student_gate(principal)
        if gate.status is ConsentStatus.WITHDRAWN:
            raise ConsentWithdrawnError
        if gate.status is ConsentStatus.PENDING:
            raise ConsentPendingError
        if not gate.granted:
            raise ConsentRequiredError
        return gate

    async def initialize_roster_student(self, student_id: UUID) -> None:
        await self._repository.ensure_pending(
            student_id=student_id,
            consent_types=frozenset({REQUIRED_LEARNING_CONSENT}),
        )

    @staticmethod
    def _required_types(
        consent_types: frozenset[ConsentType],
    ) -> frozenset[ConsentType]:
        """What a parent is asked about when the school names nothing.

        Data processing alone. The transfer outside Nigeria is its own
        request, answered on its own, so a parent may grant one and refuse
        the other (L108).
        """

        return consent_types or DEFAULT_REQUESTED_CONSENT

    @staticmethod
    def _normalize_contact(
        contact: str,
        method: ParentContactMethod,
    ) -> str:
        # One method, since the 20 September ruling. The parameter stays so
        # the record can still say how a parent was reached.
        del method
        normalized = contact.strip().casefold()
        if not EMAIL_PATTERN.fullmatch(normalized):
            raise InvalidParentContactError
        return normalized
