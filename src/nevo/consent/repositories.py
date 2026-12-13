from datetime import date, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from nevo.consent.errors import (
    ConsentBelongsToAnotherGuardianError,
    GuardianAlreadyLinkedError,
    ParentAccountConflictError,
    ParentAlreadyRefusedError,
    StudentNotFoundError,
    may_withdraw,
)
from nevo.consent.expiry import already_refused
from nevo.consent.withdraw_links import issue_withdraw_link
from nevo.db.models.account import (
    Class,
    ConsentRecord,
    School,
    StudentClassEnrollment,
    User,
)
from nevo.db.models.billing import BillingContact
from nevo.db.models.consent import (
    ConsentInvitation,
    ConsentInvitationItem,
    ConsentNotificationOutbox,
    ParentLink,
)
from nevo.db.models.consent_assurance import AgeCheck
from nevo.db.models.product import ParentDataRequest
from nevo.delivery_failures import clear_delivery_failure
from nevo.domain.accounts.vocabulary import (
    AuthMethod,
    ConsentMethod,
    ConsentStatus,
    ConsentType,
    NotificationType,
    UserRole,
    UserStatus,
)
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
from nevo.domain.consent.vocabulary import (
    REQUIRED_LEARNING_CONSENT,
    AgeCheckState,
    ConsentConfirmationSource,
    ConsentDeliveryStatus,
    ConsentNotificationKind,
    ParentContactMethod,
    ParentRightType,
)
from nevo.notifications.dispatch import notify_each

#: How long a consented link stays open for the parent to set up an account,
#: counted from the day they consent (S36, Lydia 2 Dec).
ACCOUNT_SETUP_AFTER_CONSENT = timedelta(days=30)


def parent_can_sign_in(parent: User | None) -> bool:
    """Whether this parent account would be let in by sign-in today.

    The rule AuthService applies to a parent's one-time code sign-in, which
    every parent can use by email or SMS: the account is active and not
    deactivated. Password sign-in needs that too, plus a password. An
    invited stub, created when a parent completes consent, is neither until
    they set a password or verify a code. Email
    verification is not part of it; only individual accounts need that,
    and a parent's contact is the one their school entered.
    """
    return (
        parent is not None and parent.status is UserStatus.ACTIVE and parent.deactivated_at is None
    )


class SqlAlchemyConsentRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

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
        async with self._sessions.begin() as session:
            await self._require_student(
                session,
                school_id=school_id,
                student_id=student_id,
            )
            records: list[ConsentRecord] = []
            for consent_type in consent_types:
                record = await self._consent_for_update(
                    session,
                    student_id=student_id,
                    consent_type=consent_type,
                )
                if record is None:
                    record = ConsentRecord(
                        id=uuid4(),
                        subject_user_id=student_id,
                        consent_type=consent_type,
                    )
                    session.add(record)
                if record.status is ConsentStatus.PENDING:
                    record.status = ConsentStatus.CONFIRMED
                    record.confirmation_source = ConsentConfirmationSource.SCHOOL
                    record.confirmed_by_admin_id = confirmed_by_user_id
                    record.confirmed_by_parent_id = None
                    record.confirmed_via = confirmed_via
                    record.confirmed_at = confirmed_at
                    record.last_actor_user_id = confirmed_by_user_id
                    record.last_changed_at = confirmed_at
                    record.last_channel = confirmed_via.value
                records.append(record)
            await session.flush()
            return [self._consent_view(record) for record in records]

    async def create_parent_request(
        self,
        draft: ParentConsentRequestDraft,
    ) -> QueuedParentConsentRequest:
        try:
            async with self._sessions.begin() as session:
                await self._require_student(
                    session,
                    school_id=draft.school_id,
                    student_id=draft.student_id,
                )
                if await already_refused(
                    session,
                    student_id=draft.student_id,
                    parent_contact=draft.parent_contact,
                ):
                    raise ParentAlreadyRefusedError
                parent_link = await session.scalar(
                    select(ParentLink)
                    .where(
                        ParentLink.student_id == draft.student_id,
                        ParentLink.parent_contact == draft.parent_contact,
                        ParentLink.contact_method == draft.contact_method,
                    )
                    .with_for_update()
                )
                if parent_link is None:
                    parent_link = ParentLink(
                        id=draft.parent_link_id,
                        school_id=draft.school_id,
                        student_id=draft.student_id,
                        parent_name=draft.parent_name,
                        parent_contact=draft.parent_contact,
                        contact_method=draft.contact_method,
                        added_by_user_id=draft.requested_by_user_id,
                    )
                    session.add(parent_link)
                else:
                    parent_link.parent_name = draft.parent_name

                # UUID-only references do not give the unit of work a Python
                # relationship to order against, so persist each FK parent
                # before constructing its children.
                await session.flush()
                await session.execute(
                    update(ConsentInvitation)
                    .where(
                        ConsentInvitation.parent_link_id == parent_link.id,
                        ConsentInvitation.accepted_at.is_(None),
                        ConsentInvitation.revoked_at.is_(None),
                    )
                    .values(revoked_at=draft.created_at)
                )
                invitation = ConsentInvitation(
                    id=draft.invitation_id,
                    parent_link_id=parent_link.id,
                    school_id=draft.school_id,
                    student_id=draft.student_id,
                    token_digest=draft.token_digest,
                    requested_by_user_id=draft.requested_by_user_id,
                    created_at=draft.created_at,
                    expires_at=draft.expires_at,
                )
                session.add(invitation)
                await session.flush()
                for consent_type in draft.consent_types:
                    session.add(
                        ConsentInvitationItem(
                            invitation_id=invitation.id,
                            consent_type=consent_type,
                        )
                    )
                    await self._ensure_pending_record(
                        session,
                        student_id=draft.student_id,
                        consent_type=consent_type,
                    )
                session.add(
                    ConsentNotificationOutbox(
                        invitation_id=invitation.id,
                        contact_method=draft.contact_method,
                        destination=draft.parent_contact,
                        consent_url=draft.consent_url,
                    )
                )
                # The parent is emailed by the delivery worker. This is the
                # school's side of the same fact: somebody has to chase a
                # parent who does not reply, and until now nothing told them
                # there was anybody to chase.
                await _notify_school_of_pending_consent(
                    session,
                    school_id=draft.school_id,
                    student_id=draft.student_id,
                    parent_name=draft.parent_name,
                )
                # S53: a request for this child is queued now, so an
                # activation warning that it could not be is out of date.
                await clear_delivery_failure(
                    session, draft.school_id, kind="parent_request", user_id=draft.student_id
                )
                await session.flush()
                return QueuedParentConsentRequest(
                    invitation_id=invitation.id,
                    parent_link_id=parent_link.id,
                    student_id=draft.student_id,
                    consent_types=draft.consent_types,
                    delivery_status=ConsentDeliveryStatus.QUEUED,
                    expires_at=draft.expires_at,
                )
        except IntegrityError as error:
            raise ParentAccountConflictError from error

    async def complete_parent_request(
        self,
        *,
        token_digest: str,
        completed_at: datetime,
        granted_types: frozenset[ConsentType],
        withdraw_token_digest: str | None = None,
        withdraw_url: str | None = None,
        child_date_of_birth: date | None = None,
        parent_relationship: str | None = None,
        parent_name: str | None = None,
        notice_version: str | None = None,
    ) -> ParentConsentCompletion | None:
        try:
            async with self._sessions.begin() as session:
                invitation = await session.scalar(
                    select(ConsentInvitation)
                    .where(ConsentInvitation.token_digest == token_digest)
                    .with_for_update()
                )
                if (
                    invitation is None
                    or invitation.accepted_at is not None
                    or invitation.revoked_at is not None
                    or invitation.expires_at <= completed_at
                ):
                    return None

                parent_link = await session.scalar(
                    select(ParentLink)
                    .where(ParentLink.id == invitation.parent_link_id)
                    .with_for_update()
                )
                if parent_link is None:
                    return None
                consent_types = frozenset(
                    await session.scalars(
                        select(ConsentInvitationItem.consent_type).where(
                            ConsentInvitationItem.invitation_id == invitation.id
                        )
                    )
                )
                # Only what the parent actually ticked. Confirming everything
                # the school asked for, because the parent pressed one button,
                # is neither affirmative nor specific - and it is exactly how
                # a cross-border transfer gets consented to by accident.
                granted = consent_types & granted_types
                declined = consent_types - granted_types
                if not granted:
                    return await self._record_decline(
                        session,
                        invitation=invitation,
                        parent_link=parent_link,
                        declined=declined,
                        completed_at=completed_at,
                        child_date_of_birth=child_date_of_birth,
                    )
                parent = await self._parent_for_link(
                    session,
                    parent_link=parent_link,
                )
                await session.flush()
                confirmed_now: set[ConsentType] = set()
                declined_now: set[ConsentType] = set()
                for consent_type in granted:
                    record = await self._consent_for_update(
                        session,
                        student_id=invitation.student_id,
                        consent_type=consent_type,
                    )
                    if record is None:
                        record = ConsentRecord(
                            id=uuid4(),
                            subject_user_id=invitation.student_id,
                            consent_type=consent_type,
                        )
                        session.add(record)
                    if record.status is ConsentStatus.PENDING:
                        confirmed_now.add(consent_type)
                        record.status = ConsentStatus.CONFIRMED
                        record.confirmation_source = ConsentConfirmationSource.PARENT
                        record.confirmed_by_admin_id = None
                        record.confirmed_by_parent_id = parent.id
                        record.confirmed_via = ConsentMethod.DIGITAL
                        record.confirmed_at = completed_at
                        record.last_actor_user_id = parent.id
                        record.last_changed_at = completed_at
                        record.last_channel = ConsentMethod.DIGITAL.value
                        # The definition of a consent record asks for these
                        # two, and the digital route never carried either.
                        record.parent_relationship = parent_relationship
                        record.notice_version = notice_version
                        if parent_name and parent_name.strip():
                            # The parent's own spelling, kept in preference to
                            # the school's: the two will not always agree, and
                            # a name the data subject typed is better evidence
                            # of who consented than a transcribed one.
                            record.parent_name_on_form = parent_name.strip()
                for consent_type in declined:
                    # Asked and not granted is an answer. Left pending it
                    # looks like a parent who never replied, and the school
                    # chases somebody who already said no to this one.
                    refused = await self._ensure_pending_record(
                        session,
                        student_id=invitation.student_id,
                        consent_type=consent_type,
                    )
                    if refused.status in {ConsentStatus.PENDING, ConsentStatus.NOT_SENT}:
                        declined_now.add(consent_type)
                        refused.last_actor_user_id = parent.id
                        refused.last_changed_at = completed_at
                        refused.last_channel = ConsentMethod.DIGITAL.value
                age_check = await self._run_age_check(
                    session,
                    school_id=parent_link.school_id,
                    student_id=invitation.student_id,
                    parent_date_of_birth=child_date_of_birth,
                    now=completed_at,
                )

                parent_link.parent_id = parent.id
                parent_link.account_created = True
                parent_link.updated_at = completed_at
                invitation.accepted_at = completed_at
                invitation.declined_at = None
                # The parent sets up their account from this link after
                # consenting, so it stays open 30 days from the consent, not
                # only what was left of the 30 from sending: a parent who
                # consented on day 29 had one day (S36, Lydia 2 Dec).
                invitation.expires_at = max(
                    invitation.expires_at, completed_at + ACCOUNT_SETUP_AFTER_CONSENT
                )
                await session.execute(
                    update(ConsentNotificationOutbox)
                    .where(ConsentNotificationOutbox.invitation_id == invitation.id)
                    .values(consent_url="")
                )
                # The copy the consent page promises. Queued rather than sent
                # inline so a mail outage cannot fail a consent the parent has
                # already given.
                if confirmed_now:
                    receipt_link = ""
                    if withdraw_token_digest and withdraw_url and len(confirmed_now) == 1:
                        # One link withdraws one consent (L40); a request asks
                        # about one consent since S42, so one is granted here.
                        (withdrawable,) = confirmed_now
                        record_id = await session.scalar(
                            select(ConsentRecord.id).where(
                                ConsentRecord.subject_user_id == invitation.student_id,
                                ConsentRecord.consent_type == withdrawable,
                            )
                        )
                        if record_id is not None:
                            await issue_withdraw_link(
                                session,
                                consent_record_id=record_id,
                                parent_link_id=parent_link.id,
                                token_digest=withdraw_token_digest,
                                now=completed_at,
                            )
                            receipt_link = withdraw_url
                    session.add(
                        ConsentNotificationOutbox(
                            invitation_id=invitation.id,
                            contact_method=parent_link.contact_method,
                            destination=parent_link.parent_contact,
                            # A receipt's link, when it has one, is the
                            # withdraw link; the request's link is blanked.
                            consent_url=receipt_link,
                            kind=ConsentNotificationKind.RECEIPT,
                        )
                    )
                await session.flush()
                return ParentConsentCompletion(
                    invitation_id=invitation.id,
                    parent_link_id=parent_link.id,
                    parent_id=parent.id,
                    student_id=invitation.student_id,
                    confirmed_types=frozenset(confirmed_now),
                    declined_types=frozenset(declined_now),
                    age_check=age_check,
                    completed_at=completed_at,
                    receipt_sent_to=parent_link.contact_method if confirmed_now else None,
                    # A returning parent's account is reused and already
                    # usable; a new one is an invited stub until they set a
                    # password or verify a code.
                    parent_account_ready=parent_can_sign_in(parent),
                    link_expires_at=invitation.expires_at,
                )
        except IntegrityError as error:
            raise ParentAccountConflictError from error

    async def _record_decline(
        self,
        session: AsyncSession,
        *,
        invitation: ConsentInvitation,
        parent_link: ParentLink,
        declined: frozenset[ConsentType],
        completed_at: datetime,
        child_date_of_birth: date | None,
    ) -> ParentConsentCompletion:
        """A parent who granted nothing: a no, or "not now" (S62).

        Recorded, so the school stops chasing an unanswered request, but the
        link is not used up and no account is made: a parent who said no has
        nothing to sign in to, and one who said "not now" must be able to
        come back to the same link and agree. The records stay pending, which
        is what they are, and the GET reports declinedAt beside them.
        """

        parent_id = parent_link.parent_id
        declined_now: set[ConsentType] = set()
        for consent_type in declined:
            record = await self._ensure_pending_record(
                session,
                student_id=invitation.student_id,
                consent_type=consent_type,
            )
            if record.status in {ConsentStatus.PENDING, ConsentStatus.NOT_SENT}:
                declined_now.add(consent_type)
                record.last_actor_user_id = parent_id
                record.last_changed_at = completed_at
                record.last_channel = ConsentMethod.DIGITAL.value
        age_check = await self._run_age_check(
            session,
            school_id=parent_link.school_id,
            student_id=invitation.student_id,
            parent_date_of_birth=child_date_of_birth,
            now=completed_at,
        )
        invitation.declined_at = completed_at
        parent_link.updated_at = completed_at
        parent = await session.get(User, parent_id) if parent_id is not None else None
        await session.flush()
        return ParentConsentCompletion(
            invitation_id=invitation.id,
            parent_link_id=parent_link.id,
            parent_id=parent_id,
            student_id=invitation.student_id,
            confirmed_types=frozenset(),
            declined_types=frozenset(declined_now),
            age_check=age_check,
            completed_at=completed_at,
            receipt_sent_to=None,
            parent_account_ready=parent_can_sign_in(parent),
            parent_account_created=parent_id is not None,
            link_expires_at=invitation.expires_at,
        )

    async def activate_parent_account(
        self,
        *,
        token_digest: str,
        password_hash: str,
        now: datetime,
    ) -> ParentAccount | None:
        """Give the parent row that consent created a way to sign in.

        Consent already mints a parent user, linked to the child, in the
        invited state with no credential. Setting the password here is what
        turns it into an account, and the token is the authorisation: it was
        sent to that parent for that child.

        Idempotent in the sense that matters: an account that is already
        active is returned untouched rather than having its password reset by
        anyone holding an old link.
        """
        async with self._sessions.begin() as session:
            invitation = await session.scalar(
                select(ConsentInvitation).where(
                    ConsentInvitation.token_digest == token_digest,
                    ConsentInvitation.revoked_at.is_(None),
                )
            )
            if invitation is None or invitation.expires_at <= now:
                return None
            link = await session.get(ParentLink, invitation.parent_link_id)
            if link is None:
                return None

            parent = await self._parent_for_link(session, parent_link=link)
            await session.flush()
            link.parent_id = parent.id
            link.account_created = True
            link.updated_at = now
            contact = link.parent_contact.casefold()
            if parent.status is UserStatus.ACTIVE and parent.password_hash:
                return ParentAccount(
                    user_id=parent.id,
                    contact=parent.email or parent.login_identifier or contact,
                    contact_method=link.contact_method,
                    student_id=link.student_id,
                    already_active=True,
                )
            if link.contact_method is ParentContactMethod.EMAIL:
                parent.email = parent.email or contact
            else:
                parent.login_identifier = parent.login_identifier or contact
            parent.auth_method = AuthMethod.EMAIL_PASSWORD
            parent.password_hash = password_hash
            parent.status = UserStatus.ACTIVE
            parent.deactivated_at = None
            await session.flush()
            return ParentAccount(
                user_id=parent.id,
                contact=contact,
                contact_method=link.contact_method,
                student_id=link.student_id,
                already_active=False,
            )

    async def parent_for_login(
        self,
        *,
        contact: str,
        token_digest: str | None,
        now: datetime | None = None,
    ) -> ParentAccount | None:
        """Find the parent a sign-in code should go to.

        With a consent token this is the parent that token was sent to, and
        the contact must be the one the school entered - a token holder cannot
        redirect a code to an address of their choosing. Without one, it is
        whichever parent already holds that contact.

        Returns None when nothing matches. The caller answers identically
        either way.

        A token works for as long as the token read does, and no longer
        (S36): once GET /consents/parent/{token} answers 404, the token can
        no longer activate the invited account either. An expired, revoked
        or unknown token falls back to the no-token lookup, so a parent who
        already has an account still gets their code.
        """
        wanted = contact.strip().casefold()
        async with self._sessions.begin() as session:
            invitation: ConsentInvitation | None = None
            if token_digest is not None:
                invitation = await session.scalar(
                    select(ConsentInvitation).where(
                        ConsentInvitation.token_digest == token_digest,
                        ConsentInvitation.revoked_at.is_(None),
                    )
                )
                if invitation is not None and now is not None and invitation.expires_at <= now:
                    invitation = None
            if invitation is not None:
                link = await session.get(ParentLink, invitation.parent_link_id)
                if link is None or link.parent_contact.strip().casefold() != wanted:
                    return None
                parent = await self._parent_for_link(session, parent_link=link)
                await session.flush()
                link.parent_id = parent.id
                link.account_created = True
                # The code is the credential now, so the account is usable the
                # moment it is verified rather than waiting on a password.
                parent.status = UserStatus.ACTIVE
                parent.deactivated_at = None
                if link.contact_method is ParentContactMethod.EMAIL:
                    parent.email = parent.email or wanted
                else:
                    parent.login_identifier = parent.login_identifier or wanted
                return ParentAccount(
                    user_id=parent.id,
                    contact=wanted,
                    contact_method=link.contact_method,
                    student_id=link.student_id,
                    already_active=False,
                )
            row = (
                await session.execute(
                    select(User, ParentLink.contact_method)
                    .join(ParentLink, ParentLink.parent_id == User.id)
                    .where(
                        User.role == UserRole.PARENT_GUARDIAN,
                        User.status != UserStatus.DEACTIVATED,
                        or_(
                            func.lower(User.email) == wanted,
                            func.lower(User.login_identifier) == wanted,
                        ),
                    )
                    .limit(1)
                )
            ).first()
            if row is not None and row[0].status is UserStatus.INVITED:
                # S71: a parent who consented by a link that has since expired
                # or been replaced. Only the token path used to make them
                # active, so they were sent a code sign-in then refused. Their
                # own confirmed consent is what the token proved, so it does
                # the same here; an invited parent who agreed to nothing stays
                # invited.
                agreed = await session.scalar(
                    select(ConsentRecord.id)
                    .where(
                        ConsentRecord.confirmed_by_parent_id == row[0].id,
                        ConsentRecord.status == ConsentStatus.CONFIRMED,
                    )
                    .limit(1)
                )
                if agreed is not None:
                    row[0].status = UserStatus.ACTIVE
                    row[0].deactivated_at = None
                    await session.execute(
                        update(ParentLink)
                        .where(ParentLink.parent_id == row[0].id)
                        .values(account_created=True)
                    )
        if row is None:
            return None
        parent, contact_method = row
        return ParentAccount(
            user_id=parent.id,
            contact=wanted,
            contact_method=contact_method,
            student_id=parent.id,
            already_active=True,
        )

    async def children_for_parent(self, parent_id: UUID) -> list[ParentChildView]:
        """The children this parent is linked to, and nobody else's.

        Every parent-facing read starts here: the link table is the only thing
        that says which learners are theirs.
        """
        async with self._sessions() as session:
            rows = (
                await session.execute(
                    select(
                        ParentLink.student_id,
                        User.first_name,
                        User.last_name,
                        User.status,
                        ParentLink.school_id,
                        School.name,
                        BillingContact.phone,
                        BillingContact.email,
                    )
                    .join(User, User.id == ParentLink.student_id)
                    .join(School, School.id == ParentLink.school_id)
                    # S80: the same school contact the token read gives.
                    .outerjoin(BillingContact, BillingContact.id == School.billing_contact_id)
                    .where(ParentLink.parent_id == parent_id)
                    .order_by(User.first_name, User.last_name)
                )
            ).all()
            ids = [row[0] for row in rows]
            classes: dict[UUID, list[str]] = {}
            consented: set[UUID] = set()
            if ids:
                for student_id, class_name in await session.execute(
                    select(StudentClassEnrollment.student_id, Class.name)
                    .join(Class, Class.id == StudentClassEnrollment.class_id)
                    .where(
                        StudentClassEnrollment.student_id.in_(ids),
                        Class.archived_at.is_(None),
                    )
                    .order_by(Class.name)
                ):
                    classes.setdefault(student_id, []).append(class_name)
                consented = set(
                    await session.scalars(
                        select(ConsentRecord.subject_user_id).where(
                            ConsentRecord.subject_user_id.in_(ids),
                            ConsentRecord.consent_type == REQUIRED_LEARNING_CONSENT,
                            ConsentRecord.status == ConsentStatus.CONFIRMED,
                        )
                    )
                )
        return [
            ParentChildView(
                student_id=student_id,
                first_name=first_name,
                last_name=last_name,
                status=status,
                school_id=school_id,
                school_name=school_name,
                class_names=tuple(classes.get(student_id, ())),
                lessons_open=status is UserStatus.ACTIVE and student_id in consented,
                school_phone=school_phone,
                school_email=school_email,
            )
            for (
                student_id,
                first_name,
                last_name,
                status,
                school_id,
                school_name,
                school_phone,
                school_email,
            ) in rows
        ]

    async def parent_links(
        self,
        *,
        school_id: UUID,
        student_id: UUID,
    ) -> list[ParentLinkView]:
        async with self._sessions() as session:
            await self._require_student(
                session,
                school_id=school_id,
                student_id=student_id,
                lock=False,
            )
            links = list(
                await session.scalars(
                    select(ParentLink)
                    .where(
                        ParentLink.school_id == school_id,
                        ParentLink.student_id == student_id,
                    )
                    .order_by(ParentLink.parent_name)
                )
            )
        return [self._parent_link_view(link) for link in links]

    async def add_guardian(
        self,
        *,
        school_id: UUID,
        student_id: UUID,
        name: str,
        email: str,
        added_by_user_id: UUID | None = None,
    ) -> ParentLinkView:
        """Link another guardian to a learner, with their own parent account.

        D07d (T18): it asks nobody to consent again and touches no consent
        record, so it neither gives nor stands in for the consent a learner
        still needs. The guardian cannot withdraw the child, because a consent
        is withdrawn only by the guardian who gave it. The account is active
        at once: the parent sign-in code is its credential, as it is for a
        parent who arrives by a consent link.
        """
        async with self._sessions.begin() as session:
            await self._require_student(session, school_id=school_id, student_id=student_id)
            existing = await session.scalar(
                select(ParentLink.id).where(
                    ParentLink.student_id == student_id,
                    func.lower(ParentLink.parent_contact) == email,
                    ParentLink.contact_method == ParentContactMethod.EMAIL,
                )
            )
            if existing is not None:
                raise GuardianAlreadyLinkedError
            link = ParentLink(
                id=uuid4(),
                school_id=school_id,
                student_id=student_id,
                parent_name=name,
                parent_contact=email,
                contact_method=ParentContactMethod.EMAIL,
                added_by_user_id=added_by_user_id,
            )
            session.add(link)
            await session.flush()
            parent = await self._parent_for_link(session, parent_link=link)
            if parent.status is UserStatus.INVITED:
                parent.status = UserStatus.ACTIVE
            await session.flush()
            link.parent_id = parent.id
            link.account_created = True
            await session.flush()
            return self._parent_link_view(link)

    async def parent_rights_log(
        self,
        *,
        school_id: UUID,
        student_id: UUID | None,
        request_type: ParentRightType | None,
        limit: int,
        offset: int,
        status: str | None = None,
    ) -> tuple[list[ParentRightLogEntry], int, dict[str, int]]:
        """What parents have asked of this school, newest first.

        Also the count by status under the same narrowing, the status filter
        aside, so the Overview's findings count is one read rather than a walk
        through every page (S26).
        """

        student = aliased(User)
        parent = aliased(User)
        conditions = [student.school_id == school_id]
        if student_id is not None:
            conditions.append(ParentDataRequest.student_id == student_id)
        if request_type is not None:
            conditions.append(ParentDataRequest.request_type == request_type.value)
        unfiltered = (
            select(ParentDataRequest.status, func.count(ParentDataRequest.id))
            .join(student, student.id == ParentDataRequest.student_id)
            .join(parent, parent.id == ParentDataRequest.parent_id)
            .where(*conditions)
            .group_by(ParentDataRequest.status)
        )
        if status is not None:
            conditions.append(ParentDataRequest.status == status)
        base = (
            select(ParentDataRequest, student, parent)
            .join(student, student.id == ParentDataRequest.student_id)
            .join(parent, parent.id == ParentDataRequest.parent_id)
            .where(*conditions)
        )
        async with self._sessions() as session:
            rows = (
                await session.execute(
                    base.order_by(
                        ParentDataRequest.created_at.desc(),
                        ParentDataRequest.id.desc(),
                    )
                    .limit(limit)
                    .offset(offset)
                )
            ).all()
            total = await session.scalar(
                base.with_only_columns(func.count(ParentDataRequest.id)).order_by(None)
            )
            by_status = {
                str(row_status): int(count)
                for row_status, count in (await session.execute(unfiltered)).all()
            }
        return [_rights_log_entry(*row) for row in rows], int(total or 0), by_status

    async def request_origin(self, invitation_id: UUID) -> tuple[UUID, UUID] | None:
        async with self._sessions() as session:
            row = (
                await session.execute(
                    select(
                        ConsentInvitation.school_id, ConsentInvitation.requested_by_user_id
                    ).where(ConsentInvitation.id == invitation_id)
                )
            ).first()
        if row is None or row[0] is None or row[1] is None:
            return None
        return row[0], row[1]

    async def has_confirmed_consent(
        self,
        *,
        student_id: UUID,
        consent_type: ConsentType,
    ) -> bool:
        async with self._sessions() as session:
            record_id = await session.scalar(
                select(ConsentRecord.id)
                .where(
                    ConsentRecord.subject_user_id == student_id,
                    ConsentRecord.consent_type == consent_type,
                    ConsentRecord.status == ConsentStatus.CONFIRMED,
                )
                .limit(1)
            )
        return record_id is not None

    async def consent_status(
        self,
        *,
        student_id: UUID,
        consent_type: ConsentType,
    ) -> ConsentStatus:
        """The stored status, so a withdrawal is not reported as pending.

        A learner who was never asked and a learner whose parent withdrew both
        fail the gate, but the screens they need are opposite: one is a
        reminder to the school, the other is a suspension notice.
        """
        async with self._sessions() as session:
            status = await session.scalar(
                select(ConsentRecord.status)
                .where(
                    ConsentRecord.subject_user_id == student_id,
                    ConsentRecord.consent_type == consent_type,
                )
                .limit(1)
            )
        return status or ConsentStatus.NOT_SENT

    async def ensure_pending(
        self,
        *,
        student_id: UUID,
        consent_types: frozenset[ConsentType],
    ) -> None:
        async with self._sessions.begin() as session:
            student = await session.scalar(
                select(User.id)
                .where(
                    User.id == student_id,
                    User.role == UserRole.STUDENT,
                )
                .with_for_update()
            )
            if student is None:
                raise StudentNotFoundError
            for consent_type in consent_types:
                await self._ensure_pending_record(
                    session,
                    student_id=student_id,
                    consent_type=consent_type,
                )

    async def parent_invitation(
        self,
        *,
        token_digest: str,
        now: datetime,
    ) -> ParentInvitationView | None:
        """Resolve a parent's token into the details their screen must name.

        Returns None for a link that is unknown, revoked, or expired. An
        accepted link still resolves: a parent who already decided needs to
        arrive at the state of that decision, not at the question again.
        """
        async with self._sessions() as session:
            invitation = await session.scalar(
                select(ConsentInvitation).where(
                    ConsentInvitation.token_digest == token_digest,
                    ConsentInvitation.revoked_at.is_(None),
                )
            )
            if invitation is None or invitation.expires_at <= now:
                return None

            row = (
                await session.execute(
                    select(
                        User.first_name,
                        School.name,
                        BillingContact.phone,
                        BillingContact.email,
                    )
                    .select_from(ConsentInvitation)
                    .join(User, User.id == ConsentInvitation.student_id)
                    .join(School, School.id == ConsentInvitation.school_id)
                    .outerjoin(
                        BillingContact,
                        BillingContact.id == School.billing_contact_id,
                    )
                    .where(ConsentInvitation.id == invitation.id)
                )
            ).first()
            if row is None:
                return None
            student_first_name, school_name, school_phone, school_email = row

            parent_link = await session.get(ParentLink, invitation.parent_link_id)
            parent_user = (
                await session.get(User, parent_link.parent_id)
                if parent_link is not None and parent_link.parent_id is not None
                else None
            )
            consent_types = frozenset(
                await session.scalars(
                    select(ConsentInvitationItem.consent_type).where(
                        ConsentInvitationItem.invitation_id == invitation.id
                    )
                )
            )
            # The answer to what this link asked. Since S42 a link asks one
            # thing; reading data processing's record for a cross-border link
            # showed the parent a decision they had not made on it.
            asked = (
                REQUIRED_LEARNING_CONSENT
                if REQUIRED_LEARNING_CONSENT in consent_types or not consent_types
                else min(consent_types, key=lambda item: item.value)
            )
            record = (
                await session.execute(
                    select(ConsentRecord.status, ConsentRecord.last_changed_at).where(
                        ConsentRecord.subject_user_id == invitation.student_id,
                        ConsentRecord.consent_type == asked,
                    )
                )
            ).first()
            # S89: Withdraw is offered only to a guardian the token route
            # would let use it, by the same rule.
            learning_given_by = await session.scalar(
                select(ConsentRecord.confirmed_by_parent_id).where(
                    ConsentRecord.subject_user_id == invitation.student_id,
                    ConsentRecord.consent_type == REQUIRED_LEARNING_CONSENT,
                    ConsentRecord.status != ConsentStatus.WITHDRAWN,
                )
            )
            # A parent arriving on a held child needs the recheck screen, not
            # the consent form, and this read was the only thing they had to
            # route on. None means no check has been raised.
            age_check = (
                await session.execute(
                    select(AgeCheck.state, AgeCheck.hold_reasons).where(
                        AgeCheck.student_id == invitation.student_id
                    )
                )
            ).first()

        # The record's own status, and nothing else. Accepted-and-pending used
        # to be promoted to CONFIRMED, which turned a parent's "no" into a
        # consent on their own screen (S62).
        status = record[0] if record is not None else ConsentStatus.PENDING
        decided_at = record[1] if record is not None else None
        return ParentInvitationView(
            invitation_id=invitation.id,
            student_id=invitation.student_id,
            student_first_name=student_first_name or "your child",
            school_name=school_name,
            school_phone=school_phone,
            school_email=school_email,
            # Blank as well as absent. A guardian who came off a roster may
            # have no name against them, and "Hello," with nothing after it is
            # worse than not using a name at all.
            parent_name=(
                (parent_link.parent_name or "").strip() or "Parent or guardian"
                if parent_link
                else "Parent or guardian"
            ),
            parent_contact=parent_link.parent_contact if parent_link else "",
            parent_contact_method=(
                parent_link.contact_method if parent_link else ParentContactMethod.EMAIL
            ),
            status=status,
            consent_types=consent_types,
            expires_at=invitation.expires_at,
            decided_at=decided_at if status is not ConsentStatus.PENDING else None,
            declined_at=invitation.declined_at if status is ConsentStatus.PENDING else None,
            # Not parent_id alone: completing consent links an invited stub
            # that has no way in yet, and a parent sent to sign in with it
            # is refused (S36). Ready means the sign-in rule would let them.
            parent_account_ready=parent_can_sign_in(parent_user),
            can_withdraw=may_withdraw(
                learning_given_by, parent_link.parent_id if parent_link else None
            ),
            age_check_state=age_check[0] if age_check is not None else None,
            age_check_hold_reasons=tuple(age_check[1] or ()) if age_check is not None else (),
        )

    async def consent_already_given(
        self,
        *,
        token_digest: str,
    ) -> ConsentAlreadyGiven | None:
        """Whether everything this link asked has been agreed, by anyone's link.

        For S5 R9: a link that expired or was replaced by a resend, opened by
        a parent who has already consented. Any state of the invitation, since
        the caller asks only after the link was refused.
        """
        async with self._sessions() as session:
            invitation = await session.scalar(
                select(ConsentInvitation).where(ConsentInvitation.token_digest == token_digest)
            )
            if invitation is None:
                return None
            consent_types = frozenset(
                await session.scalars(
                    select(ConsentInvitationItem.consent_type).where(
                        ConsentInvitationItem.invitation_id == invitation.id
                    )
                )
            )
            if not consent_types:
                return None
            withdrawn = (
                await session.execute(
                    select(
                        func.max(
                            func.coalesce(ConsentRecord.last_changed_at, ConsentRecord.updated_at)
                        )
                    ).where(
                        ConsentRecord.subject_user_id == invitation.student_id,
                        ConsentRecord.consent_type.in_(consent_types),
                        ConsentRecord.status == ConsentStatus.WITHDRAWN,
                    )
                )
            ).scalar()
            if withdrawn is not None:
                link = await session.get(ParentLink, invitation.parent_link_id)
                if link is None:
                    return None
                parent = await session.get(User, link.parent_id) if link.parent_id else None
                return ConsentAlreadyGiven(
                    consent_types=consent_types,
                    confirmed_at=withdrawn,
                    parent_contact=link.parent_contact,
                    parent_contact_method=link.contact_method,
                    parent_account_ready=parent_can_sign_in(parent),
                    decision="withdrawn",
                )
            confirmed = (
                await session.execute(
                    select(ConsentRecord.consent_type, ConsentRecord.confirmed_at).where(
                        ConsentRecord.subject_user_id == invitation.student_id,
                        ConsentRecord.consent_type.in_(consent_types),
                        ConsentRecord.status == ConsentStatus.CONFIRMED,
                    )
                )
            ).all()
            if {row[0] for row in confirmed} != consent_types:
                return None
            link = await session.get(ParentLink, invitation.parent_link_id)
            if link is None:
                return None
            parent = await session.get(User, link.parent_id) if link.parent_id else None
        confirmed_at = max(
            (row[1] for row in confirmed if row[1] is not None),
            default=invitation.accepted_at or invitation.created_at,
        )
        return ConsentAlreadyGiven(
            consent_types=consent_types,
            confirmed_at=confirmed_at,
            parent_contact=link.parent_contact,
            parent_contact_method=link.contact_method,
            parent_account_ready=parent_can_sign_in(parent),
            link_expires_at=invitation.expires_at,
        )

    async def exercise_parent_right(
        self,
        *,
        token_digest: str,
        request_type: ParentRightType,
        reason: str | None,
        now: datetime,
    ) -> ParentRightOutcome | None:
        """Record a right the parent exercised against their own child.

        The token is the authorisation: it was sent to that parent, for that
        child. Withdrawal both suspends the learner and moves the consent
        record, so the gate and the roster agree about what happened.
        """
        async with self._sessions.begin() as session:
            invitation = await session.scalar(
                select(ConsentInvitation).where(
                    ConsentInvitation.token_digest == token_digest,
                    ConsentInvitation.revoked_at.is_(None),
                )
            )
            if invitation is None or invitation.expires_at <= now:
                return None
            link = await session.get(ParentLink, invitation.parent_link_id)
            if link is None:
                return None
            if request_type is ParentRightType.WITHDRAW_CONSENT:
                # S89: a link held by a second guardian, or forwarded to
                # someone, used to switch the child off whoever had given
                # the consent. Checked before anything is written. A link
                # with no account behind it cannot be the one that gave it.
                given_by = await session.scalar(
                    select(ConsentRecord.confirmed_by_parent_id).where(
                        ConsentRecord.subject_user_id == link.student_id,
                        ConsentRecord.consent_type == REQUIRED_LEARNING_CONSENT,
                        ConsentRecord.status != ConsentStatus.WITHDRAWN,
                    )
                )
                if not may_withdraw(given_by, link.parent_id):
                    raise ConsentBelongsToAnotherGuardianError
            parent_id = link.parent_id
            if parent_id is None:
                # A parent who never completed the link still holds rights over
                # their child's data, so create the account the link implies
                # rather than turning them away.
                parent = await self._parent_for_link(session, parent_link=link)
                await session.flush()
                link.parent_id = parent.id
                # ck_parent_links_account_created_matches_parent: the flag and
                # the id have to move together.
                link.account_created = True
                link.updated_at = now
                parent_id = parent.id

            request = ParentDataRequest(
                student_id=link.student_id,
                parent_id=parent_id,
                request_type=request_type.value,
                reason=reason,
            )
            session.add(request)

            if request_type is ParentRightType.WITHDRAW_CONSENT:
                student = await session.get(User, link.student_id)
                if student is not None:
                    student.status = UserStatus.DEACTIVATED
                    student.deactivated_at = now
                consent = await self._ensure_pending_record(
                    session,
                    student_id=link.student_id,
                    consent_type=REQUIRED_LEARNING_CONSENT,
                )
                if consent.status is not ConsentStatus.WITHDRAWN:
                    consent.status = ConsentStatus.WITHDRAWN
                    consent.last_actor_user_id = parent_id
                    consent.last_changed_at = now
                    consent.last_channel = "parent_portal"
                from nevo.consent.parent_notices import queue_withdrawal_notice

                await queue_withdrawal_notice(
                    session, student_id=link.student_id, parent_id=parent_id
                )
            await session.flush()
            return ParentRightOutcome(
                request_id=request.id,
                request_type=request_type,
                status=request.status,
                reason_recorded=bool(reason),
            )

    @staticmethod
    async def _run_age_check(
        session: AsyncSession,
        *,
        school_id: UUID,
        student_id: UUID,
        parent_date_of_birth: date | None,
        now: datetime,
    ) -> AgeCheckState:
        from nevo.consent.age_assurance import record_parent_date

        return await record_parent_date(
            session,
            school_id=school_id,
            student_id=student_id,
            born=parent_date_of_birth,
            now=now,
        )

    @staticmethod
    async def _require_student(
        session: AsyncSession,
        *,
        school_id: UUID,
        student_id: UUID,
        lock: bool = True,
    ) -> None:
        statement = select(User.id).where(
            User.id == student_id,
            User.school_id == school_id,
            User.role == UserRole.STUDENT,
            User.status != UserStatus.DEACTIVATED,
        )
        if lock:
            statement = statement.with_for_update()
        if await session.scalar(statement) is None:
            raise StudentNotFoundError

    @staticmethod
    async def _consent_for_update(
        session: AsyncSession,
        *,
        student_id: UUID,
        consent_type: ConsentType,
    ) -> ConsentRecord | None:
        record: ConsentRecord | None = await session.scalar(
            select(ConsentRecord)
            .where(
                ConsentRecord.subject_user_id == student_id,
                ConsentRecord.consent_type == consent_type,
            )
            .with_for_update()
        )
        return record

    @classmethod
    async def _ensure_pending_record(
        cls,
        session: AsyncSession,
        *,
        student_id: UUID,
        consent_type: ConsentType,
    ) -> ConsentRecord:
        existing = await cls._consent_for_update(
            session,
            student_id=student_id,
            consent_type=consent_type,
        )
        if existing is not None:
            return existing
        record = ConsentRecord(
            id=uuid4(),
            subject_user_id=student_id,
            consent_type=consent_type,
        )
        session.add(record)
        return record

    @staticmethod
    async def _parent_for_link(
        session: AsyncSession,
        *,
        parent_link: ParentLink,
    ) -> User:
        if parent_link.parent_id is not None:
            linked_parent = await session.scalar(
                select(User).where(User.id == parent_link.parent_id).with_for_update()
            )
            if linked_parent is None:
                raise ParentAccountConflictError
            return linked_parent

        contact = parent_link.parent_contact.casefold()
        by_email = parent_link.contact_method is ParentContactMethod.EMAIL
        # Match on whichever contact the school holds. Without this, a parent
        # reached by SMS about a second child got a second account, and each
        # one could see only one of their children.
        parent = await session.scalar(
            select(User)
            .where(
                User.school_id == parent_link.school_id,
                func.lower(User.email) == contact
                if by_email
                else func.lower(User.login_identifier) == contact,
            )
            .with_for_update()
            .limit(1)
        )
        if parent is not None and parent.role is not UserRole.PARENT_GUARDIAN:
            raise ParentAccountConflictError
        if parent is None:
            parent = User(
                id=uuid4(),
                school_id=parent_link.school_id,
                role=UserRole.PARENT_GUARDIAN,
                auth_method=AuthMethod.EMAIL_PASSWORD,
                first_name=parent_link.parent_name,
                email=contact if by_email else None,
                # A phone number is the only handle an SMS parent has, so it
                # is what they sign in with.
                login_identifier=None if by_email else contact,
                status=UserStatus.INVITED,
            )
            session.add(parent)
        return parent

    @staticmethod
    def _consent_view(record: ConsentRecord) -> ConsentRecordView:
        return ConsentRecordView(
            id=record.id,
            student_id=record.subject_user_id,
            consent_type=record.consent_type,
            status=record.status,
            confirmation_source=record.confirmation_source,
            confirmed_via=record.confirmed_via,
            confirmed_at=record.confirmed_at,
        )

    @staticmethod
    def _parent_link_view(link: ParentLink) -> ParentLinkView:
        return ParentLinkView(
            id=link.id,
            school_id=link.school_id,
            student_id=link.student_id,
            parent_id=link.parent_id,
            parent_name=link.parent_name,
            parent_contact=link.parent_contact,
            contact_method=link.contact_method,
            account_created=link.account_created,
        )


def _rights_log_entry(
    request: ParentDataRequest,
    student: User,
    parent: User,
) -> ParentRightLogEntry:
    return ParentRightLogEntry(
        id=request.id,
        student_id=request.student_id,
        student_name=_display_name(student),
        parent_id=request.parent_id,
        parent_name=_display_name(parent),
        request_type=ParentRightType(request.request_type),
        # The text itself stays out of the log. See ParentRightLogEntry.
        reason_recorded=bool((request.reason or "").strip()),
        status=request.status,
        created_at=request.created_at,
        resolved_at=request.resolved_at,
    )


def _display_name(user: User) -> str:
    parts = [user.first_name, user.last_name]
    return " ".join(part for part in parts if part) or "Unknown"


async def _notify_school_of_pending_consent(
    session: AsyncSession,
    *,
    school_id: UUID,
    student_id: UUID,
    parent_name: str,
) -> None:
    """Tell the school a consent request is out and waiting on a parent."""

    student = await session.get(User, student_id)
    admins = (
        await session.scalars(
            select(User).where(
                User.school_id == school_id,
                User.role.in_({UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN}),
                User.status == UserStatus.ACTIVE,
            )
        )
    ).all()
    child = (student.first_name if student else None) or "A learner"
    await notify_each(
        session,
        recipients=[(admin.id, admin.role) for admin in admins],
        notification_type=NotificationType.CONSENT_ACTION_REQUIRED,
        title=f"Consent requested for {child}",
        description=(
            # Addressed to an administrator, not to the parent, so it reports
            # rather than asks. It used to say the child kept learning until
            # the parent replied, which is the opposite of what the API does:
            # student entry refuses an outstanding consent with
            # consent_pending. A notification that contradicts the product is
            # worse than none, because a school plans around it.
            f"{parent_name} has been asked for permission. {child} cannot start until they answer."
        ),
        navigates_to="/admin/consent",
    )
