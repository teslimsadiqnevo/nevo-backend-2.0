"""Two emails a parent was owed and never sent (S92).

1. Withdrawing consent sent the parent nothing, on any of the three routes
   (signed in, the consent link, the receipt's withdraw link). A parent who
   withdraws should have it in writing, as they did when they gave it.
2. A school recording a paper consent form told only a parent with an
   account, in the app. A parent who signed on paper is the parent most
   likely to have none, and the notice is how they learn they can withdraw.

Both go through the consent outbox and its worker, so they retry like every
other consent email. The words below are a DRAFT for Lydia; nothing is queued
until she gives hers (NOTICES_ON), the same arrangement as S65.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.db.models.consent import ConsentNotificationOutbox, ParentLink
from nevo.domain.consent.vocabulary import ConsentNotificationKind, ParentContactMethod

#: Off until Lydia gives the two emails' words (asked 13 Dec); True turns both on.
NOTICES_ON = False

WITHDRAWAL_SUBJECT = "You withdrew your consent on Nevo"
WITHDRAWAL_HEADING = "Your consent has been withdrawn"
WRITTEN_SUBJECT = "Your school recorded your Nevo consent form"
WRITTEN_HEADING = "Your consent form has been recorded"


def withdrawal_paragraphs(child_name: str | None) -> list[str]:
    child = child_name or "your child"
    return [
        f"You withdrew your consent for {child} to use Nevo. This is a copy for your records.",
        "If you did not do this, contact your child's school.",
    ]


def written_paragraphs(child_name: str | None) -> list[str]:
    child = child_name or "your child"
    return [
        f"Your school has recorded the consent form you signed for {child} to use Nevo.",
        "You can withdraw your consent at any time by contacting your child's school.",
    ]


async def _queue(
    session: AsyncSession,
    *,
    link: ParentLink,
    kind: ConsentNotificationKind,
) -> bool:
    if not NOTICES_ON or link.contact_method is not ParentContactMethod.EMAIL:
        return False
    if not link.parent_contact:
        return False
    session.add(
        ConsentNotificationOutbox(
            invitation_id=None,
            student_id=link.student_id,
            contact_method=link.contact_method,
            destination=link.parent_contact,
            consent_url="",
            kind=kind,
        )
    )
    return True


async def queue_withdrawal_notice(
    session: AsyncSession, *, student_id: UUID, parent_id: UUID
) -> bool:
    """Queue the withdrawal email to the guardian who withdrew."""

    link = await session.scalar(
        select(ParentLink)
        .where(ParentLink.student_id == student_id, ParentLink.parent_id == parent_id)
        .order_by(ParentLink.created_at.desc())
        .limit(1)
    )
    if link is None:
        return False
    return await _queue(session, link=link, kind=ConsentNotificationKind.WITHDRAWAL_NOTICE)


async def queue_written_notice(session: AsyncSession, *, link: ParentLink) -> bool:
    """Queue the paper-form email, whether or not the parent has an account."""

    return await _queue(session, link=link, kind=ConsentNotificationKind.WRITTEN_NOTICE)
