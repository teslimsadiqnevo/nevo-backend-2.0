"""A parent's one-time withdraw link (Lydia's L40; T20; S19 item 8).

Seven days, single use, and recorded against the consent it withdraws. It
withdraws exactly that one consent, nothing else, and only for the guardian
it was issued to. Using it does what withdrawing from the parent's account
does: the record moves to withdrawn, a consent the learner cannot start
without suspends the child, the school's rights log gets an entry, and the
school is not to ask that parent again.

Issued by issue_withdraw_link. Nothing sends one yet: the email that would
carry it waits on the app's route for the page (see PARENT_WITHDRAW_PATH in
nevo.notifications.links), so no parent is sent a link to a page that does
not exist.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.consent.service import PARENT_CONSENT_LIFETIME
from nevo.db.models.account import ConsentRecord, User
from nevo.db.models.consent import ConsentWithdrawLink, ParentLink
from nevo.db.models.product import ParentDataRequest
from nevo.domain.accounts.vocabulary import ConsentStatus, ConsentType, UserStatus
from nevo.domain.consent.vocabulary import LEARNING_PERMISSION, ParentRightType, whole_permission

#: Lydia, 4 Dec: thirty days, the consent link's own life, so the system has
#: one number rather than two. It also covers a parent who chose "Maybe
#: later" and has no account to withdraw from yet. (L40 had seven.)
WITHDRAW_LINK_LIFETIME = PARENT_CONSENT_LIFETIME


class WithdrawLinkState(StrEnum):
    USABLE = "usable"
    USED = "used"
    EXPIRED = "expired"
    #: The consent was withdrawn some other way (the parent's account, the
    #: consent link) before this link was used. Nothing left to do with it.
    ALREADY_WITHDRAWN = "already_withdrawn"


@dataclass(frozen=True, slots=True)
class WithdrawLinkView:
    link_id: UUID
    consent_record_id: UUID
    consent_type: ConsentType
    student_id: UUID
    student_first_name: str | None
    #: True when withdrawing this consent stops the child using Nevo.
    stops_access: bool
    state: WithdrawLinkState
    expires_at: datetime
    used_at: datetime | None
    #: S77: the school, for every dead end and footer on the parent pages.
    school_name: str | None = None
    school_phone: str | None = None
    school_email: str | None = None
    #: S77: whether this parent has an account, so "you can restore it
    #: yourself from your account" is said only when it is true.
    parent_account_ready: bool = False


@dataclass(frozen=True, slots=True)
class WithdrawLinkUse:
    view: WithdrawLinkView
    request_id: UUID
    withdrawn_at: datetime


async def issue_withdraw_link(
    session: AsyncSession,
    *,
    consent_record_id: UUID,
    parent_link_id: UUID,
    token_digest: str,
    now: datetime,
) -> ConsentWithdrawLink:
    """Record a new link against one consent. The caller holds the token."""

    link = ConsentWithdrawLink(
        token_digest=token_digest,
        consent_record_id=consent_record_id,
        parent_link_id=parent_link_id,
        created_at=now,
        expires_at=now + WITHDRAW_LINK_LIFETIME,
    )
    session.add(link)
    await session.flush()
    return link


async def read_withdraw_link(
    session: AsyncSession,
    *,
    token_digest: str,
    now: datetime,
    lock: bool = False,
) -> tuple[ConsentWithdrawLink, ConsentRecord, WithdrawLinkView] | None:
    statement = select(ConsentWithdrawLink).where(ConsentWithdrawLink.token_digest == token_digest)
    if lock:
        statement = statement.with_for_update()
    link = await session.scalar(statement)
    if link is None:
        return None
    record = await session.get(ConsentRecord, link.consent_record_id, with_for_update=lock)
    if record is None:
        return None
    student = await session.get(User, record.subject_user_id)
    if link.used_at is not None:
        state = WithdrawLinkState.USED
    elif link.expires_at <= now:
        state = WithdrawLinkState.EXPIRED
    elif record.status is ConsentStatus.WITHDRAWN:
        state = WithdrawLinkState.ALREADY_WITHDRAWN
    else:
        state = WithdrawLinkState.USABLE
    from nevo.db.models.account import School
    from nevo.db.models.billing import BillingContact
    from nevo.db.models.consent import ParentLink

    parent_link = await session.get(ParentLink, link.parent_link_id)
    school = await session.get(School, parent_link.school_id) if parent_link else None
    contact = (
        await session.get(BillingContact, school.billing_contact_id)
        if school is not None and school.billing_contact_id is not None
        else None
    )
    view = WithdrawLinkView(
        school_name=school.name if school else None,
        school_phone=contact.phone if contact else None,
        school_email=contact.email if contact else None,
        parent_account_ready=bool(
            parent_link and parent_link.parent_id is not None and parent_link.account_created
        ),
        link_id=link.id,
        consent_record_id=record.id,
        consent_type=record.consent_type,
        student_id=record.subject_user_id,
        student_first_name=student.first_name if student else None,
        stops_access=record.consent_type in LEARNING_PERMISSION,
        state=state,
        expires_at=link.expires_at,
        used_at=link.used_at,
    )
    return link, record, view


async def use_withdraw_link(
    session: AsyncSession,
    *,
    token_digest: str,
    reason: str | None,
    now: datetime,
) -> WithdrawLinkUse | WithdrawLinkView | None:
    """Withdraw the consent this link names, once: all of the permission.

    None for an unknown link. The view alone, unchanged, when the link is not
    usable (used, expired, or the consent was already withdrawn), so the
    caller can say which. The caller commits.
    """

    found = await read_withdraw_link(session, token_digest=token_digest, now=now, lock=True)
    if found is None:
        return None
    link, record, view = found
    if view.state is not WithdrawLinkState.USABLE:
        return view
    parent_link = await session.get(ParentLink, link.parent_link_id)
    parent_id = parent_link.parent_id if parent_link is not None else None
    if parent_link is None or parent_id is None:
        # Issued after a parent granted consent, which always makes their
        # account; a link without one is not a link we issued.
        return None

    for held in await session.scalars(
        select(ConsentRecord)
        .where(
            ConsentRecord.subject_user_id == record.subject_user_id,
            ConsentRecord.consent_type.in_(whole_permission({record.consent_type})),
            # What was agreed to is what is taken back: a half never answered
            # stays unanswered.
            ConsentRecord.status == ConsentStatus.CONFIRMED,
        )
        .with_for_update()
    ):
        held.status = ConsentStatus.WITHDRAWN
        held.last_actor_user_id = parent_id
        held.last_changed_at = now
        held.last_channel = "withdraw_link"
    if view.stops_access:
        student = await session.get(User, record.subject_user_id)
        if student is not None:
            student.status = UserStatus.DEACTIVATED
            student.deactivated_at = now
    request = ParentDataRequest(
        student_id=record.subject_user_id,
        parent_id=parent_id,
        request_type=ParentRightType.WITHDRAW_CONSENT.value,
        reason=(reason or "").strip() or None,
    )
    session.add(request)
    from nevo.consent.parent_notices import queue_withdrawal_notice

    await queue_withdrawal_notice(session, student_id=record.subject_user_id, parent_id=parent_id)
    await session.flush()
    link.used_at = now
    link.parent_data_request_id = request.id

    # The same standing instruction a withdrawal from the account leaves.
    from nevo.api.parent_rights import _record_refusal

    await _record_refusal(session, parent_id=parent_id, student_id=record.subject_user_id, now=now)
    await session.flush()
    used = WithdrawLinkView(
        link_id=view.link_id,
        consent_record_id=view.consent_record_id,
        consent_type=view.consent_type,
        student_id=view.student_id,
        student_first_name=view.student_first_name,
        stops_access=view.stops_access,
        state=WithdrawLinkState.USED,
        expires_at=view.expires_at,
        used_at=now,
    )
    return WithdrawLinkUse(view=used, request_id=request.id, withdrawn_at=now)
