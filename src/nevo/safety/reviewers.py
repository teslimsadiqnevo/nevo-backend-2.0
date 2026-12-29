"""The named reviewers, and signing them in with a code sent to their email.

The list is a table, not a setting: no address is written in the code, and
nobody becomes a reviewer without somebody running this:

    python -m nevo.safety.reviewers list
    python -m nevo.safety.reviewers add "Name" name@example.com
    python -m nevo.safety.reviewers remove name@example.com
"""

import asyncio
import hashlib
import hmac
import secrets
import sys
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.db.models.safeguarding_record import (
    SafeguardingDevice,
    SafeguardingReviewer,
    SafeguardingSignIn,
)
from nevo.safety.records import derived_key

CODE_LIFETIME = timedelta(minutes=10)
SESSION_LIFETIME = timedelta(hours=12)
MAX_ATTEMPTS = 5
MAX_CODES_PER_HOUR = 5


def _digest(value: str) -> str:
    return hmac.new(derived_key("safeguarding-sign-in"), value.encode(), hashlib.sha256).hexdigest()


async def _by_email(session: AsyncSession, email: str) -> SafeguardingReviewer | None:
    return await session.scalar(
        select(SafeguardingReviewer).where(SafeguardingReviewer.email == email.strip().casefold())
    )


async def issue_code(session: AsyncSession, email: str) -> tuple[SafeguardingReviewer, str] | None:
    """A six-digit code for a reviewer, or None for anybody else."""

    reviewer = await _by_email(session, email)
    if reviewer is None:
        return None
    now = datetime.now(UTC)
    recent = await session.scalar(
        select(func.count(SafeguardingSignIn.id)).where(
            SafeguardingSignIn.reviewer_id == reviewer.id,
            SafeguardingSignIn.created_at > now - timedelta(hours=1),
        )
    )
    if (recent or 0) >= MAX_CODES_PER_HOUR:
        return None
    code = f"{secrets.randbelow(1_000_000):06d}"
    session.add(
        SafeguardingSignIn(
            reviewer_id=reviewer.id,
            code_digest=_digest(f"{reviewer.id}:{code}"),
            expires_at=now + CODE_LIFETIME,
            created_at=now,
        )
    )
    await session.commit()
    return reviewer, code


async def redeem_code(session: AsyncSession, email: str, code: str) -> str | None:
    """Spend the latest code for a session token, or None."""

    reviewer = await _by_email(session, email)
    if reviewer is None:
        return None
    now = datetime.now(UTC)
    latest = await session.scalar(
        select(SafeguardingSignIn)
        .where(SafeguardingSignIn.reviewer_id == reviewer.id)
        .order_by(SafeguardingSignIn.created_at.desc())
        .limit(1)
        .with_for_update()
    )
    if latest is None or latest.code_digest is None or latest.expires_at <= now:
        return None
    if latest.attempts >= MAX_ATTEMPTS:
        return None
    latest.attempts += 1
    token = None
    if hmac.compare_digest(latest.code_digest, _digest(f"{reviewer.id}:{code.strip()}")):
        token = secrets.token_urlsafe(32)
        latest.code_digest = None
        latest.token_digest = _digest(token)
        latest.expires_at = now + SESSION_LIFETIME
    await session.commit()
    return token


async def signed_in(session: AsyncSession, token: str | None) -> SafeguardingReviewer | None:
    if not token:
        return None
    return await session.scalar(
        select(SafeguardingReviewer)
        .join(SafeguardingSignIn, SafeguardingSignIn.reviewer_id == SafeguardingReviewer.id)
        .where(
            SafeguardingSignIn.token_digest == _digest(token),
            SafeguardingSignIn.expires_at > datetime.now(UTC),
        )
    )


async def sign_out(session: AsyncSession, token: str) -> None:
    await session.execute(
        delete(SafeguardingSignIn).where(SafeguardingSignIn.token_digest == _digest(token))
    )
    await session.commit()


async def add(session: AsyncSession, name: str, email: str) -> None:
    if await _by_email(session, email) is None:
        session.add(SafeguardingReviewer(name=name.strip(), email=email.strip().casefold()))
    await session.commit()


async def remove(session: AsyncSession, email: str) -> None:
    """Their sessions and phones go with them; the log keeps their name."""

    await session.execute(
        delete(SafeguardingReviewer).where(SafeguardingReviewer.email == email.strip().casefold())
    )
    await session.commit()


async def _main(arguments: list[str]) -> None:
    from nevo.core.config import get_settings
    from nevo.db.session import create_engine, create_session_factory

    engine = create_engine(get_settings().database_url)
    try:
        async with create_session_factory(engine)() as session:
            match arguments:
                case ["add", name, email]:
                    await add(session, name, email)
                case ["remove", email]:
                    await remove(session, email)
                case ["list"]:
                    pass
                case _:
                    raise SystemExit(__doc__)
            for reviewer in await session.scalars(
                select(SafeguardingReviewer).order_by(SafeguardingReviewer.created_at)
            ):
                phones = await session.scalar(
                    select(func.count(SafeguardingDevice.id)).where(
                        SafeguardingDevice.reviewer_id == reviewer.id
                    )
                )
                print(f"{reviewer.name} <{reviewer.email}>, notifications on {phones} devices")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(_main(sys.argv[1:]))
