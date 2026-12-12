"""Probe items from the checks of school lessons prepared before banks were built.

A school lesson tied to a school subject adds its choice checks to that
subject's probe bank as it is prepared (content_parsing.repositories). Older
lessons, and lessons whose subject was named later, never did, so most
subjects a school teaches had no bank and every pupil started them at the
same conservative prior (Lydia's ruling of 20 October: no bank, no placement).

This adds the same items those lessons would have added, with the same
filters (a choice question that stands on its own, with its answer among its
options), the starting difficulty set by the check's level, and never twice.
A subject gaining a bank reopens the probe for waiting pupils, as before.

Dry run by default; --apply writes. No model calls.
"""

from __future__ import annotations

import argparse
import asyncio
import json

from sqlalchemy import select

from nevo.core.config import get_settings
from nevo.db.models.content import Lesson, LessonSegment
from nevo.db.models.probe import ProbeItem
from nevo.db.models.subject import SchoolSubject
from nevo.db.session import create_engine, create_session_factory
from nevo.probe.presentation import standalone_question
from nevo.probe.selection import starting_difficulty
from nevo.subjects.resolution import normalise


def _item(check: dict, lesson: Lesson, subject: SchoolSubject) -> ProbeItem | None:
    answer, options = check.get("answerKey"), check.get("options")
    prompt = str(check.get("prompt") or "").strip()
    if (
        check.get("answerType") != "single_choice"
        or answer is None
        or isinstance(answer, list)
        or not isinstance(options, list)
        or len(options) < 2
        or not any(isinstance(o, dict) and o.get("value") == answer for o in options)
        or not standalone_question(prompt)
    ):
        return None
    return ProbeItem(
        school_id=lesson.school_id,
        school_subject_id=subject.id,
        question=prompt,
        options=[{**o, "value": f"option-{n}"} for n, o in enumerate(options, start=1)],
        correct_option=next(
            f"option-{n}" for n, o in enumerate(options, start=1) if o.get("value") == answer
        ),
        concept_id=check.get("conceptId"),
        lesson_id=lesson.id,
        difficulty=starting_difficulty(check.get("masteryLevel")),
    )


async def run(*, apply: bool) -> None:
    engine = create_engine(get_settings().database_url)
    sessions = create_session_factory(engine)
    added = 0
    try:
        async with sessions.begin() as session:
            lessons = list(
                await session.scalars(
                    select(Lesson).where(
                        Lesson.school_id.is_not(None),
                        Lesson.subject.is_not(None),
                        Lesson.status.in_(("completed", "completed_with_review")),
                    )
                )
            )
            for lesson in lessons:
                subject = await session.scalar(
                    select(SchoolSubject).where(
                        SchoolSubject.school_id == lesson.school_id,
                        SchoolSubject.normalised_name == normalise(lesson.subject or ""),
                    )
                )
                if subject is None:
                    continue
                present = set(
                    await session.scalars(
                        select(ProbeItem.question).where(ProbeItem.lesson_id == lesson.id)
                    )
                )
                segments = await session.scalars(
                    select(LessonSegment).where(LessonSegment.lesson_id == lesson.id)
                )
                new = []
                for segment in segments:
                    for check in segment.comprehension_checkpoints or []:
                        item = _item(check, lesson, subject) if isinstance(check, dict) else None
                        if item is not None and item.question not in present:
                            present.add(item.question)
                            new.append(item)
                if new:
                    added += len(new)
                    print(
                        json.dumps(
                            {"lesson": str(lesson.id), "subject": subject.name, "items": len(new)}
                        )
                    )
                    if apply:
                        session.add_all(new)
            if not apply:
                await session.rollback()
        print(json.dumps({"applied": apply, "items": added}))
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="Write; without it, only report")
    asyncio.run(run(apply=parser.parse_args().apply))


if __name__ == "__main__":
    main()
