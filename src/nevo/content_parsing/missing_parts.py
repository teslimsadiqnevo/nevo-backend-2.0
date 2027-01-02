"""Fill in what a lesson was left without (2 Jan 2027).

A lesson is made even when one of its parts could not be: a reading version
the checks refused, a hint that never came, Practice a restart cut short. Run
after the repairs every 12 hours, this writes, for each section that lacks it:

- reading_versions: the simpler and the longer text;
- check_help: the hint and guiding questions on a check that has none;
- practice: its Practice items.

Audio and pictures are made again by the media worker, one at a time
(DeferredMediaWorker.refill_next).

Only what is missing is added, by the same writers and checks an upload uses.
On /me it is ready at once. In a school it waits for the teacher like the rest,
and a lesson whose versions or checks are signed off is left alone, because
adding one would lapse that approval. A section is tried once for each part;
an outage is not a try, up to MAX_TRIES. What was tried is in lesson_repairs.
"""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.content_parsing.repair import MAX_TRIES, RAW_TEXT_REASON, SETTLING
from nevo.db.models.account import User
from nevo.db.models.content import Lesson, LessonSegment
from nevo.db.models.lesson_repair import LessonRepair
from nevo.db.models.practice import PracticeItem
from nevo.domain.intelligence.vocabulary import ContentParseStatus

logger = logging.getLogger(__name__)

VERSIONS, HELP, PRACTICE = "reading_versions", "check_help", "practice"
KINDS = (VERSIONS, HELP, PRACTICE)
#: Lessons at once, and how long a run starts new ones for. The rest wait for the next.
AT_ONCE = 2
BUDGET = timedelta(minutes=8)
LESSON_SECONDS = 5 * 60
SECTIONS_AT_ONCE = 3


@dataclass(frozen=True, slots=True)
class Filled:
    found: int = 0
    filled: int = 0
    nothing: int = 0
    failed: int = 0
    waiting: int = 0

    def __str__(self) -> str:
        return (
            f"missing parts: found {self.found}, filled {self.filled}, left alone {self.nothing}, "
            f"failed {self.failed}, waiting {self.waiting}"
        )


def missing_versions(segment: Any) -> list[str]:
    held = segment.depth_variants if isinstance(segment.depth_variants, dict) else {}
    return [
        key
        for key in ("simplified", "expanded")
        if not isinstance(held.get(key), dict) or not held[key].get("body")
    ]


def missing_kinds(segment: Any, practised: set[tuple[UUID, str]]) -> list[str]:
    """What this section should have and has not."""

    from nevo.content_parsing.check_help import _lacks_help
    from nevo.content_parsing.depth import MIN_SOURCE_CHARS
    from nevo.content_parsing.practice import body_hash, supports_practice

    # The file's own text waits for its repair; held text is never written from.
    if {RAW_TEXT_REASON, "safety_hold"} & set(segment.review_reasons or ()):
        return []
    kinds = []
    if len(segment.body.strip()) >= MIN_SOURCE_CHARS and missing_versions(segment):
        kinds.append(VERSIONS)
    if any(
        isinstance(check, dict) and check.get("id") and _lacks_help(check)
        for check in segment.comprehension_checkpoints or []
    ):
        kinds.append(HELP)
    if supports_practice(segment) and (segment.id, body_hash(segment.body)) not in practised:
        kinds.append(PRACTICE)
    return kinds


async def _practised(session: AsyncSession, lesson_id: UUID | None = None) -> set[tuple[UUID, str]]:
    query = select(PracticeItem.segment_id, PracticeItem.source_hash)
    if lesson_id is not None:
        query = query.where(PracticeItem.lesson_id == lesson_id)
    return {(segment_id, digest) for segment_id, digest in await session.execute(query)}


async def find_missing(
    session: AsyncSession, *, now: datetime, lesson_id: UUID | None = None
) -> int:
    """Record every missing part not recorded before; how many were new."""

    practised = await _practised(session)
    known = {
        (segment_id, kind)
        for segment_id, kind in await session.execute(
            select(LessonRepair.segment_id, LessonRepair.kind).where(LessonRepair.kind.in_(KINDS))
        )
    }
    query = (
        select(
            LessonSegment.id,
            LessonSegment.lesson_id,
            LessonSegment.body,
            LessonSegment.content_type,
            LessonSegment.review_reasons,
            LessonSegment.depth_variants,
            LessonSegment.comprehension_checkpoints,
            LessonSegment.calculation_variant,
        )
        .join(Lesson, Lesson.id == LessonSegment.lesson_id)
        .join(User, User.id == Lesson.created_by_user_id)
        .where(
            Lesson.status.in_(
                (ContentParseStatus.COMPLETED, ContentParseStatus.COMPLETED_WITH_REVIEW)
            ),
            Lesson.created_at <= now - SETTLING,
            User.synthetic.is_(False),
        )
    )
    if lesson_id is not None:
        query = query.where(LessonSegment.lesson_id == lesson_id)
    segments = await session.execute(query)
    rows = [
        {"lesson_id": row.lesson_id, "segment_id": row.id, "kind": kind, "cause": f"no_{kind}"}
        for row in segments
        for kind in missing_kinds(row, practised)
        if (row.id, kind) not in known
    ]
    if not rows:
        return 0
    added = await session.scalars(
        insert(LessonRepair)
        .values(rows)
        .on_conflict_do_nothing(constraint="uq_lesson_repairs_segment_kind")
        .returning(LessonRepair.id)
    )
    return len(added.all())


async def _signed(session: AsyncSession, lesson: Lesson, kind: str) -> bool:
    """Whether a teacher has approved what this would add to."""

    from nevo.lesson_review import repositories

    review = {VERSIONS: "rewrites", HELP: "checks"}.get(kind)
    return (
        review is not None
        and lesson.school_id is not None
        and await repositories.latest_signoff(session, lesson.id, review) is not None
    )


async def _write_versions(
    sessions: async_sessionmaker[AsyncSession], parser: Any, lesson: Any, segments: Sequence[Any]
) -> set[UUID]:
    """Add the versions these sections lack; the sections an outage cost."""

    from pydantic import TypeAdapter

    from nevo.api.lesson_contracts import DepthVariants
    from nevo.content_parsing.depth import DepthVariantError
    from nevo.content_parsing.service import _depth_arguments
    from nevo.lesson_review.service import _lesson_safety_context
    from nevo.me.own_versions import approve_own_versions

    limit = asyncio.Semaphore(SECTIONS_AT_ONCE)
    lost: set[UUID] = set()

    async def one(segment: Any) -> None:
        async with limit:
            try:
                variants, model = await parser._depth_variants.generate(
                    **_depth_arguments(
                        segment,
                        lesson.created_by_user_id,
                        _lesson_safety_context(
                            lesson, segment, review_status="generation_pending_review"
                        ),
                        section_id=segment.segment_key,
                    )
                )
            except DepthVariantError:
                lost.add(segment.id)
                return
        if variants.empty:
            return
        written = (
            TypeAdapter(DepthVariants)
            .validate_python(variants.payload(model=model, source_body=segment.body))
            .model_dump(by_alias=True, mode="json")
        )
        async with sessions.begin() as session:
            held_lesson = await session.get(Lesson, segment.lesson_id, with_for_update=True)
            row = await session.get(LessonSegment, segment.id, with_for_update=True)
            if (
                held_lesson is None
                or row is None
                or row.body != segment.body
                or await _signed(session, held_lesson, VERSIONS)
            ):
                return
            new = {
                key: {**written[key], "reviewStatus": "pending"}
                for key in missing_versions(row)
                if isinstance(written.get(key), dict) and written[key].get("body")
            }
            if not new:
                return
            row.depth_variants = {**(row.depth_variants or {}), **new, "model": model}
            if held_lesson.school_id is None:
                approve_own_versions([row], held_lesson.created_by_user_id, datetime.now(UTC))
            else:
                row.review_reasons = list(
                    dict.fromkeys([*(row.review_reasons or []), "depth_variant_review_required"])
                )

    await asyncio.gather(*map(one, segments))
    return lost


async def _fill_lesson(
    sessions: async_sessionmaker[AsyncSession], parser: Any, lesson_id: UUID, now: datetime
) -> list[str]:
    """Try one lesson's waiting parts once; the statuses they end with."""

    from nevo.content_parsing.check_help import add_check_help
    from nevo.content_parsing.practice import add_practice

    async with sessions.begin() as session:
        lesson = await session.get(Lesson, lesson_id)
        repairs = list(
            await session.scalars(
                select(LessonRepair)
                .join(LessonSegment, LessonSegment.id == LessonRepair.segment_id)
                .where(
                    LessonSegment.lesson_id == lesson_id,
                    LessonRepair.kind.in_(KINDS),
                    LessonRepair.status == "waiting",
                    or_(LessonRepair.started_at.is_(None), LessonRepair.started_at < now),
                )
                .with_for_update(of=LessonRepair, skip_locked=True)
            )
        )
        if lesson is None or not repairs:
            return []
        for repair in repairs:
            repair.status, repair.started_at = "working", now
        signed = {kind for kind in KINDS if await _signed(session, lesson, kind)}
        segments = {
            item.id: item
            for item in await session.scalars(
                select(LessonSegment).where(
                    LessonSegment.id.in_([repair.segment_id for repair in repairs])
                )
            )
        }
    wanted: dict[str, list[UUID]] = defaultdict(list)
    for repair in repairs:
        if repair.kind not in signed:
            wanted[repair.kind].append(repair.segment_id)
    gateway, actor_id = parser._ai_gateway, lesson.created_by_user_id
    #: Sections an outage cost, by part. Their try is given back.
    lost: dict[str, set[UUID]] = {kind: set() for kind in KINDS}
    try:
        async with asyncio.timeout(LESSON_SECONDS):
            if wanted[VERSIONS]:
                lost[VERSIONS] = await _write_versions(
                    sessions, parser, lesson, [segments[key] for key in wanted[VERSIONS]]
                )
            if wanted[HELP]:
                # No new checks: the learners on this lesson began without them.
                helped = await add_check_help(
                    sessions, gateway, lesson_id, actor_id, new_checks=False
                )
                if not helped["helped"]:
                    lost[HELP] = set(wanted[HELP])
            if wanted[PRACTICE]:
                made = await add_practice(sessions, gateway, lesson_id, actor_id)
                if made["failed"]:
                    lost[PRACTICE] = set(wanted[PRACTICE])
    except Exception:
        logger.warning("Missing parts not filled lesson=%s", lesson_id, exc_info=True)
        lost = {kind: set(keys) for kind, keys in wanted.items()}
    async with sessions.begin() as session:
        practised = await _practised(session, lesson_id)
        ended = []
        for repair in repairs:
            row = await session.get(LessonRepair, repair.id, with_for_update=True)
            segment = await session.get(LessonSegment, repair.segment_id)
            if row is None or segment is None:
                continue
            row.finished_at = datetime.now(UTC)
            if row.kind in signed:
                row.status, row.note = "dismissed", "teacher_signed_off"
            elif row.kind not in missing_kinds(segment, practised):
                row.status, row.note = "repaired", None
            elif segment.id in lost.get(row.kind, ()):
                row.tries += 1
                spent = row.tries >= MAX_TRIES
                row.status, row.note = "failed" if spent else "waiting", "ai_unavailable"
                row.finished_at = row.finished_at if spent else None
            elif row.kind == PRACTICE:
                row.status, row.note = "dismissed", "nothing_to_practise"
            else:
                row.status, row.note = "failed", "did_not_pass_the_checks"
            ended.append(row.status)
    return ended


async def fill(
    sessions: async_sessionmaker[AsyncSession], parser: Any, *, lesson_id: UUID | None = None
) -> Filled:
    """Find what is missing and write it, newest lessons first."""

    now = datetime.now(UTC)
    async with sessions.begin() as session:
        found = await find_missing(session, now=now, lesson_id=lesson_id)
    async with sessions() as session:
        lessons = list(
            await session.scalars(
                select(Lesson.id)
                .where(
                    Lesson.id.in_(
                        select(LessonSegment.lesson_id)
                        .join(LessonRepair, LessonRepair.segment_id == LessonSegment.id)
                        .where(LessonRepair.kind.in_(KINDS), LessonRepair.status == "waiting")
                    )
                )
                .order_by(Lesson.created_at.desc())
            )
        )
    if lesson_id is not None:
        lessons = [key for key in lessons if key == lesson_id]
    limit = asyncio.Semaphore(AT_ONCE)

    async def one(key: UUID) -> list[str]:
        async with limit:
            if datetime.now(UTC) > now + BUDGET:
                return []
            return await _fill_lesson(sessions, parser, key, now)

    ended = [status for found_ in await asyncio.gather(*map(one, lessons)) for status in found_]
    result = Filled(
        found=found,
        filled=ended.count("repaired"),
        nothing=ended.count("dismissed"),
        failed=ended.count("failed"),
        waiting=ended.count("waiting"),
    )
    logger.info("Lesson %s", result)
    return result
