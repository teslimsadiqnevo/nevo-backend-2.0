"""Write Practice for lessons that were prepared before it existed.

Dry run by default: how many sections each lesson would send. --apply writes.
Only adds, and only where a section has nothing for its present text, so a
second run costs nothing for what the first wrote. School items wait for a
teacher; a /me learner's own are ready at once (nevo.content_parsing.practice).
"""

from __future__ import annotations

import argparse
import asyncio
import json
from uuid import UUID

from sqlalchemy import select

from nevo.ai_gateway.config import AiGatewaySettings
from nevo.ai_gateway.wiring import build_ai_gateway
from nevo.content_parsing.practice import add_practice, body_hash, supports_practice
from nevo.core.config import get_settings
from nevo.db.models.content import Lesson, LessonSegment
from nevo.db.models.practice import PracticeItem
from nevo.db.session import create_engine, create_session_factory


async def run(*, apply: bool, lesson_id: UUID | None, limit: int | None) -> None:
    engine = create_engine(get_settings().database_url)
    sessions = create_session_factory(engine)
    gateway = build_ai_gateway(sessions, AiGatewaySettings()) if apply else None
    totals = {"lessons": 0, "sections": 0, "items": 0, "failed": 0}
    try:
        async with sessions() as session:
            query = select(Lesson).where(Lesson.status.in_(("completed", "completed_with_review")))
            if lesson_id:
                query = query.where(Lesson.id == lesson_id)
            lessons = list(await session.scalars(query.order_by(Lesson.created_at.desc())))
        for lesson in lessons:
            if limit is not None and totals["lessons"] >= limit:
                break
            async with sessions() as session:
                segments = list(
                    await session.scalars(
                        select(LessonSegment).where(LessonSegment.lesson_id == lesson.id)
                    )
                )
                held = {
                    (row.segment_id, row.source_hash)
                    for row in await session.scalars(
                        select(PracticeItem).where(PracticeItem.lesson_id == lesson.id)
                    )
                }
            wanted = [
                s
                for s in segments
                if supports_practice(s) and (s.id, body_hash(s.body)) not in held
            ]
            if not wanted:
                continue
            totals["lessons"] += 1
            line: dict[str, object] = {"lesson": str(lesson.id), "sections": len(wanted)}
            if gateway is not None and lesson.created_by_user_id:
                written = await add_practice(
                    sessions, gateway, lesson.id, lesson.created_by_user_id
                )
                totals["items"] += written["items"]
                totals["failed"] += written["failed"]
                line.update(written)
            totals["sections"] += len(wanted)
            print(json.dumps(line), flush=True)
        print(json.dumps({"applied": apply, **totals}))
    finally:
        if gateway is not None:
            await gateway.close()
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="Write; without it, only report")
    parser.add_argument("--lesson-id", type=UUID, help="One lesson only")
    parser.add_argument("--limit", type=int, help="At most this many lessons, newest first")
    args = parser.parse_args()
    asyncio.run(run(apply=args.apply, lesson_id=args.lesson_id, limit=args.limit))


if __name__ == "__main__":
    main()
