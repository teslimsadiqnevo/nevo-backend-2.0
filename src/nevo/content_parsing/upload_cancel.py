"""Cancelling an upload while it is being prepared (ME-K12 part 2, ME-K43)."""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.content_parsing import upload_eta
from nevo.db.models.content import ContentParseRun, Lesson
from nevo.db.models.product import UploadJob


class NotCancellable(Exception):
    """This upload is past cancelling; ``code`` says why."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


async def cancel_upload(session: AsyncSession, job: UploadJob) -> None:
    """Mark ``job`` cancelled. The caller holds its row lock, and commits.

    The worker preparing it sees its lease gone within a few seconds, stops,
    and clears away anything it had saved. A second cancel changes nothing.
    """

    if job.status == "cancelled":
        return
    if job.status not in {"pending", "processing"}:
        raise NotCancellable("upload_not_processing")
    if (job.structure or {}).get("lessonId"):
        # Pages being read again for a lesson that already exists. The new
        # reading replaces that lesson in place, so there is no safe point
        # to stop at and nothing to go back to.
        raise NotCancellable("upload_already_has_lesson")
    now = datetime.now(UTC)
    being_prepared = job.parse_lease_until is not None and job.parse_lease_until > now
    job.status = "cancelled"
    job.parse_lease_token = None
    job.parse_lease_until = None
    job.completed_at = now
    await upload_eta.record_timing(session, job, outcome="cancelled", now=now)
    if not being_prepared:
        # A run a restart cut short may have saved its lesson, and no worker
        # is coming back to clear it.
        await discard_cancelled_lesson(session, job.id)


async def discard_cancelled_lesson(session: AsyncSession, upload_id: UUID) -> None:
    """Delete the lesson a cancelled upload saved just before it stopped.

    Saving the lesson and marking the upload ready are two steps. A cancel
    between them would otherwise leave a lesson nobody asked to keep in the
    library. The parse run shares the upload's id.
    """

    run = await session.get(ContentParseRun, upload_id)
    if run is not None:
        await session.execute(delete(Lesson).where(Lesson.id == run.lesson_id))
