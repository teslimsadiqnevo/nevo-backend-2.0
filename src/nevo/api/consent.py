from dataclasses import asdict
from datetime import date, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.api.auth import PrincipalDependency
from nevo.api.casing import CAMEL_CONFIG
from nevo.api.dependencies import DatabaseSession, get_session_factory
from nevo.api.permissions import RequireAnyScope, RequireScope
from nevo.consent.errors import (
    ConsentAlreadyGivenError,
    ConsentError,
    ConsentRequiredError,
    ConsentUnavailableError,
    ConsentWithdrawnError,
    GuardianAlreadyLinkedError,
    InvalidConsentInvitationError,
    ParentAccountConflictError,
    ParentAlreadyRefusedError,
    ParentLinkNotFoundError,
    PermissionIsWholeError,
    StudentConsentAccessError,
    StudentNotFoundError,
)
from nevo.consent.service import ConsentService
from nevo.consent.withdraw_links import (
    WithdrawLinkState,
    WithdrawLinkUse,
    WithdrawLinkView,
    read_withdraw_link,
    use_withdraw_link,
)
from nevo.domain.accounts.vocabulary import (
    ConsentMethod,
    ConsentStatus,
    ConsentType,
)
from nevo.domain.consent.entities import (
    ConsentActor,
    ConsentAlreadyGiven,
    ConsentGate,
    ConsentRecordView,
    ParentConsentCompletion,
    ParentInvitationView,
    ParentLinkView,
    ParentRightLogEntry,
    QueuedParentConsentRequest,
)
from nevo.domain.consent.vocabulary import (
    LEARNING_PERMISSION,
    REQUIRED_LEARNING_CONSENT,
    AgeCheckState,
    ConsentConfirmationSource,
    ConsentDeliveryStatus,
    ParentContactMethod,
    ParentRightType,
)
from nevo.domain.permissions.entities import PermissionSnapshot
from nevo.domain.permissions.vocabulary import PermissionScope
from nevo.domain.student_roster.entities import GuardianInfo
from nevo.student_roster.repositories import guardian_details

router = APIRouter(prefix="/api/v1", tags=["consent"])


class SchoolConfirmationRequest(BaseModel):
    model_config = CAMEL_CONFIG

    student_id: UUID
    consent_types: set[ConsentType] = Field(min_length=1)
    confirmed_via: ConsentMethod


class ConsentRecordResponse(BaseModel):
    model_config = CAMEL_CONFIG

    id: UUID
    student_id: UUID
    consent_type: ConsentType
    status: ConsentStatus
    confirmation_source: ConsentConfirmationSource | None
    confirmed_via: ConsentMethod | None
    confirmed_at: datetime | None

    @classmethod
    def from_record(cls, record: ConsentRecordView) -> "ConsentRecordResponse":
        return cls(**asdict(record))


class ParentConsentRequest(BaseModel):
    model_config = CAMEL_CONFIG

    #: Optional, because a guardian who arrived on a roster may have no name
    #: against them: the import asks for guardian names and does not insist on
    #: them, since the parent supplies their own at account setup. Requiring it
    #: here made every roster-imported guardian unaskable. SCRUM-189.
    parent_name: str = Field(default="", max_length=255)
    parent_contact: str = Field(min_length=3, max_length=255)
    contact_method: ParentContactMethod
    #: Need not be sent. The parent is always asked for the whole permission,
    #: handling outside Nigeria included, whichever part of it is named here
    #: (Lydia, 28 December).
    consent_types: set[ConsentType] = Field(
        default_factory=lambda: set(LEARNING_PERMISSION), min_length=1
    )


class ResendParentConsentRequest(BaseModel):
    """Nothing to choose: the whole permission is asked again.

    ``consentType`` is accepted from an older client and changes nothing.
    """

    model_config = CAMEL_CONFIG

    consent_type: ConsentType = Field(default=ConsentType.DATA_PROCESSING, deprecated=True)


class BulkParentConsentItem(ParentConsentRequest):
    student_id: UUID = Field(alias="studentId")


class BulkParentConsentRequest(BaseModel):
    requests: list[BulkParentConsentItem] = Field(min_length=1, max_length=500)


class BulkParentConsentResult(BaseModel):
    model_config = CAMEL_CONFIG

    student_id: UUID
    queued: bool
    request: "QueuedParentConsentResponse | None" = None
    error_code: str | None = None
    error_message: str | None = None


class QueuedParentConsentResponse(BaseModel):
    model_config = CAMEL_CONFIG

    invitation_id: UUID
    parent_link_id: UUID
    student_id: UUID
    consent_types: list[ConsentType]
    delivery_status: ConsentDeliveryStatus
    expires_at: datetime

    @classmethod
    def from_request(
        cls,
        request: QueuedParentConsentRequest,
    ) -> "QueuedParentConsentResponse":
        return cls(
            invitation_id=request.invitation_id,
            parent_link_id=request.parent_link_id,
            student_id=request.student_id,
            consent_types=sorted(
                request.consent_types,
                key=lambda item: item.value,
            ),
            delivery_status=request.delivery_status,
            expires_at=request.expires_at,
        )


class CompleteParentConsentRequest(BaseModel):
    """What a parent sends when they answer.

    ``grantedTypes`` is required and is one answer to one permission: all of
    the invitation's ``consentTypes`` for a yes, or an empty list for a no,
    which means the child cannot use Nevo. Say that before they answer. Some
    of them and not the rest is refused as ``permission_is_whole`` (422) and
    leaves the link as it was.

    An empty list (a no, or "not now") is recorded but does not use up the
    link and creates no account: the GET then answers status pending with
    declinedAt set, and the parent can come back to the same link and agree.
    A link is used up only once something is granted (S62).
    """

    model_config = CAMEL_CONFIG

    token: str = Field(min_length=32, max_length=512)
    granted_types: list[ConsentType] = Field(alias="grantedTypes")
    #: The parent's own answer for their child's date of birth. Compared with
    #: the school's rather than trusted, and never asked of the child.
    child_date_of_birth: date | None = Field(default=None, alias="childDateOfBirth")
    #: Mother, father, guardian. Part of the definition of a consent record.
    parent_relationship: str | None = Field(
        default=None,
        alias="parentRelationship",
        max_length=80,
    )
    #: The parent's name, as the parent writes it.
    #:
    #: Kept in preference to the school's version wherever both exist. The two
    #: will not always agree on spelling, and a name the data subject typed
    #: themselves is better evidence of who consented than one a third party
    #: transcribed off a roster.
    parent_name: str | None = Field(default=None, alias="parentName", max_length=255)


class ParentConsentCompletionResponse(BaseModel):
    model_config = CAMEL_CONFIG

    invitation_id: UUID
    parent_link_id: UUID
    parent_id: UUID | None = Field(
        description=(
            "The parent account, or null after a decline from a guardian who had "
            "none: granting nothing creates no account (S62)."
        )
    )
    student_id: UUID
    confirmed_types: list[ConsentType]
    #: Asked for and not granted. The screen can confirm both answers rather
    #: than leaving a refused one looking unanswered.
    declined_types: list[ConsentType] = []
    #: What comparing the parent's date of birth with the school's produced.
    #: `mismatch` means the child cannot start until the school settles it
    #: with the parent.
    age_check: AgeCheckState = AgeCheckState.AWAITING_PARENT
    completed_at: datetime
    receipt_sent_to: ParentContactMethod | None = None
    parent_account_created: bool = Field(
        default=True,
        alias="parentAccountCreated",
        description=(
            "Whether a parent account exists after this answer. False after a "
            "decline from a guardian who had no account. Not the same as being "
            "able to sign in: route on parentAccountReady."
        ),
    )
    parent_account_ready: bool = Field(
        default=False,
        alias="parentAccountReady",
        description=(
            "True only when the parent can sign in now: their account is active and "
            "not deactivated. Consent creates an invited parent identity, which "
            "becomes ready once the parent sets a password or verifies a one-time "
            "code; a returning parent whose account is already active is ready at once."
        ),
    )
    expires_at: datetime | None = Field(
        default=None,
        alias="expiresAt",
        description=(
            "When this link stops working, as it stands after the answer (S125). "
            "Consenting moves it to 30 days from consent."
        ),
    )

    @classmethod
    def from_completion(
        cls,
        completion: ParentConsentCompletion,
    ) -> "ParentConsentCompletionResponse":
        return cls(
            invitation_id=completion.invitation_id,
            parent_link_id=completion.parent_link_id,
            parent_id=completion.parent_id,
            student_id=completion.student_id,
            confirmed_types=sorted(
                completion.confirmed_types,
                key=lambda item: item.value,
            ),
            declined_types=sorted(
                completion.declined_types,
                key=lambda item: item.value,
            ),
            age_check=completion.age_check,
            completed_at=completion.completed_at,
            receipt_sent_to=completion.receipt_sent_to,
            parentAccountCreated=completion.parent_account_created,
            parentAccountReady=completion.parent_account_ready,
            expiresAt=completion.link_expires_at,
        )


class ParentLinkResponse(BaseModel):
    model_config = CAMEL_CONFIG

    id: UUID
    school_id: UUID
    student_id: UUID
    parent_id: UUID | None
    parent_name: str
    parent_contact: str
    contact_method: ParentContactMethod
    account_created: bool
    #: S31: as the guardian gave it (mother, father, guardian...); null if
    #: never given. The same values the student record's guardians carry.
    relationship: str | None = None
    #: S31: the guardian the school entered with the child (the oldest link).
    primary_contact: bool = False
    #: S31: the guardian's latest signed-in activity; null with no account.
    last_active_at: datetime | None = None

    @classmethod
    def from_link(
        cls, link: ParentLinkView, details: dict[UUID, GuardianInfo] | None = None
    ) -> "ParentLinkResponse":
        info = (details or {}).get(link.id)
        return cls(
            **asdict(link),
            relationship=info.relationship if info else None,
            primary_contact=info.primary_contact if info else False,
            last_active_at=info.last_active_at if info else None,
        )


async def _guardian_details(session: AsyncSession, student_id: UUID) -> dict[UUID, GuardianInfo]:
    return {item.parent_link_id: item for item in await guardian_details(session, student_id)}


class ParentConsentInvitationResponse(BaseModel):
    """Everything D01b must name before a parent can consent informedly."""

    model_config = ConfigDict(populate_by_name=True)

    invitation_id: UUID = Field(alias="invitationId")
    student_first_name: str = Field(alias="studentFirstName")
    school_name: str = Field(alias="schoolName")
    school_phone: str | None = Field(alias="schoolPhone")
    school_email: str | None = Field(alias="schoolEmail")
    parent_name: str = Field(alias="parentName")
    #: What the sign-in screen pre-fills.
    parent_contact: str = Field(alias="parentContact")
    parent_contact_method: ParentContactMethod = Field(alias="parentContactMethod")
    status: ConsentStatus
    consent_types: list[ConsentType] = Field(alias="consentTypes")
    expires_at: datetime = Field(alias="expiresAt")
    decided_at: datetime | None = Field(alias="decidedAt")
    declined_at: datetime | None = Field(
        default=None,
        alias="declinedAt",
        description=(
            'When this parent answered no or "not now" on this link, while status '
            "is still pending. The link stays usable, so offer the question again "
            "rather than a dead end. Null once they agree, or if they never declined."
        ),
    )
    parent_account_ready: bool = Field(
        alias="parentAccountReady",
        description=(
            "True only when this guardian can sign in now: an account that is "
            "active (a password set or a one-time code verified) and not "
            "deactivated. Send a ready parent to sign in; otherwise to set up "
            "their account. An invited account created by completing consent "
            "is not ready."
        ),
    )
    can_withdraw: bool = Field(
        default=True,
        alias="canWithdraw",
        description=(
            "Whether this guardian may withdraw consent from this link. False "
            "when another guardian gave it: only they can take it back, and "
            "the rights route refuses with 403 consent_belongs_to_another_guardian "
            "(S89). Leave Withdraw out when false."
        ),
    )
    age_check: AgeCheckState | None = Field(
        default=None,
        alias="ageCheck",
        description=(
            "Where the child's date of birth stands between the school and "
            "this parent, or null when no check has been raised. A parent "
            "arriving on a held child needs the recheck screen, not this form."
        ),
    )
    age_check_hold_reasons: list[str] = Field(
        default_factory=list,
        alias="ageCheckHoldReasons",
        description=(
            "Why it is held. enrolled_age_band_unavailable is a gap in the "
            "school's roster, not a disagreement between the two adults, so "
            "the two can be told apart."
        ),
    )

    @classmethod
    def from_invitation(
        cls,
        invitation: ParentInvitationView,
    ) -> "ParentConsentInvitationResponse":
        return cls(
            invitationId=invitation.invitation_id,
            studentFirstName=invitation.student_first_name,
            schoolName=invitation.school_name,
            schoolPhone=invitation.school_phone,
            schoolEmail=invitation.school_email,
            parentName=invitation.parent_name,
            parentContact=invitation.parent_contact,
            parentContactMethod=invitation.parent_contact_method,
            status=invitation.status,
            consentTypes=sorted(invitation.consent_types, key=lambda item: item.value),
            expiresAt=invitation.expires_at,
            decidedAt=invitation.decided_at,
            declinedAt=invitation.declined_at,
            parentAccountReady=invitation.parent_account_ready,
            canWithdraw=invitation.can_withdraw,
            ageCheck=invitation.age_check_state,
            ageCheckHoldReasons=list(invitation.age_check_hold_reasons),
        )


class ConsentAlreadyGivenDetail(BaseModel):
    """A dead link whose parent has already agreed (S5 R9): offer sign-in."""

    model_config = CAMEL_CONFIG

    code: str = Field(default="consent_already_given")
    message: str
    consent_types: list[ConsentType]
    confirmed_at: datetime
    parent_contact: str = Field(description="What the sign-in screen pre-fills.")
    parent_contact_method: ParentContactMethod
    parent_account_ready: bool = Field(
        description=(
            "Same meaning as on the token read: true sends them to sign in, false "
            "to sign in by one-time code, which sets their account up."
        )
    )
    expires_at: datetime | None = Field(
        default=None,
        description="When the link stops working, as it stands after consent (S125).",
    )


class ConsentWithdrawnDetail(BaseModel):
    """A dead link whose parent agreed and later withdrew (S90).

    Its own answer, so the page can say so truthfully: a fresh link would be
    refused (parent_already_refused), so it must not promise one.
    """

    model_config = CAMEL_CONFIG

    code: str = Field(default="consent_withdrawn")
    message: str
    consent_types: list[ConsentType]
    decided_at: datetime = Field(description="When the consent was withdrawn.")
    parent_contact: str = Field(description="What the sign-in screen pre-fills.")
    parent_contact_method: ParentContactMethod
    parent_account_ready: bool


class ConsentAlreadyGivenBody(BaseModel):
    detail: ConsentAlreadyGivenDetail | ConsentWithdrawnDetail


CONSENT_ALREADY_GIVEN_RESPONSE: dict[int | str, dict[str, object]] = {
    410: {
        "model": ConsentAlreadyGivenBody,
        "description": (
            "The link no longer works (used, expired, or replaced by a newer "
            "send). consent_already_given: everything it asked has been agreed; "
            "offer sign-in rather than 'ask your school for a new link'. "
            "consent_withdrawn: the parent agreed and later withdrew, with "
            "decidedAt; do not offer a fresh link."
        ),
    }
}


def consent_already_given_error(given: ConsentAlreadyGiven) -> HTTPException:
    if given.decision == "withdrawn":
        withdrawn = ConsentWithdrawnDetail(
            message="You withdrew consent for your child.",
            consent_types=sorted(given.consent_types, key=lambda item: item.value),
            decided_at=given.confirmed_at,
            parent_contact=given.parent_contact,
            parent_contact_method=given.parent_contact_method,
            parent_account_ready=given.parent_account_ready,
        )
        return HTTPException(
            status_code=status.HTTP_410_GONE,
            detail=withdrawn.model_dump(mode="json", by_alias=True),
        )
    detail = ConsentAlreadyGivenDetail(
        message="You have already given consent. Sign in to see your child's learning.",
        consent_types=sorted(given.consent_types, key=lambda item: item.value),
        confirmed_at=given.confirmed_at,
        parent_contact=given.parent_contact,
        parent_contact_method=given.parent_contact_method,
        parent_account_ready=given.parent_account_ready,
        expires_at=given.link_expires_at,
    )
    return HTTPException(
        status_code=status.HTTP_410_GONE,
        detail=detail.model_dump(mode="json", by_alias=True),
    )


class ConsentGateResponse(BaseModel):
    model_config = CAMEL_CONFIG

    student_id: UUID
    granted: bool
    blocked: bool = Field(description="True unless required processing consent is confirmed.")
    required_type: ConsentType
    status: ConsentStatus
    #: /me only: true for an adult, who needs nobody's consent. Left out for
    #: a school learner and for a /me learner under eighteen.
    not_required: bool | None = Field(default=None, exclude_if=lambda value: value is None)

    @classmethod
    def from_gate(cls, gate: ConsentGate) -> "ConsentGateResponse":
        return cls(**asdict(gate))


def get_consent_service(request: Request) -> ConsentService:
    service = getattr(request.app.state, "consent_service", None)
    if not isinstance(service, ConsentService):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "consent_service_unavailable",
                "message": "Consent services are temporarily unavailable.",
            },
        )
    return service


ConsentServiceDependency = Annotated[
    ConsentService,
    Depends(get_consent_service),
]
SencoDependency = Annotated[
    PermissionSnapshot,
    Depends(RequireScope(PermissionScope.SENCO)),
]

#: Asking a parent for consent, and seeing who a child's parents are.
#:
#: Roster *or* learning support, not learning support alone. A school's
#: founding admin is created with every scope except SENCO - deliberately,
#: because the deepest view of every child should be granted to somebody on
#: purpose rather than fall to whoever signed up. But requesting consent is
#: the first thing a new school has to do, and gating it on SENCO meant a
#: brand-new school could not ask a single parent for anything until it had
#: granted itself a scope it had been deliberately denied. Roster is the right
#: altitude: it is the scope that already covers classes, students and team.
ConsentRequesterDependency = Annotated[
    PermissionSnapshot,
    Depends(RequireAnyScope(PermissionScope.ROSTER, PermissionScope.SENCO)),
]


@router.post(
    "/consents/school-confirmations",
    response_model=list[ConsentRecordResponse],
)
async def confirm_consent_by_school(
    payload: SchoolConfirmationRequest,
    actor: SencoDependency,
    service: ConsentServiceDependency,
) -> list[ConsentRecordResponse]:
    try:
        records = await service.confirm_by_school(
            consent_actor(actor),
            student_id=payload.student_id,
            consent_types=frozenset(payload.consent_types),
            confirmed_via=payload.confirmed_via,
        )
    except ConsentError as error:
        raise public_consent_error(error) from error
    return [ConsentRecordResponse.from_record(record) for record in records]


@router.post(
    "/students/{student_id}/parent-consent-requests",
    response_model=QueuedParentConsentResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def request_parent_consent(
    student_id: UUID,
    payload: ParentConsentRequest,
    actor: ConsentRequesterDependency,
    service: ConsentServiceDependency,
) -> QueuedParentConsentResponse:
    try:
        queued = await service.request_parent_consent(
            consent_actor(actor),
            student_id=student_id,
            parent_name=payload.parent_name,
            parent_contact=payload.parent_contact,
            contact_method=payload.contact_method,
            consent_types=frozenset(payload.consent_types),
        )
    except ConsentError as error:
        raise public_consent_error(error) from error
    return QueuedParentConsentResponse.from_request(queued)


@router.post(
    "/students/{student_id}/parent-links/{parent_link_id}/consent-request/resend",
    response_model=QueuedParentConsentResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        404: {"description": "parent_link_not_found or student_not_found"},
        409: {
            "description": (
                "consent_already_given: nothing to ask; parent_already_refused: "
                "this parent said no and is not contacted again"
            )
        },
    },
)
async def resend_parent_consent(
    student_id: UUID,
    parent_link_id: UUID,
    actor: ConsentRequesterDependency,
    service: ConsentServiceDependency,
    payload: ResendParentConsentRequest | None = None,
) -> QueuedParentConsentResponse:
    """Send a guardian's consent request again, at any time (S61, L114).

    Uses the name and contact already on the link (GET .../parent-links gives
    the ids). The new link replaces any the parent has not answered, and is
    good for the usual thirty days.
    """

    try:
        queued = await service.resend_parent_consent(
            consent_actor(actor),
            student_id=student_id,
            parent_link_id=parent_link_id,
        )
    except ConsentError as error:
        raise public_consent_error(error) from error
    return QueuedParentConsentResponse.from_request(queued)


@router.post(
    "/consents/parent-consent-requests/bulk",
    response_model=list[BulkParentConsentResult],
    status_code=status.HTTP_207_MULTI_STATUS,
)
async def request_parent_consent_bulk(
    payload: BulkParentConsentRequest,
    actor: ConsentRequesterDependency,
    service: ConsentServiceDependency,
) -> list[BulkParentConsentResult]:
    """Queue many consent requests, preserving each child's own outcome."""

    results: list[BulkParentConsentResult] = []
    for item in payload.requests:
        try:
            queued = await service.request_parent_consent(
                consent_actor(actor),
                student_id=item.student_id,
                parent_name=item.parent_name,
                parent_contact=item.parent_contact,
                contact_method=item.contact_method,
                consent_types=frozenset(item.consent_types),
            )
            results.append(
                BulkParentConsentResult(
                    studentId=item.student_id,
                    queued=True,
                    request=QueuedParentConsentResponse.from_request(queued),
                )
            )
        except ConsentError as error:
            results.append(
                BulkParentConsentResult(
                    studentId=item.student_id,
                    queued=False,
                    errorCode=error.code,
                    errorMessage=error.public_message,
                )
            )
    return results


@router.post(
    "/consents/parent/complete",
    response_model=ParentConsentCompletionResponse,
    responses=CONSENT_ALREADY_GIVEN_RESPONSE,
)
async def complete_parent_consent(
    payload: CompleteParentConsentRequest,
    service: ConsentServiceDependency,
) -> ParentConsentCompletionResponse:
    try:
        completion = await service.complete_parent_consent(
            token=payload.token,
            granted_types=frozenset(payload.granted_types),
            child_date_of_birth=payload.child_date_of_birth,
            parent_relationship=payload.parent_relationship,
            parent_name=payload.parent_name,
        )
        if completion is None:
            given = await service.consent_already_given(token=payload.token)
            if given is not None:
                raise consent_already_given_error(given)
            raise InvalidConsentInvitationError
    except ConsentError as error:
        raise public_consent_error(error) from error
    return ParentConsentCompletionResponse.from_completion(completion)


@router.get(
    "/consents/parent/{token}",
    response_model=ParentConsentInvitationResponse,
    responses={
        404: {
            "description": "The consent link is unknown, revoked, or expired",
        },
        **CONSENT_ALREADY_GIVEN_RESPONSE,
    },
)
async def inspect_parent_consent(
    token: str,
    service: ConsentServiceDependency,
) -> ParentConsentInvitationResponse:
    """Resolve a parent's consent token into the screen it has to render.

    Unauthenticated by design - the token is the credential, exactly as it is
    for the join link. It is scoped to one child, so it reveals only the names
    the parent was already told in the message that carried it.
    """
    invitation = await service.parent_invitation(token=token)
    if invitation is None:
        given = await service.consent_already_given(token=token)
        if given is not None:
            raise consent_already_given_error(given)
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": InvalidConsentInvitationError.code,
                "message": InvalidConsentInvitationError.public_message,
            },
        )
    return ParentConsentInvitationResponse.from_invitation(invitation)


@router.get(
    "/students/{student_id}/parent-links",
    response_model=list[ParentLinkResponse],
)
async def list_parent_links(
    student_id: UUID,
    actor: ConsentRequesterDependency,
    service: ConsentServiceDependency,
    session: DatabaseSession,
) -> list[ParentLinkResponse]:
    try:
        links = await service.parent_links(
            consent_actor(actor),
            student_id=student_id,
        )
    except ConsentError as error:
        raise public_consent_error(error) from error
    details = await _guardian_details(session, student_id)
    return [ParentLinkResponse.from_link(link, details) for link in links]


class AddGuardianRequest(BaseModel):
    model_config = CAMEL_CONFIG

    first_name: str = Field(min_length=1, max_length=120)
    last_name: str = Field(min_length=1, max_length=120)
    email: str = Field(min_length=3, max_length=255)


@router.post(
    "/students/{student_id}/guardians",
    response_model=ParentLinkResponse,
    status_code=status.HTTP_201_CREATED,
    responses={
        400: {"description": "invalid_parent_contact"},
        404: {"description": "student_not_found"},
        409: {
            "description": (
                "guardian_already_linked: that email is already this learner's "
                "guardian; parent_account_conflict: it belongs to a staff or "
                "learner account"
            )
        },
    },
)
async def add_guardian(
    student_id: UUID,
    payload: AddGuardianRequest,
    actor: ConsentRequesterDependency,
    service: ConsentServiceDependency,
    session: DatabaseSession,
) -> ParentLinkResponse:
    """Add another guardian to a learner, with their own parent account (T18, D07d).

    It asks nobody to consent again and records no consent, so it works
    whether or not the learner's consent is confirmed, and never stands in
    for it. The guardian follows the child as a parent does but cannot
    withdraw them: only the guardian who gave a consent can. They sign in
    with a code sent to this email. Nothing is emailed to them by this call.
    """
    try:
        link = await service.add_guardian(
            consent_actor(actor),
            student_id=student_id,
            first_name=payload.first_name,
            last_name=payload.last_name,
            email=payload.email,
        )
    except ConsentError as error:
        raise public_consent_error(error) from error
    return ParentLinkResponse.from_link(link, await _guardian_details(session, student_id))


class ParentRightLogRow(BaseModel):
    """One entry in a school's record of rights parents have exercised."""

    model_config = ConfigDict(populate_by_name=True)

    id: UUID
    student_id: UUID = Field(alias="studentId")
    student_name: str = Field(alias="studentName")
    parent_id: UUID = Field(alias="parentId")
    parent_name: str = Field(alias="parentName")
    request_type: ParentRightType = Field(alias="requestType")
    reason_recorded: bool = Field(
        alias="reasonRecorded",
        description=(
            "Whether the parent gave a reason. The text itself is not served: "
            "it is free text a parent wrote about their own child, and listing "
            "it would disclose family circumstances to every admin who opens "
            "the screen."
        ),
    )
    status: str
    created_at: datetime = Field(alias="createdAt")
    resolved_at: datetime | None = Field(alias="resolvedAt")

    @classmethod
    def from_entry(cls, entry: ParentRightLogEntry) -> "ParentRightLogRow":
        return cls(
            id=entry.id,
            studentId=entry.student_id,
            studentName=entry.student_name,
            parentId=entry.parent_id,
            parentName=entry.parent_name,
            requestType=entry.request_type,
            reasonRecorded=entry.reason_recorded,
            status=entry.status,
            createdAt=entry.created_at,
            resolvedAt=entry.resolved_at,
        )


class ParentRightLogResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    entries: list[ParentRightLogRow]
    total: int
    limit: int
    offset: int
    #: How many requests are in each status, under the same studentId and
    #: requestType narrowing but not the status filter, so one read gives the
    #: Overview's findings count (S26). Statuses with none are absent.
    counts_by_status: dict[str, int] = Field(default_factory=dict, alias="countsByStatus")


@router.get("/consents/rights-log", response_model=ParentRightLogResponse)
async def parent_rights_log(
    actor: SencoDependency,
    service: ConsentServiceDependency,
    student_id: Annotated[UUID | None, Query(alias="studentId")] = None,
    request_type: Annotated[
        ParentRightType | None,
        Query(alias="requestType", description="Show only this kind of request."),
    ] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    status: Annotated[
        str | None,
        Query(
            max_length=32,
            description="Show only requests in this status, for example open.",
        ),
    ] = None,
) -> ParentRightLogResponse:
    """What parents have asked of this school, newest first.

    The requests were being recorded and never read back, so a school had no
    way to show what had been asked of it - which is the thing NDPA expects a
    school to be able to produce.
    """
    try:
        entries, total, counts_by_status = await service.parent_rights_log(
            consent_actor(actor),
            student_id=student_id,
            request_type=request_type,
            limit=limit,
            offset=offset,
            status=status,
        )
    except ConsentError as error:
        raise public_consent_error(error) from error
    return ParentRightLogResponse(
        entries=[ParentRightLogRow.from_entry(entry) for entry in entries],
        total=total,
        limit=min(max(limit, 1), 100),
        offset=max(offset, 0),
        countsByStatus=counts_by_status,
    )


@router.get(
    "/students/me/consent-gate",
    response_model=ConsentGateResponse,
)
async def my_consent_gate(
    principal: PrincipalDependency,
    service: ConsentServiceDependency,
    request: Request,
) -> ConsentGateResponse:
    """Whether this learner's required consent is in place.

    A /me learner has no school consent record: an adult needs nobody's
    consent, and one under eighteen has a guardian's (GET /me/consent). Asked
    here, the school answer would have said every /me learner was blocked, so
    a /me learner is answered from their own consent instead.
    """

    if principal.account_type == "individual":
        # Opened only here, so a school learner's gate never needs a database
        # session of its own: theirs is read through the consent service.
        async with get_session_factory(request)() as session:
            return await _individual_gate(session, principal.user_id)
    try:
        gate = await service.student_gate(principal)
    except ConsentError as error:
        raise public_consent_error(error) from error
    return ConsentGateResponse.from_gate(gate)


async def _individual_gate(session: AsyncSession, user_id: UUID) -> ConsentGateResponse:
    from nevo.consent import guardian
    from nevo.db.models.account import User

    learner = await session.get(User, user_id)
    if learner is None or learner.role.value != "student":
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail={"code": "student_required"})
    view = await guardian.consent_view(session, learner)
    granted = view.state in {"not_required", "granted"}
    return ConsentGateResponse(
        student_id=learner.id,
        granted=granted,
        blocked=not granted,
        required_type=REQUIRED_LEARNING_CONSENT,
        status=(
            ConsentStatus.CONFIRMED
            if granted
            else ConsentStatus.PENDING
            if view.guardian_contact
            else ConsentStatus.NOT_SENT
        ),
        not_required=True if view.state == "not_required" else None,
    )


async def require_learning_consent(
    principal: PrincipalDependency,
    service: ConsentServiceDependency,
) -> ConsentGate:
    try:
        return await service.require_student_consent(principal)
    except ConsentError as error:
        raise public_consent_error(error) from error


LearningConsentDependency = Annotated[
    ConsentGate,
    Depends(require_learning_consent),
]


async def require_learning_consent_if_student(
    request: Request,
    principal: PrincipalDependency,
) -> ConsentGate | None:
    """SCRUM-257: processing requires confirmed consent, not merely no withdrawal.

    Consent and account-management reads remain available so the learner can
    reach the explanation and the school can record consent. Other roles keep
    their separate authorisation checks.
    """

    if principal.account_type == "individual":
        # /me (ruling A). An adult needs no guardian; an under-18 has
        # everything except upload while consent is outstanding, and upload
        # checks it itself (nevo.consent.guardian). The route guard keeps an
        # individual off every route that has not been made to serve one.
        return None
    if principal.role != "student":
        # Teachers and admins share several of these endpoints and have their
        # own authorisation. A pupil's consent has nothing to say about them,
        # and their access should not depend on the consent service being up,
        # which is why it is only reached for a learner.
        return None
    service = get_consent_service(request)
    try:
        return await service.require_student_consent(principal)
    except ConsentError as error:
        raise public_consent_error(error) from error
    except Exception as error:
        raise HTTPException(
            503,
            detail={
                "code": "consent_service_unavailable",
                "message": "Consent could not be checked. Please try again later.",
            },
        ) from error


StudentLearningConsent = Annotated[
    ConsentGate | None,
    Depends(require_learning_consent_if_student),
]


def consent_actor(snapshot: PermissionSnapshot) -> ConsentActor:
    if snapshot.school_id is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "missing_school_context",
                "message": "A school context is required.",
            },
        )
    return ConsentActor(
        user_id=snapshot.user_id,
        school_id=snapshot.school_id,
    )


def public_consent_error(error: ConsentError) -> HTTPException:
    status_code = status.HTTP_400_BAD_REQUEST
    if isinstance(error, PermissionIsWholeError):
        status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    elif isinstance(error, ConsentUnavailableError):
        status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    elif isinstance(error, (StudentNotFoundError, ParentLinkNotFoundError)):
        status_code = status.HTTP_404_NOT_FOUND
    elif isinstance(
        error,
        (
            StudentConsentAccessError,
            ConsentRequiredError,
            ConsentWithdrawnError,
        ),
    ):
        status_code = status.HTTP_403_FORBIDDEN
    elif isinstance(
        error,
        (
            ParentAccountConflictError,
            ParentAlreadyRefusedError,
            ConsentAlreadyGivenError,
            GuardianAlreadyLinkedError,
        ),
    ):
        status_code = status.HTTP_409_CONFLICT
    return HTTPException(
        status_code=status_code,
        detail={
            "code": error.code,
            "message": error.public_message,
        },
    )


class WithdrawLinkResponse(BaseModel):
    """What a parent's withdraw link withdraws, and whether it still can (L40, T20)."""

    model_config = CAMEL_CONFIG

    consent_type: ConsentType
    student_id: UUID
    student_first_name: str | None
    stops_access: bool = Field(
        description="True when withdrawing this consent stops the child using Nevo."
    )
    state: WithdrawLinkState = Field(
        description=(
            "usable; used (single use, see usedAt); expired (seven days); "
            "already_withdrawn (withdrawn some other way first)."
        )
    )
    expires_at: datetime
    used_at: datetime | None = None
    request_id: UUID | None = Field(
        default=None,
        description="The rights-log entry the withdrawal made, on the POST that used it.",
    )
    #: S77: the school, as every parent page's dead ends and footer name it.
    school_name: str | None = None
    school_phone: str | None = None
    school_email: str | None = None
    #: S77: true when this parent has an account, so the page says "you can
    #: restore it yourself from your account" only when that is so.
    parent_account_ready: bool = False

    @classmethod
    def from_view(
        cls, view: WithdrawLinkView, *, request_id: UUID | None = None
    ) -> "WithdrawLinkResponse":
        return cls(
            consent_type=view.consent_type,
            student_id=view.student_id,
            student_first_name=view.student_first_name,
            stops_access=view.stops_access,
            state=view.state,
            expires_at=view.expires_at,
            used_at=view.used_at,
            request_id=request_id,
            school_name=view.school_name,
            school_phone=view.school_phone,
            school_email=view.school_email,
            parent_account_ready=view.parent_account_ready,
        )


class WithdrawLinkRequest(BaseModel):
    model_config = CAMEL_CONFIG

    reason: str | None = Field(default=None, max_length=1000)


WITHDRAW_LINK_NOT_FOUND = HTTPException(
    status_code=status.HTTP_404_NOT_FOUND,
    detail={"code": "withdraw_link_not_found", "message": "This link is not recognised."},
)
WITHDRAW_LINK_REFUSALS: dict[WithdrawLinkState, tuple[int, str, str]] = {
    WithdrawLinkState.USED: (
        status.HTTP_409_CONFLICT,
        "withdraw_link_used",
        "This link has already been used. Your choice was recorded.",
    ),
    WithdrawLinkState.EXPIRED: (
        status.HTTP_410_GONE,
        "withdraw_link_expired",
        "This link has expired. Sign in to withdraw from your account, or ask the school.",
    ),
    WithdrawLinkState.ALREADY_WITHDRAWN: (
        status.HTTP_409_CONFLICT,
        "consent_already_withdrawn",
        "This permission has already been withdrawn.",
    ),
}


@router.get(
    "/consents/withdraw-links/{token}",
    response_model=WithdrawLinkResponse,
    responses={404: {"description": "withdraw_link_not_found"}},
)
async def inspect_withdraw_link(
    token: str,
    service: ConsentServiceDependency,
    session: DatabaseSession,
) -> WithdrawLinkResponse:
    """Read a parent's withdraw link: what it withdraws, and its state.

    Unauthenticated: the token is the credential, as for the consent link.
    Answers 200 with state for any link we issued, so the page can say
    "already used" or "expired" rather than "not found".
    """

    found = await read_withdraw_link(
        session, token_digest=service.token_digest(token), now=service.now()
    )
    if found is None:
        raise WITHDRAW_LINK_NOT_FOUND
    return WithdrawLinkResponse.from_view(found[2])


@router.post(
    "/consents/withdraw-links/{token}",
    response_model=WithdrawLinkResponse,
    responses={
        404: {"description": "withdraw_link_not_found"},
        409: {"description": "withdraw_link_used, or consent_already_withdrawn"},
        410: {"description": "withdraw_link_expired: thirty days have passed"},
    },
)
async def use_parent_withdraw_link(
    token: str,
    service: ConsentServiceDependency,
    session: DatabaseSession,
    payload: WithdrawLinkRequest | None = None,
) -> WithdrawLinkResponse:
    """Withdraw the one consent this link names. Single use, thirty days (L40, 4 Dec).

    Does what withdrawing from the parent's account does: the consent is
    withdrawn, the child is suspended when it is the consent learning needs,
    the rights log records it against this link, and the school is not to
    ask this parent again.
    """

    outcome = await use_withdraw_link(
        session,
        token_digest=service.token_digest(token),
        reason=payload.reason if payload else None,
        now=service.now(),
    )
    if outcome is None:
        raise WITHDRAW_LINK_NOT_FOUND
    if not isinstance(outcome, WithdrawLinkUse):
        code, name, message = WITHDRAW_LINK_REFUSALS[outcome.state]
        raise HTTPException(
            status_code=code,
            detail={
                "code": name,
                "message": message,
                "usedAt": outcome.used_at.isoformat() if outcome.used_at else None,
            },
        )
    await session.commit()
    return WithdrawLinkResponse.from_view(outcome.view, request_id=outcome.request_id)
