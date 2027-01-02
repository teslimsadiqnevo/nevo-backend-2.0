"""Every fault the lesson repair worker found, and what became of it.

No learner is named and no lesson text is shown: the lesson's id and the
section's place in it are enough to find it.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.content_parsing.repair import FAULTS, RECURRING_LESSONS, RECURRING_WINDOW
from nevo.db.models.content import Lesson, LessonSegment
from nevo.db.models.lesson_repair import STATUSES, LessonRepair
from nevo.db.models.scheduled_job import ScheduledJobRun

ROWS = 200


async def build_lesson_repairs_report(
    session: AsyncSession, *, first: date, last: date, now: datetime | None = None
) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    window = (
        LessonRepair.found_at >= datetime.combine(first, time.min, tzinfo=UTC),
        LessonRepair.found_at < datetime.combine(last + timedelta(days=1), time.min, tzinfo=UTC),
    )
    counts = {
        str(status): int(count)
        for status, count in await session.execute(
            select(LessonRepair.status, func.count()).where(*window).group_by(LessonRepair.status)
        )
    }
    lessons = func.count(func.distinct(LessonRepair.lesson_id))
    recurring = await session.execute(
        select(LessonRepair.cause, lessons, func.count(LessonRepair.id))
        .join(Lesson, Lesson.id == LessonRepair.lesson_id)
        .where(LessonRepair.kind.in_(FAULTS), Lesson.created_at >= now - RECURRING_WINDOW)
        .group_by(LessonRepair.cause)
        .having(lessons >= RECURRING_LESSONS)
        .order_by(lessons.desc())
    )
    rows = await session.execute(
        select(LessonRepair, LessonSegment.sequence_order, Lesson.school_id, Lesson.id)
        .join(LessonSegment, LessonSegment.id == LessonRepair.segment_id)
        .join(Lesson, Lesson.id == LessonSegment.lesson_id)
        .where(*window)
        .order_by(LessonRepair.found_at.desc(), LessonRepair.id)
        .limit(ROWS)
    )
    job = await session.scalar(
        select(ScheduledJobRun).where(ScheduledJobRun.job_name == "lessons.repair")
    )
    return {
        "generatedAt": now.isoformat(),
        "counts": {status: counts.get(status, 0) for status in STATUSES},
        "found": sum(counts.values()),
        "lastRun": {
            "finishedAt": job.last_finished_at.isoformat() if job.last_finished_at else None,
            "status": job.last_status,
            "summary": job.last_summary or job.last_error,
        }
        if job is not None
        else None,
        "recurring": [
            {"cause": cause, "lessons": lesson_count, "sections": sections}
            for cause, lesson_count, sections in recurring
        ],
        "repairs": [
            {
                "repairId": str(repair.id),
                "lessonId": str(lesson_id),
                "section": section,
                "route": "individual" if school_id is None else "school",
                "kind": repair.kind,
                "cause": repair.cause,
                "status": repair.status,
                "note": repair.note,
                "foundAt": repair.found_at.isoformat(),
                "finishedAt": repair.finished_at.isoformat() if repair.finished_at else None,
            }
            for repair, section, school_id, lesson_id in rows
        ],
        "rowLimit": ROWS,
    }
