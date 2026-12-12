"""Give existing lessons what new ones get as they are prepared.

Hints and guiding questions for every check and a check for every
explanation part (nevo.content_parsing.check_help), and with --transfer the
real-world application sets too (nevo.content_parsing.transfer_sets). The
same guards as at upload: nothing written over what is there, nothing into
a school lesson whose checks are signed off, a failed lesson skipped.

Dry run by default: lists what each lesson is missing. --apply writes.
Run outside school hours, so no child is midway through a lesson it changes.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from uuid import UUID

from sqlalchemy import select

from nevo.ai_gateway.config import AiGatewaySettings
from nevo.ai_gateway.wiring import build_ai_gateway
from nevo.content_parsing.check_help import MIN_WORDS, NEEDS_A_CHECK, _lacks_help
from nevo.core.config import get_settings
from nevo.db.models.content import Lesson, LessonSegment
from nevo.db.session import create_engine, create_session_factory


def _missing(lesson: Lesson, segments: list[LessonSegment]) -> dict[str, int]:
    checks = [c for s in segments for c in s.comprehension_checkpoints or [] if isinstance(c, dict)]
    final = [
        i for i in lesson.assessment or [] if isinstance(i, dict) and not i.get("transferKind")
    ]
    return {
        "checksWithoutHelp": sum(_lacks_help(c) for c in [*checks, *final]),
        "partsWithoutCheck": sum(
            1
            for s in segments
            if not s.comprehension_checkpoints
            and s.content_type in NEEDS_A_CHECK
            and len(s.body.split()) >= MIN_WORDS
            and "safety_hold" not in (s.review_reasons or [])
        ),
    }


async def run(*, apply: bool, transfer: bool, lesson_id: UUID | None) -> None:
    engine = create_engine(get_settings().database_url)
    sessions = create_session_factory(engine)
    gateway = build_ai_gateway(sessions, AiGatewaySettings()) if apply else None
    totals = {"lessons": 0, "helped": 0, "checks": 0, "transferSets": 0}
    try:
        async with sessions() as session:
            query = select(Lesson).where(Lesson.status.in_(("completed", "completed_with_review")))
            if lesson_id:
                query = query.where(Lesson.id == lesson_id)
            lessons = list(await session.scalars(query.order_by(Lesson.created_at)))
        for lesson in lessons:
            async with sessions() as session:
                segments = list(
                    await session.scalars(
                        select(LessonSegment).where(LessonSegment.lesson_id == lesson.id)
                    )
                )
            missing = _missing(lesson, segments)
            if not any(missing.values()) and not transfer:
                continue
            totals["lessons"] += 1
            line: dict[str, object] = {"lesson": str(lesson.id), **missing}
            if apply and gateway is not None and lesson.created_by_user_id:
                from nevo.content_parsing.check_help import add_check_help

                written = await add_check_help(
                    sessions, gateway, lesson.id, lesson.created_by_user_id
                )
                totals["helped"] += written["helped"]
                totals["checks"] += written["checks"]
                line.update(written)
                if transfer:
                    from nevo.content_parsing.transfer_sets import add_transfer_sets

                    sets = await add_transfer_sets(
                        sessions, gateway, lesson.id, lesson.created_by_user_id
                    )
                    totals["transferSets"] += sets
                    line["transferSets"] = sets
            print(json.dumps(line))
        print(json.dumps({"applied": apply, **totals}))
    finally:
        if gateway is not None:
            await gateway.close()
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="Write; without it, only report")
    parser.add_argument("--transfer", action="store_true", help="Also add application sets")
    parser.add_argument("--lesson-id", type=UUID, help="One lesson only")
    args = parser.parse_args()
    asyncio.run(run(apply=args.apply, transfer=args.transfer, lesson_id=args.lesson_id))


if __name__ == "__main__":
    main()
