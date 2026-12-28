"""Tell a school's Learning Support holders when something new is flagged.

S11/S16, 25 November 2026. The safeguarding list (GET /safety/events) worked,
but nothing told a holder a new entry had arrived: they saw it only if they
happened to open the list. Now each new entry that the list would show raises
a `safeguarding_flag` notification for every active holder in the school,
and the notification email worker sends it on like any other.

Exactly the list's own rule, so the alert and the list never disagree: a
block or safeguard, about a student of this school, that is not a bare name
finding on its own. No child is named in it; the list is where that is read.

Each one told is recorded (Lydia, 28 December). A school with nobody holding
Learning Support is recorded too, and the entry is sent once somebody does.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.db.models.account import User
from nevo.db.models.permission import LearningSupportGrant
from nevo.db.models.safety import ContentSafetyEvent, SafeguardingNotice
from nevo.domain.accounts.vocabulary import NotificationType, UserRole, UserStatus
from nevo.notifications.dispatch import notify

logger = logging.getLogger(__name__)

#: Shared with safety_retention.actionable_by_an_adult: a privacy finding on
#: its own is a name in a question, not something an adult acts on.
NOT_ACTIONABLE_ALONE = "privacy_abuse"

#: Staff-facing words, pending Lydia. Neutral, and naming no child.
TITLE = "Something new on the safeguarding list"
DESCRIPTION = "A new entry is waiting on your school's safeguarding list."
#: Where the app shows the list (S197). A teacher holding Learning Support has
#: no page for it, so theirs opens nothing.
ADMIN_PATH = "/admin/safeguarding"


def appears_on_the_list(event) -> bool:
    if event.action not in {"block", "safeguard"}:
        return False
    if event.school_id is None or event.student_id is None:
        return False
    return list(event.categories or ()) != [NOT_ACTIONABLE_ALONE]


async def notify_learning_support(session: AsyncSession, event) -> int:
    """Tell each active holder, once, and record it. Returns how many were told."""

    if not appears_on_the_list(event):
        return 0
    student = await session.get(User, event.student_id)
    if student is None or student.school_id != event.school_id or student.role.value != "student":
        return 0
    holders = (
        await session.execute(
            select(User.id, User.role, User.first_name, User.last_name)
            .join(LearningSupportGrant, LearningSupportGrant.holder_user_id == User.id)
            .where(
                LearningSupportGrant.school_id == event.school_id,
                LearningSupportGrant.revoked_at.is_(None),
                User.school_id == event.school_id,
                User.status == UserStatus.ACTIVE,
            )
            .distinct()
        )
    ).all()
    if not holders:
        await session.execute(
            insert(SafeguardingNotice)
            .values(event_id=event.id, outcome="nobody_to_tell")
            .on_conflict_do_nothing()
        )
        logger.error("Safeguarding entry %s has no Learning Support to tell", event.id)
        return 0
    already = set(
        await session.scalars(
            select(SafeguardingNotice.recipient_user_id).where(
                SafeguardingNotice.event_id == event.id
            )
        )
    )
    told = 0
    for holder_id, role, first_name, last_name in holders:
        if holder_id in already:
            continue
        notification = await notify(
            session,
            recipient_id=holder_id,
            recipient_role=role,
            notification_type=NotificationType.SAFEGUARDING_FLAG,
            title=TITLE,
            description=DESCRIPTION,
            navigates_to=None if role is UserRole.TEACHER else ADMIN_PATH,
        )
        await session.flush()
        session.add(
            SafeguardingNotice(
                event_id=event.id,
                outcome="told",
                recipient_user_id=holder_id,
                recipient_name=" ".join(filter(None, (first_name, last_name))) or None,
                notification_id=notification.id,
            )
        )
        told += 1
    return told


#: Entries from before this were notified and not recorded, and must not be
#: sent a second time.
RECORDED_FROM = datetime(2026, 12, 28, tzinfo=UTC)


async def tell_of_missed_entries(sessions: async_sessionmaker[AsyncSession]) -> str:
    """Send any entry whose notification failed, or had nobody to go to."""

    told_already = select(SafeguardingNotice.id).where(
        SafeguardingNotice.event_id == ContentSafetyEvent.id,
        SafeguardingNotice.outcome == "told",
    )
    async with sessions() as session:
        missed = list(
            await session.scalars(
                select(ContentSafetyEvent.id).where(
                    ContentSafetyEvent.created_at >= RECORDED_FROM,
                    ContentSafetyEvent.action.in_(["block", "safeguard"]),
                    ContentSafetyEvent.school_id.is_not(None),
                    ContentSafetyEvent.student_id.is_not(None),
                    ContentSafetyEvent.acknowledged_at.is_(None),
                    ~told_already.exists(),
                )
            )
        )
    told = 0
    for event_id in missed:
        try:
            async with sessions.begin() as session:
                event = await session.get(ContentSafetyEvent, event_id)
                if event is not None:
                    told += await notify_learning_support(session, event)
        except Exception:
            logger.exception("Safeguarding entry %s could not be sent", event_id)
    return f"{len(missed)} untold, {told} notices sent"
