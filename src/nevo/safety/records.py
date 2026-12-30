"""The sealed record of what a child on /me wrote when they may be at risk.

Lydia, 29 December 2026: apart from the main database, for twelve months,
openable only by the named reviewers, with every opening logged. The words are
encrypted before they are written anywhere and moved to a private bucket of
their own; the database keeps the index and the log. The key comes from the
server's own secret, so neither the bucket nor a copy of the database can be
read by itself. Changing AUTH_SESSION_PEPPER makes records already kept
unreadable: re-seal them first.
"""

import base64
import json
import logging
from contextvars import ContextVar
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

import httpx
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.audio.config import AudioSettings
from nevo.auth.config import AuthSettings
from nevo.db.models.account import User
from nevo.db.models.safeguarding_record import (
    SafeguardingOpening,
    SafeguardingRecord,
    SafeguardingReviewer,
)
from nevo.db.models.safety import ContentSafetyEvent, SafeguardingNotice
from nevo.storage.supabase import StorageError, SupabaseStorage

logger = logging.getLogger(__name__)

KEPT_FOR = timedelta(days=365)
BUCKET = "safeguarding-records"

#: What the learner typed, as they typed it. The safety check itself sees a
#: pseudonymised copy with the lesson and the conversation around it.
typed_words: ContextVar[str | None] = ContextVar("typed_words", default=None)


def derived_key(purpose: str) -> bytes:
    secret = AuthSettings().auth_session_pepper.get_secret_value()  # type: ignore[call-arg]
    return HKDF(
        algorithm=hashes.SHA256(), length=32, salt=None, info=f"nevo:{purpose}".encode()
    ).derive(secret.encode())


def _cipher() -> Fernet:
    return Fernet(base64.urlsafe_b64encode(derived_key("safeguarding-records")))


def _age(born: date, on: date) -> int:
    return on.year - born.year - ((on.month, on.day) < (born.month, born.day))


async def keep_for_review(
    session: AsyncSession, event: ContentSafetyEvent, *, reason: str | None
) -> None:
    """Seal a child's words, with their event, for the named reviewers.

    General worry is not kept, unless the child has written of harm before.
    A failure to seal still leaves an entry, so the reviewers are alerted.
    The check's own sentence can repeat what the child wrote, so it is sealed
    with the words and never kept on the event.
    """

    from nevo.consent.guardian import is_minor
    from nevo.notifications.safeguarding import has_written_of_harm

    learner = await session.get(User, event.student_id) if event.student_id else None
    if learner is None or learner.date_of_birth is None or not is_minor(learner):
        return
    if event.concern == "distress" and not await has_written_of_harm(session, learner.id):
        return
    now = datetime.now(UTC)
    sealed: bytes | None = None
    try:
        sealed = _cipher().encrypt(
            json.dumps(
                {
                    "words": typed_words.get(),
                    "name": " ".join(filter(None, (learner.first_name, learner.last_name))),
                    "age": _age(learner.date_of_birth, now.date()),
                    "email": learner.email,
                    "learnerId": str(learner.id),
                    "reason": reason,
                }
            ).encode()
        )
    except Exception:
        logger.critical("The words of safeguarding entry %s were not kept", event.id, exc_info=True)
    session.add(
        SafeguardingRecord(
            event_id=event.id,
            concern=event.concern,
            sealed=sealed,
            created_at=now,
            expires_at=now + KEPT_FOR,
        )
    )


class SealedStorage:
    """The private bucket, made on first use and refused if it is ever public."""

    def __init__(self, settings: AudioSettings | None = None) -> None:
        resolved = settings or AudioSettings()
        self._base = str(resolved.supabase_url).rstrip("/") if resolved.supabase_url else None
        key = resolved.supabase_service_role_key
        self._key = key.get_secret_value() if key else None
        self._objects = SupabaseStorage(
            base_url=self._base, service_role_key=self._key, bucket=BUCKET, public=False
        )
        self._checked = False

    @property
    def configured(self) -> bool:
        return self._objects.configured

    async def _private_bucket(self) -> None:
        if self._checked:
            return
        headers = {"apikey": self._key or "", "Authorization": f"Bearer {self._key}"}
        async with httpx.AsyncClient(timeout=20, headers=headers) as client:
            found = await client.get(f"{self._base}/storage/v1/bucket/{BUCKET}")
            if found.is_error:
                await client.post(
                    f"{self._base}/storage/v1/bucket",
                    json={"id": BUCKET, "name": BUCKET, "public": False},
                )
                found = await client.get(f"{self._base}/storage/v1/bucket/{BUCKET}")
        if found.is_error or found.json().get("public") is not False:
            raise StorageError("The safeguarding bucket is missing or not private")
        self._checked = True

    async def put(self, record_id: UUID, sealed: bytes) -> None:
        await self._private_bucket()
        await self._objects.upload(str(record_id), sealed, content_type="application/octet-stream")

    async def get(self, record_id: UUID) -> bytes:
        return await self._objects.download(str(record_id))

    async def delete(self, record_id: UUID) -> None:
        await self._objects.delete(str(record_id))


async def move_to_storage(sessions: async_sessionmaker[AsyncSession], storage: Any) -> int:
    """Take the sealed words out of the main database."""

    if not storage.configured:
        return 0
    async with sessions() as session:
        waiting = list(
            await session.scalars(
                select(SafeguardingRecord.id).where(SafeguardingRecord.sealed.is_not(None))
            )
        )
    moved = 0
    for record_id in waiting:
        try:
            async with sessions.begin() as session:
                record = await session.get(SafeguardingRecord, record_id, with_for_update=True)
                if record is None or record.sealed is None:
                    continue
                await storage.put(record.id, record.sealed)
                record.sealed, record.stored_at = None, datetime.now(UTC)
            moved += 1
        except Exception:
            logger.exception("Safeguarding record %s could not be moved", record_id)
    return moved


async def delete_expired(
    sessions: async_sessionmaker[AsyncSession], storage: Any, *, now: datetime
) -> int:
    async with sessions() as session:
        due = list(
            await session.scalars(
                select(SafeguardingRecord.id).where(SafeguardingRecord.expires_at <= now)
            )
        )
    deleted = 0
    for record_id in due:
        try:
            async with sessions.begin() as session:
                record = await session.get(SafeguardingRecord, record_id, with_for_update=True)
                if record is None:
                    continue
                if record.stored_at is not None:
                    await storage.delete(record.id)
                await session.delete(record)
            deleted += 1
        except Exception:
            logger.exception("Safeguarding record %s could not be deleted", record_id)
    return deleted


class RecordNotFound(Exception):
    pass


async def open_record(
    session: AsyncSession, storage: Any, record_id: UUID, reviewer: SafeguardingReviewer
) -> tuple[SafeguardingRecord, dict[str, Any]]:
    """The words, for one named reviewer, once the opening is on the log.

    Read first and logged second, both before anything is returned: a read
    that fails must not count as opened and stop the reminders.
    """

    now = datetime.now(UTC)
    record = await session.get(SafeguardingRecord, record_id, with_for_update=True)
    if record is None or record.expires_at <= now:
        raise RecordNotFound
    sealed = record.sealed
    if sealed is None and record.stored_at is not None:
        sealed = await storage.get(record.id)
    contents = json.loads(_cipher().decrypt(sealed)) if sealed is not None else {}
    session.add(
        SafeguardingOpening(
            record_id=record.id, reviewer_id=reviewer.id, reviewer_name=reviewer.name
        )
    )
    record.opened_at = record.opened_at or now
    await session.commit()
    return record, contents


async def parent_was_told(session: AsyncSession, record: SafeguardingRecord) -> bool:
    return (
        await session.scalar(
            select(SafeguardingNotice.id)
            .where(
                SafeguardingNotice.event_id == record.event_id,
                SafeguardingNotice.outcome == "told_guardian",
            )
            .limit(1)
        )
        is not None
    )
