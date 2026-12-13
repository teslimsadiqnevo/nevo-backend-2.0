from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from nevo.domain.accounts.vocabulary import (
    ConsentMethod,
    ConsentStatus,
    ConsentType,
    UserStatus,
)
from nevo.domain.consent.vocabulary import (
    AgeCheckState,
    ConsentConfirmationSource,
    ConsentDeliveryStatus,
    ParentContactMethod,
    ParentRightType,
)


@dataclass(frozen=True, slots=True)
class ConsentActor:
    user_id: UUID
    school_id: UUID


@dataclass(frozen=True, slots=True)
class ConsentRecordView:
    id: UUID
    student_id: UUID
    consent_type: ConsentType
    status: ConsentStatus
    confirmation_source: ConsentConfirmationSource | None
    confirmed_via: ConsentMethod | None
    confirmed_at: datetime | None


@dataclass(frozen=True, slots=True)
class ParentLinkView:
    id: UUID
    school_id: UUID
    student_id: UUID
    parent_id: UUID | None
    parent_name: str
    parent_contact: str
    contact_method: ParentContactMethod
    account_created: bool


@dataclass(frozen=True, slots=True)
class ParentRightLogEntry:
    """One right a parent exercised, for the school's own record.

    NDPA requires a school to be able to show what was asked of it and when.
    The parent's stated reason is deliberately reduced to whether one was
    given: it is free text a parent wrote about their own child, and a log
    that lists it turns a rights record into a disclosure of family
    circumstances to every admin who opens the screen.
    """

    id: UUID
    student_id: UUID
    student_name: str
    parent_id: UUID
    parent_name: str
    request_type: ParentRightType
    reason_recorded: bool
    status: str
    created_at: datetime
    resolved_at: datetime | None


@dataclass(frozen=True, slots=True)
class ParentConsentRequestDraft:
    invitation_id: UUID
    parent_link_id: UUID
    school_id: UUID
    student_id: UUID
    parent_name: str
    parent_contact: str
    contact_method: ParentContactMethod
    consent_types: frozenset[ConsentType]
    token_digest: str
    consent_url: str
    requested_by_user_id: UUID
    created_at: datetime
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class QueuedParentConsentRequest:
    invitation_id: UUID
    parent_link_id: UUID
    student_id: UUID
    consent_types: frozenset[ConsentType]
    delivery_status: ConsentDeliveryStatus
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class ParentConsentCompletion:
    invitation_id: UUID
    parent_link_id: UUID
    #: None when the parent granted nothing: a decline or "not now" creates
    #: no account, because there is nothing for them to sign in to (S62).
    parent_id: UUID | None
    student_id: UUID
    confirmed_types: frozenset[ConsentType]
    completed_at: datetime
    #: Asked for and not granted. A parent who ticks one box and not another
    #: has answered both, and the screen should be able to say so rather than
    #: showing the second as still outstanding.
    declined_types: frozenset[ConsentType] = frozenset()
    #: What comparing the parent's date of birth with the school's produced.
    age_check: AgeCheckState = AgeCheckState.AWAITING_PARENT
    #: Where the parent's copy was sent, so the page states a fact rather
    #: than a hope. None when we hold no contact to send one to.
    receipt_sent_to: ParentContactMethod | None = None
    #: Whether the parent can sign in now. False for the invited account
    #: consent creates; true when a returning parent's active account was
    #: reused.
    parent_account_ready: bool = False
    #: Whether a parent account exists for this guardian after the answer.
    #: False after a decline from a guardian who had none (S62).
    parent_account_created: bool = True
    #: When this link stops working, as it stands after the answer (S125):
    #: consenting moves it to 30 days from consent.
    link_expires_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class ConsentGate:
    """Whether a learner may proceed, and whether consent has been recorded.

    SCRUM-257 requires affirmative confirmed processing consent. ``granted``
    is true only then, and ``blocked`` is its inverse. The stored status still
    distinguishes withdrawal from consent that has not yet been confirmed.
    """

    student_id: UUID
    granted: bool
    blocked: bool
    required_type: ConsentType
    status: ConsentStatus


@dataclass(frozen=True, slots=True)
class ParentInvitationView:
    """What a parent may see before they decide, resolved from their token.

    Named for the child and the school on purpose. A consent screen that says
    "your child's school" has not told the parent which child or which school,
    and NDPA s.31 consent given against that is not informed.
    """

    invitation_id: UUID
    student_id: UUID
    student_first_name: str
    school_name: str
    school_phone: str | None
    school_email: str | None
    parent_name: str
    #: The address or number the school holds, so the setup screen can
    #: pre-fill "your email, from your school's records" rather than ask a
    #: parent to guess which one we have.
    parent_contact: str
    parent_contact_method: ParentContactMethod
    status: ConsentStatus
    consent_types: frozenset[ConsentType]
    expires_at: datetime
    decided_at: datetime | None
    #: When this link's parent last said no or "not now", while the answer
    #: still stands. The link stays usable, so they can come back and agree;
    #: None once they have, or if they never declined (S62).
    declined_at: datetime | None = None
    #: Whether this guardian has an account sign-in would accept right now
    #: (active, not deactivated), so a returning parent is sent to sign in
    #: rather than through setting a password they already have. A linked but
    #: invited account is not ready: it has no password and no verified code.
    parent_account_ready: bool = False
    #: Whether this link's guardian may withdraw: false when another guardian
    #: gave the consent, which only they can take back (S89).
    can_withdraw: bool = True
    #: Where the child's date of birth stands between the school and this
    #: parent, or None when no check has been raised. A parent arriving on a
    #: held child needs the recheck screen, not the consent form, and the
    #: token read was the only thing they had to route on.
    age_check_state: AgeCheckState | None = None
    #: Why it is held, when it is. enrolled_age_band_unavailable is a gap in
    #: the school's roster rather than a disagreement between the two adults,
    #: so a screen can say which of the two this is.
    age_check_hold_reasons: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ConsentAlreadyGiven:
    """A dead link whose question has already been answered yes (S5 R9).

    A parent who opens an old or replaced link after agreeing should be sent
    to sign in, not told to ask the school for a new link.
    """

    consent_types: frozenset[ConsentType]
    #: When it was decided: agreed, or for "withdrawn" when it was withdrawn.
    confirmed_at: datetime
    parent_contact: str
    parent_contact_method: ParentContactMethod
    parent_account_ready: bool
    #: "withdrawn": the parent agreed and later withdrew (S90), so the page
    #: says that rather than offering a fresh link the resend would refuse.
    decision: str = "given"
    #: When the link stops working (S125). Null once withdrawn.
    link_expires_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class ParentRightOutcome:
    request_id: UUID
    request_type: ParentRightType
    status: str
    reason_recorded: bool


@dataclass(frozen=True, slots=True)
class ParentAccount:
    """The account a parent can actually sign in with.

    ``contact`` is whatever their school holds - an email address or a phone
    number. The parent did not choose which, so the sign-in screen should ask
    for either rather than making them guess.
    """

    user_id: UUID
    contact: str
    contact_method: ParentContactMethod
    student_id: UUID
    already_active: bool


@dataclass(frozen=True, slots=True)
class ParentChildView:
    """One learner a signed-in parent is entitled to see."""

    student_id: UUID
    first_name: str | None
    last_name: str | None
    status: UserStatus
    school_id: UUID
    school_name: str
    #: The child's current classes, by name (S12). Every guardian sees them:
    #: what gates a guardian is consent, not the order they arrived in.
    class_names: tuple[str, ...] = ()
    #: Whether the child can open lessons: their account is active and the
    #: consent learning needs is confirmed (S12).
    lessons_open: bool = False
    #: The school's contact for the Help row (S80), as the token read gives.
    school_phone: str | None = None
    school_email: str | None = None
