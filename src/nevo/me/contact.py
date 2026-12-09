"""The /me waitlist and enquiry: record, then tell the team.

Neither creates an account and neither touches the tier model. The record is
committed before anyone is emailed, so a mail outage costs an alert, never a
request. Alerts go to LEAD_ALERT_RECIPIENTS, the same people who receive
school leads.

The waitlist no longer catches under-18s: they are registered (ruling A).
The enquiry is where a learner wanting more than twenty-five lessons lands,
and where a lesson teacher, tutorial centre or school does - routed to
contact, not to a fourth price.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.db.models.me import MeContactRequest
from nevo.notifications.branding import render_alert
from nevo.notifications.email import ResendEmailDelivery
from nevo.partner_inquiries.notifier import LeadAlertSettings

logger = logging.getLogger(__name__)

#: One request per address per kind in this window; repeats are accepted and
#: dropped, so the form cannot be used to flood the team's inbox.
REPEAT_WINDOW = timedelta(minutes=10)


async def record(
    session: AsyncSession,
    *,
    kind: str,
    email: str,
    name: str | None = None,
    who: str | None = None,
    note: str | None = None,
    learner_id: UUID | None = None,
    now: datetime | None = None,
    once_per_address: bool = False,
) -> MeContactRequest | None:
    """Store a request; None if the same address just sent the same kind.

    With ``once_per_address`` the window is forever: the waitlist holds an
    address once, so the list written to at launch needs no tidying first.
    """

    now = now or datetime.now(UTC)
    normal = email.strip().casefold()
    query = select(MeContactRequest.id).where(
        MeContactRequest.kind == kind,
        MeContactRequest.email == normal,
    )
    if not once_per_address:
        query = query.where(MeContactRequest.created_at >= now - REPEAT_WINDOW)
    recent = await session.scalar(query.limit(1))
    if recent is not None:
        return None
    request = MeContactRequest(
        kind=kind,
        email=normal,
        name=name,
        who=who,
        note=note,
        learner_id=learner_id,
        created_at=now,
    )
    session.add(request)
    await session.commit()
    return request


async def alert_team(delivery: object, request: MeContactRequest) -> None:
    """Best effort. Internal mail to the team, not words a learner reads."""

    if not isinstance(delivery, ResendEmailDelivery):
        return
    addresses = LeadAlertSettings().addresses
    if not addresses:
        return
    label = "waitlist sign-up" if request.kind == "waitlist" else "enquiry"
    lines = [
        f"New /me {label}",
        f"Email: {request.email}",
        f"Name: {request.name or '-'}",
        f"Who: {request.who or '-'}",
        f"Note: {request.note or '-'}",
        f"Signed-in learner: {'yes' if request.learner_id else 'no'}",
    ]
    for address in addresses:
        try:
            await delivery.send(
                to=address,
                subject=f"New /me {label}: {request.email}",
                text="\n".join(lines),
                html=render_alert(heading=f"New /me {label}: {request.email}", lines=lines),
            )
        except Exception:
            logger.warning("/me %s alert to %s failed", request.kind, address, exc_info=True)


# The waitlist reaches support (ME-K26, Lydia's 8 Dec rulings, section 8):
# an email per sign-up, and a weekly digest. The table stays the record; the
# emails are notices of it, sent after the row is committed.


async def tell_support_of_sign_up(delivery: object, request: MeContactRequest) -> None:
    """One sign-up: the address and what they are studying."""

    from nevo.ops.support_alerts import support_alert

    await support_alert(delivery)(
        f"Waitlist sign-up: {request.email}",
        [
            "Someone joined the /me waitlist.",
            f"Email: {request.email}",
            f"Studying: {request.note or '-'}",
        ],
    )


async def send_waitlist_digest(
    sessions: async_sessionmaker[AsyncSession], delivery: object, *, now: datetime | None = None
) -> str:
    """The week's sign-ups: how many, and each row."""

    from nevo.ops.support_alerts import support_alert

    now = now or datetime.now(UTC)
    since = now - timedelta(days=7)
    async with sessions() as session:
        rows = list(
            await session.scalars(
                select(MeContactRequest)
                .where(MeContactRequest.kind == "waitlist", MeContactRequest.created_at >= since)
                .order_by(MeContactRequest.created_at)
            )
        )
    count = len(rows)
    lines = [
        f"{count} waitlist sign-up{'' if count == 1 else 's'} in the week to {now:%d %b %Y}.",
        "",
        *(f"{row.created_at:%d %b}  {row.email}  -  {row.note or '-'}" for row in rows),
    ]
    await support_alert(delivery)(f"Waitlist this week: {count}", lines)
    return f"waitlist digest: {count} sign-ups"
