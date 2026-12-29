"""Telling the named reviewers, and going on telling them until one looks.

Lydia, 29 December 2026: by push and by email, both, to both reviewers. An
entry neither has opened within twenty-four hours escalates, and keeps
escalating until one does: both again, by both, every hour, day and night.
An alert says that something is waiting and never what, or about whom.

A loop of its own rather than a scheduled job: those are looked at every
fifteen minutes, and this should reach somebody within one.
"""

import asyncio
import base64
import json
import logging
import time
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.db.models.safeguarding_record import (
    SafeguardingAlert,
    SafeguardingDevice,
    SafeguardingRecord,
    SafeguardingReviewer,
)
from nevo.notifications.branding import SUPPORT_EMAIL, render_email
from nevo.safety.records import delete_expired, derived_key, move_to_storage

logger = logging.getLogger(__name__)

ESCALATES_AFTER = timedelta(hours=24)
REVIEW_URL = "https://api.nevolearning.com/safeguarding"
_LOCK = 0x5AFE_C41D

SUBJECT = "A child may need help. Please open this entry"
ESCALATED_SUBJECT = "Not opened yet: a child may need help"
#: The browsers' own push services. An endpoint anywhere else is refused, so a
#: registration can never point this server at an address of its choosing.
PUSH_HOSTS = (
    "fcm.googleapis.com",
    ".push.apple.com",
    ".push.services.mozilla.com",
    ".notify.windows.com",
)


def push_endpoint_allowed(endpoint: str) -> bool:
    parts = urlsplit(endpoint)
    host = parts.hostname or ""
    return parts.scheme == "https" and any(
        host.endswith(known) if known.startswith(".") else host == known for known in PUSH_HOSTS
    )


def _b64(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode()


def _push_key() -> ec.EllipticCurvePrivateKey:
    order = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
    number = int.from_bytes(derived_key("safeguarding-push"), "big") % (order - 1) + 1
    return ec.derive_private_key(number, ec.SECP256R1())


def push_public_key() -> str:
    return _b64(
        _push_key()
        .public_key()
        .public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    )


def push_headers(endpoint: str) -> dict[str, str]:
    """VAPID (RFC 8292). The message itself has no body, so it tells the push
    service nothing; the page's own worker holds the words that are shown."""

    parts = urlsplit(endpoint)
    claims = {
        "aud": f"{parts.scheme}://{parts.netloc}",
        "exp": int(time.time()) + 12 * 3600,
        "sub": f"mailto:{SUPPORT_EMAIL}",
    }
    signing = ".".join(
        _b64(json.dumps(part, separators=(",", ":")).encode())
        for part in ({"typ": "JWT", "alg": "ES256"}, claims)
    )
    r, s = decode_dss_signature(_push_key().sign(signing.encode(), ec.ECDSA(hashes.SHA256())))
    token = f"{signing}.{_b64(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"
    return {
        "Authorization": f"vapid t={token}, k={push_public_key()}",
        "TTL": "86400",
        "Urgency": "high",
        "Content-Length": "0",
    }


async def send_push(endpoint: str) -> int:
    async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
        return (await client.post(endpoint, headers=push_headers(endpoint))).status_code


def round_for(written: datetime, now: datetime) -> int:
    """0 for the first day, then a new round every clock hour."""

    return 0 if now - written < ESCALATES_AFTER else int(now.timestamp() // 3600)


class SafeguardingAlerts:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        email: Any,
        storage: Any,
        *,
        push: Any = send_push,
        poll_seconds: float = 30,
    ) -> None:
        self._sessions, self._email, self._storage = sessions, email, storage
        self._push = push
        self._poll_seconds = poll_seconds
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="safeguarding-alerts")

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        with suppress(asyncio.CancelledError):
            await self._task
        self._task = None

    async def _run(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception:
                logger.exception("The safeguarding alerts did not run")
            await asyncio.sleep(self._poll_seconds)

    async def tick(self, now: datetime | None = None) -> None:
        now = now or datetime.now(UTC)
        async with self._sessions.begin() as holding:
            # One server at a time, or a deploy would send everything twice.
            if not await holding.scalar(select(func.pg_try_advisory_xact_lock(_LOCK))):
                return
            await self._alert(now)
            await move_to_storage(self._sessions, self._storage)
            await delete_expired(self._sessions, self._storage, now=now)

    async def _alert(self, now: datetime) -> None:
        async with self._sessions() as session:
            waiting = list(
                await session.scalars(
                    select(SafeguardingRecord)
                    .where(
                        SafeguardingRecord.opened_at.is_(None), SafeguardingRecord.expires_at > now
                    )
                    .order_by(SafeguardingRecord.created_at)
                )
            )
            reviewers = list(await session.scalars(select(SafeguardingReviewer)))
        if not waiting:
            return
        if not reviewers:
            logger.critical("%s safeguarding entries and no reviewer to tell", len(waiting))
            return
        for reviewer in reviewers:
            for channel, send in (("email", self._send_email), ("push", self._send_push)):
                try:
                    await self._reach(reviewer, channel, send, waiting, now)
                except Exception:
                    # Tried again on the next pass; the other ways still go now.
                    logger.exception("A reviewer was not reached by %s", channel)

    async def _reach(
        self,
        reviewer: SafeguardingReviewer,
        channel: str,
        send: Any,
        waiting: list[SafeguardingRecord],
        now: datetime,
    ) -> None:
        rounds = {record.id: round_for(record.created_at, now) for record in waiting}
        async with self._sessions() as session:
            done = {
                (record_id, number)
                for record_id, number in await session.execute(
                    select(SafeguardingAlert.record_id, SafeguardingAlert.round).where(
                        SafeguardingAlert.reviewer_id == reviewer.id,
                        SafeguardingAlert.channel == channel,
                        SafeguardingAlert.record_id.in_(rounds),
                    )
                )
            }
        due = [record for record in waiting if (record.id, rounds[record.id]) not in done]
        if not due or not await send(reviewer, due, any(rounds[item.id] for item in due)):
            return
        async with self._sessions.begin() as session:
            session.add_all(
                SafeguardingAlert(
                    record_id=record.id,
                    reviewer_id=reviewer.id,
                    channel=channel,
                    round=rounds[record.id],
                )
                for record in due
            )

    async def _send_email(
        self, reviewer: SafeguardingReviewer, due: list[SafeguardingRecord], escalated: bool
    ) -> bool:
        subject = ESCALATED_SUBJECT if escalated else SUBJECT
        many = len(due) > 1
        paragraphs = [
            f"{len(due)} entries are waiting for one of you to open them."
            if many
            else "Something a child wrote to Nevo is waiting for one of you to open it.",
            "Neither of you has opened it in twenty-four hours. Nevo will remind you both every "
            "hour until one of you does."
            if escalated and not many
            else "At least one has waited more than twenty-four hours. Nevo will remind you both "
            "every hour until they are opened."
            if escalated
            else "If neither of you opens it within twenty-four hours, Nevo will remind you both "
            "every hour until one of you does.",
        ]
        await self._email.send(
            to=reviewer.email,
            subject=subject,
            text="\n\n".join([*paragraphs, REVIEW_URL]) + "\n",
            html=render_email(
                heading=subject, paragraphs=paragraphs, cta=("Open the entry", REVIEW_URL)
            ),
        )
        return True

    async def _send_push(
        self, reviewer: SafeguardingReviewer, due: list[SafeguardingRecord], escalated: bool
    ) -> bool:
        async with self._sessions() as session:
            devices = list(
                await session.scalars(
                    select(SafeguardingDevice).where(SafeguardingDevice.reviewer_id == reviewer.id)
                )
            )
        reached = False
        for device in devices:
            try:
                status = await self._push(device.endpoint)
            except httpx.HTTPError:
                logger.warning("A push service could not be reached", exc_info=True)
                continue
            if status in {404, 410}:
                async with self._sessions.begin() as session:
                    await session.execute(
                        delete(SafeguardingDevice).where(SafeguardingDevice.id == device.id)
                    )
            elif status < 300:
                reached = True
            else:
                logger.warning("A push service refused a safeguarding alert: %s", status)
        return reached
