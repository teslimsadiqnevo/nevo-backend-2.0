"""The email that tells the waitlist Nevo is open (S187). Lydia's words, 26 Dec.

A person sends it, never a job (Lydia, 26 Dec): it waits until the product is
confirmed up and she says to send it, planned for Monday 4 January 2027 at six
in the evening in Lagos. Anyone who already has an account is left out, because
the email asks them to create one.

On nevo-backend-eu:

    python -m nevo.me.waitlist_opening           # counts only, sends nothing
    python -m nevo.me.waitlist_opening --send

A second run sends only to addresses that have not had it. The list can hold an
address twice, so everything here goes by address, not by row. Each address is
marked before its email goes. A refusal from the provider unmarks it, because
nothing was sent. A timeout leaves it marked and is reported, because the email
may have gone, and a second copy is the thing this must never send.
"""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import exists, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.db.models.account import User
from nevo.db.models.me import MeContactRequest
from nevo.notifications.branding import render_email
from nevo.notifications.email import EmailDeliveryUnavailableError, ResendEmailDelivery
from nevo.notifications.links import me_sign_up_url

SUBJECT = "Nevo is open"
PARAGRAPHS = [
    "You asked us to tell you when Nevo opened. It is open now.",
    "Bring whatever you are studying, a chapter, your notes, a past paper, and Nevo "
    "builds the lesson out of it. When something does not land, it teaches it again "
    "another way rather than repeating itself.",
    "Create your account and start with the thing you are stuck on.",
]
CTA = "Create your account"

#: Resend refuses more than a few requests a second.
PAUSE_SECONDS = 0.6

_WAITING = (
    MeContactRequest.kind == "waitlist",
    MeContactRequest.opening_email_at.is_(None),
    ~exists().where(func.lower(User.email) == MeContactRequest.email),
)


@dataclass(slots=True)
class Result:
    sent: int = 0
    #: Refused by the provider: still waiting, so running again retries them.
    refused: list[UUID] = field(default_factory=list)
    #: No answer: may have gone, so never retried without a person looking.
    unknown: list[UUID] = field(default_factory=list)


async def waiting(sessions: async_sessionmaker[AsyncSession]) -> int:
    async with sessions() as session:
        return (
            await session.scalar(
                select(func.count(func.distinct(MeContactRequest.email))).where(*_WAITING)
            )
            or 0
        )


async def _mark(
    sessions: async_sessionmaker[AsyncSession], email: str, at: datetime | None
) -> UUID | None:
    """Set or clear the mark on every row of an address. None when it is already held."""
    change = update(MeContactRequest).where(
        MeContactRequest.kind == "waitlist", MeContactRequest.email == email
    )
    if at is not None:
        change = change.where(*_WAITING)
    async with sessions.begin() as session:
        changed = await session.scalars(
            change.values(opening_email_at=at).returning(MeContactRequest.id)
        )
        return next(iter(changed.all()), None)


async def send_opening_email(
    sessions: async_sessionmaker[AsyncSession],
    delivery: ResendEmailDelivery,
    *,
    pause: float = PAUSE_SECONDS,
) -> Result:
    link = me_sign_up_url(delivery.frontend_base_url)
    text = "\n\n".join([*PARAGRAPHS, f"{CTA}: {link}"]) + "\n"
    html = render_email(heading=SUBJECT, paragraphs=PARAGRAPHS, cta=(CTA, link))
    async with sessions() as session:
        rows = await session.scalars(
            select(MeContactRequest.email).where(*_WAITING).order_by(MeContactRequest.created_at)
        )
        addresses = list(dict.fromkeys(rows.all()))
    result = Result()
    for email in addresses:
        row_id = await _mark(sessions, email, datetime.now(UTC))
        if row_id is None:
            continue
        try:
            await delivery.send(to=email, subject=SUBJECT, text=text, html=html)
        except EmailDeliveryUnavailableError as error:
            # The delivery chains the network error only when no answer came back.
            if error.__cause__ is not None:
                result.unknown.append(row_id)
            else:
                await _mark(sessions, email, None)
                result.refused.append(row_id)
        else:
            result.sent += 1
        await asyncio.sleep(pause)
    return result


async def main(*, send: bool) -> None:
    from nevo.core.config import get_settings
    from nevo.db.session import create_engine, create_session_factory
    from nevo.notifications.email import EmailSettings

    engine = create_engine(get_settings().database_url)
    try:
        sessions = create_session_factory(engine)
        print(f"Waiting for the opening email: {await waiting(sessions)}")
        if not send:
            print("Nothing sent. Add --send to send it.")
            return
        result = await send_opening_email(sessions, ResendEmailDelivery(EmailSettings()))
        print(f"Sent: {result.sent}")
        print(f"Refused, run again to retry: {len(result.refused)}")
        print(f"No answer, check in Resend: {[str(item) for item in result.unknown]}")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--send", action="store_true")
    asyncio.run(main(send=parser.parse_args().send))
