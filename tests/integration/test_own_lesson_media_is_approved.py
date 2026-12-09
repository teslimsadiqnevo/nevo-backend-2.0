"""ME-K12: a /me learner's own lesson gets its pictures and narration.

There is no teacher on /me to approve them, so a finished media job on a
learner's own lesson is approved at once, through the same approval a
teacher's click runs. That approval still refuses anything without the
current safety stamp; what it refuses stays awaiting review.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from nevo.ai_gateway.safety import POLICY_VERSION
from nevo.content_parsing.deferred_media import DeferredMediaWorker, source_hash
from nevo.db.models.content import LessonSegment
from nevo.db.models.deferred_media import DeferredLessonMedia
from nevo.harness.seed import seed
from nevo.harness.states import SCENARIOS
from tests.integration.test_me_identity import URL

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]


def _picture(stamp: str | None = POLICY_VERSION) -> dict:
    return {
        "image": {
            "imageUrl": "https://example.invalid/picture.png",
            "altText": "A picture",
            "caption": "Interest grows over time.",
            "storagePath": "lessons/picture.png",
            "prompt": "A diagram of interest",
            "provider": "openai",
            "generatedAt": "2026-12-09T12:00:00Z",
            "safetyPolicyVersion": stamp,
        },
        "safetyPolicyVersion": stamp,
    }


def _finish_a_picture(sessions, result):
    from nevo.api.product_auth import credential_hasher

    async def run():
        seeded = await seed(
            sessions,
            SCENARIOS["team-1"].state,
            hash_password=credential_hasher().hash_password,
            now=datetime.now(UTC),
            password="seeded-Password-1",
        )
        lesson_id = seeded.lessons["interest"]
        token = uuid.uuid4()
        async with sessions.begin() as session:
            segment = await session.scalar(
                select(LessonSegment)
                .where(LessonSegment.lesson_id == lesson_id)
                .order_by(LessonSegment.sequence_order)
                .limit(1)
            )
            assert segment is not None
            job = DeferredLessonMedia(
                lesson_id=lesson_id,
                segment_id=segment.id,
                requested_by=seeded.user_id,
                kind="image",
                status="processing",
                source_hash=source_hash(segment),
                payload={},
                lease_token=token,
            )
            session.add(job)
            await session.flush()
            job_id, segment_id = job.id, segment.id
        await DeferredMediaWorker(sessions, parser=None)._finish(job_id, token, result=result)
        async with sessions() as session:
            job = await session.get(DeferredLessonMedia, job_id)
            segment = await session.get(LessonSegment, segment_id)
            return seeded, job, segment

    return asyncio.run(run())


def test_a_finished_picture_on_an_own_lesson_is_approved_at_once(me):
    _, _, sessions = me
    seeded, job, segment = _finish_a_picture(sessions, _picture())

    assert job.status == "approved"
    assert job.approved_by == seeded.user_id
    assert segment.visual_variant["imageUrl"] == "https://example.invalid/picture.png"
    assert "visual" in segment.available_modalities


def test_a_picture_without_the_current_safety_stamp_stays_for_review(me):
    _, _, sessions = me
    _, job, segment = _finish_a_picture(sessions, _picture(stamp="an-old-policy"))

    assert job.status == "awaiting_review"
    assert segment.visual_variant is None


def test_an_approval_that_fails_leaves_the_media_for_review_and_the_job_finished(me):
    """An incomplete picture fails the approval's own read-back: kept, not lost."""

    _, _, sessions = me
    picture = _picture()
    del picture["image"]["caption"]
    _, job, segment = _finish_a_picture(sessions, picture)

    assert job.status == "awaiting_review"
    assert job.completed_at is not None
    assert segment.visual_variant is None


def test_a_held_section_is_placed_after_the_section_it_followed(me):
    """ME-K27: a held section never reaches the learner, so the detail says where it was."""

    from nevo.api.product_auth import credential_hasher
    from nevo.api.product_learning import _held_sections

    _, _, sessions = me

    async def run():
        seeded = await seed(
            sessions,
            SCENARIOS["team-2"].state,
            hash_password=credential_hasher().hash_password,
            now=datetime.now(UTC),
            password="seeded-Password-1",
        )
        lesson_id = seeded.lessons["interest"]
        async with sessions.begin() as session:
            rows = list(
                await session.scalars(
                    select(LessonSegment)
                    .where(LessonSegment.lesson_id == lesson_id)
                    .order_by(LessonSegment.sequence_order)
                )
            )
            rows[1].review_reasons = [*(rows[1].review_reasons or []), "safety_hold"]
            first = rows[0].id
        notes = [{"code": "lesson_text_refused_hard", "message": "Lydia's line."}]
        async with sessions() as session:
            with_message = await _held_sections(session, lesson_id, notes)
            # A count that doesn't match attaches no message rather than a wrong one.
            mismatched = await _held_sections(session, lesson_id, notes * 2)
        return first, with_message, mismatched

    first, with_message, mismatched = asyncio.run(run())
    assert with_message == [{"afterSegmentId": str(first), "message": "Lydia's line."}]
    assert mismatched == [{"afterSegmentId": str(first)}]
