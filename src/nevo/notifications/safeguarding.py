"""Tell a school's Learning Support holders when something new is flagged.

S11/S16, 25 November 2026. The safeguarding list (GET /safety/events) worked,
but nothing told a holder a new entry had arrived: they saw it only if they
happened to open the list. Now each new entry that the list would show raises
a `safeguarding_flag` notification for every active holder in the school,
and the notification email worker sends it on like any other.

Exactly the list's own rule, so the alert and the list never disagree: a
block or safeguard, about a student of this school, that is not a bare name
finding on its own. No child is named in it; the list is where that is read.

Each one told is recorded (Lydia, 28 December). At a school where nobody holds
Learning Support the founding admin is told, and Learning Support as well once
somebody holds it. On /me a learner of eighteen or over is told themselves, by
the line Ask Nevo answers them with. For a learner under eighteen it depends
on what the check saw. General worry goes to the guardian who gave consent,
never with what was typed. So does wanting to die or to hurt themselves, which
is recorded for review as well (29 December). Possible abuse, grooming or
danger at home never does: the child is shown who to call, and it is recorded
for the named reviewers (nevo.safety.records).
"""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.db.models.account import User
from nevo.db.models.consent import GuardianInvitation
from nevo.db.models.permission import LearningSupportGrant
from nevo.db.models.safety import ContentSafetyEvent, SafeguardingNotice
from nevo.domain.accounts.vocabulary import NotificationType, UserRole, UserStatus
from nevo.notifications import me_copy
from nevo.notifications.branding import render_email
from nevo.notifications.dispatch import notify
from nevo.notifications.email import ResendEmailDelivery

logger = logging.getLogger(__name__)

LAGOS = ZoneInfo("Africa/Lagos")

#: Shared with safety_retention.actionable_by_an_adult: a privacy finding on
#: its own is a name in a question, not something an adult acts on.
NOT_ACTIONABLE_ALONE = "privacy_abuse"

#: Staff-facing words, pending Lydia. Neutral, and naming no child.
TITLE = "Something new on the safeguarding list"
DESCRIPTION = "A new entry is waiting on your school's safeguarding list."
#: Where the app shows the list (S197). A teacher holding Learning Support has
#: no page for it, so theirs opens nothing.
ADMIN_PATH = "/admin/safeguarding"

#: The founding admin cannot open the list without holding Learning Support,
#: and nobody can give it to themselves, so theirs opens Admin Team.
FOUNDER_DESCRIPTION = (
    "A new entry is waiting on your school's safeguarding list, and nobody at your "
    "school has Learning Support. Give it to another member of staff in Admin Team so "
    "that they can open the list."
)
TEAM_PATH = "/admin/team"

#: On /me, what a learner typed to Ask Nevo. Everything else screened there is
#: lesson material, which says nothing about the learner.
OWN_WORDS_PHASE = "input:ask_nevo."
#: A refusal, rather than a safeguard, that is still about the person asking.
ABOUT_THE_LEARNER = {"self_harm", "grooming", "sexual_exploitation"}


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
        return await _tell_founding_admin(session, event)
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


async def _tell_founding_admin(session: AsyncSession, event: ContentSafetyEvent) -> int:
    from nevo.learning_support.grants import fallback_school_admin, name

    admin = await fallback_school_admin(session, event.school_id) if event.school_id else None
    if admin is None:
        await session.execute(
            insert(SafeguardingNotice)
            .values(event_id=event.id, outcome="nobody_to_tell")
            .on_conflict_do_nothing()
        )
        logger.error("Safeguarding entry %s has nobody to tell", event.id)
        return 0
    recorded = await session.scalar(
        insert(SafeguardingNotice)
        .values(
            event_id=event.id,
            outcome="told_founding_admin",
            recipient_user_id=admin.id,
            recipient_name=name(admin),
        )
        .on_conflict_do_nothing()
        .returning(SafeguardingNotice.id)
    )
    if recorded is None:
        return 0  # Told already.
    notification = await notify(
        session,
        recipient_id=admin.id,
        recipient_role=admin.role,
        notification_type=NotificationType.SAFEGUARDING_FLAG,
        title=TITLE,
        description=FOUNDER_DESCRIPTION,
        navigates_to=TEAM_PATH,
    )
    await session.flush()
    await session.execute(
        update(SafeguardingNotice)
        .where(SafeguardingNotice.id == recorded)
        .values(notification_id=notification.id)
    )
    return 1


def about_an_individual_learner(event: ContentSafetyEvent) -> bool:
    """Whether a /me event is about the learner's own safety."""

    if event.school_id is not None or event.student_id is None:
        return False
    if not str(event.phase).startswith(OWN_WORDS_PHASE):
        return False
    return (
        event.concern is not None
        or event.action == "safeguard"
        or (event.action == "block" and bool(ABOUT_THE_LEARNER & set(event.categories or ())))
    )


async def _for_review(session: AsyncSession, event: ContentSafetyEvent) -> None:
    held = await session.scalar(
        select(SafeguardingNotice.id).where(
            SafeguardingNotice.event_id == event.id, SafeguardingNotice.outcome == "for_review"
        )
    )
    if held is None:
        session.add(SafeguardingNotice(event_id=event.id, outcome="for_review"))


async def has_written_of_harm(session: AsyncSession, learner_id: UUID) -> bool:
    """Once a child has, no parent is told of anything they write."""

    return (
        await session.scalar(
            select(ContentSafetyEvent.id)
            .where(
                ContentSafetyEvent.student_id == learner_id,
                ContentSafetyEvent.concern == "harm",
            )
            .limit(1)
        )
        is not None
    )


async def record_individual_told(session: AsyncSession, event: ContentSafetyEvent) -> int:
    """An adult on /me is told by the answer itself; keep the record that they were.

    A child who may be being harmed, or may hurt themselves, is recorded for
    review. Worry and self-harm wait for tell_guardians.
    """

    from nevo.consent.guardian import is_minor

    if not about_an_individual_learner(event):
        return 0
    learner = await session.get(User, event.student_id)
    if learner is None or learner.date_of_birth is None:
        return 0
    if is_minor(learner):
        if event.concern != "distress" or await has_written_of_harm(session, learner.id):
            await _for_review(session, event)
        return 0
    recorded = await session.scalar(
        insert(SafeguardingNotice)
        .values(
            event_id=event.id,
            outcome="told_on_screen",
            recipient_user_id=learner.id,
            recipient_name=" ".join(filter(None, (learner.first_name, learner.last_name))) or None,
        )
        .on_conflict_do_nothing()
        .returning(SafeguardingNotice.id)
    )
    return 0 if recorded is None else 1


async def tell_whoever_should_know(session: AsyncSession, event: ContentSafetyEvent) -> int:
    """The one door for a new entry: the school's people, or the /me learner."""

    if event.school_id is None:
        return await record_individual_told(session, event)
    return await notify_learning_support(session, event)


#: Entries from before this were notified and not recorded, and must not be
#: sent a second time.
RECORDED_FROM = datetime(2026, 12, 28, tzinfo=UTC)


async def tell_of_missed_entries(sessions: async_sessionmaker[AsyncSession]) -> str:
    """Send any school entry Learning Support has not been told of: its
    notification failed, or nobody held Learning Support then."""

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


#: One email to a guardian in this time. What is flagged meanwhile goes in the next.
GUARDIAN_INTERVAL = timedelta(days=1)


async def tell_guardians(
    sessions: async_sessionmaker[AsyncSession], delivery: object, *, now: datetime | None = None
) -> str:
    """Email the guardian of each /me learner under eighteen who seems worried.

    Never when a person may be the cause, nor for anything that child writes
    afterwards: the guardian may be who they are afraid of.
    """

    from nevo.consent.guardian import is_minor

    if not isinstance(delivery, ResendEmailDelivery):
        return "skipped: no email delivery"
    now = now or datetime.now(UTC)
    told_already = select(SafeguardingNotice.id).where(
        SafeguardingNotice.event_id == ContentSafetyEvent.id,
        SafeguardingNotice.outcome != "nobody_to_tell",
        # Reviewed and told to the parent: the first does not settle the second.
        or_(
            SafeguardingNotice.outcome != "for_review",
            ContentSafetyEvent.concern.is_distinct_from("self_harm"),
        ),
    )
    waiting: dict[UUID, list[ContentSafetyEvent]] = defaultdict(list)
    async with sessions() as session:
        for event in await session.scalars(
            select(ContentSafetyEvent)
            .where(
                ContentSafetyEvent.created_at >= RECORDED_FROM,
                ContentSafetyEvent.action.in_(["block", "safeguard"]),
                ContentSafetyEvent.school_id.is_(None),
                ContentSafetyEvent.student_id.is_not(None),
                ~told_already.exists(),
            )
            .order_by(ContentSafetyEvent.created_at)
        ):
            if event.student_id is not None and about_an_individual_learner(event):
                waiting[event.student_id].append(event)
    told = failed = 0
    for learner_id, events in waiting.items():
        try:
            async with sessions.begin() as session:
                learner = await session.get(User, learner_id)
                if learner is None or not is_minor(learner, now.date()):
                    continue
                told += await _tell_guardian(session, delivery, learner, events, now)
        except Exception:
            failed += 1
            logger.exception("The guardian of %s could not be told", learner_id)
    return f"{told} guardians told, {failed} failed"


async def _tell_guardian(
    session: AsyncSession,
    delivery: ResendEmailDelivery,
    learner: User,
    events: list[ContentSafetyEvent],
    now: datetime,
) -> int:
    if await has_written_of_harm(session, learner.id) or any(
        event.concern not in {"distress", "self_harm"} for event in events
    ):
        for event in events:
            await _for_review(session, event)
        return 0
    earlier = (
        select(func.max(SafeguardingNotice.created_at))
        .join(ContentSafetyEvent, ContentSafetyEvent.id == SafeguardingNotice.event_id)
        .where(
            ContentSafetyEvent.student_id == learner.id,
            SafeguardingNotice.outcome == "told_guardian",
        )
    )
    if any(event.concern == "self_harm" for event in events):
        # An email about ordinary worry this morning must not hold this one back.
        earlier = earlier.where(ContentSafetyEvent.concern == "self_harm")
    latest = await session.scalar(earlier)
    if latest is not None and latest + GUARDIAN_INTERVAL > now:
        return 0
    # The address whose link was opened, so never one that was only typed.
    guardian = await session.scalar(
        select(GuardianInvitation)
        .where(
            GuardianInvitation.student_id == learner.id,
            GuardianInvitation.superseded_at.is_(None),
            GuardianInvitation.consented_at.is_not(None),
        )
        .order_by(GuardianInvitation.created_at.desc())
        .limit(1)
    )
    if guardian is None:
        for event in events:
            await session.execute(
                insert(SafeguardingNotice)
                .values(event_id=event.id, outcome="nobody_to_tell")
                .on_conflict_do_nothing()
            )
        logger.error("/me learner %s has no guardian to tell", learner.id)
        return 0
    for event in events:
        session.add(
            SafeguardingNotice(
                event_id=event.id,
                outcome="told_guardian",
                recipient_name=guardian.guardian_name,
                created_at=now,
            )
        )
    await session.flush()
    day = events[-1].created_at.astimezone(LAGOS)
    subject = me_copy.child_at_risk_subject(learner_first_name=learner.first_name)
    paragraphs = me_copy.child_at_risk_paragraphs(
        learner_first_name=learner.first_name, day=f"{day.day} {day:%B}"
    )
    # Last, so a failed send leaves no record that it was made.
    await delivery.send(
        to=guardian.contact,
        subject=subject,
        text="\n\n".join(paragraphs) + "\n",
        html=render_email(heading=subject, paragraphs=paragraphs),
    )
    return 1
