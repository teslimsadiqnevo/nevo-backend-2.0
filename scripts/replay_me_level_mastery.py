"""Replay /me answers given before per-level mastery was switched on for /me.

LEVEL_MASTERY_COLLECTION_ME went on at 14:55:53 UTC on 11 Dec 2026 (Heroku
v61). Answers /me learners gave before then updated everything except the
per-level mastery the /me progress screen reads. This runs only that step,
apply_level_mastery, the same code a live answer runs, in the order the
answers were given, dating any level strengthened by when its answer was.

Only learners with no per-level mastery yet are replayed, so a second run
changes nothing. Previews unless --write is given; --write is one transaction.

    python scripts/replay_me_level_mastery.py           # preview
    python scripts/replay_me_level_mastery.py --write   # apply
"""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import exists, select

from nevo.content_parsing.concept_names import readable_concept_name
from nevo.core.config import get_settings
from nevo.db.models.account import User
from nevo.db.models.frontend_support import Concept
from nevo.db.models.mastery import StudentConceptLevelMastery, StudentConceptMastery
from nevo.db.models.product import LessonQuestionAttempt
from nevo.db.session import create_engine, create_session_factory
from nevo.domain.mastery.entities import MasteryState
from nevo.intelligence.learner_scope import concept_reachable
from nevo.intelligence.learning_runtime import _effective_hints, apply_level_mastery

SWITCHED_ON = datetime(2026, 12, 11, 14, 55, 53, tzinfo=UTC)
SEEDED = "%@seed.nevo.example"


async def replay(*, write: bool) -> Counter[str]:
    settings = get_settings()
    if not settings.collects_level_mastery_for(individual=True):
        raise SystemExit("Per-level mastery is off for /me; nothing would count.")
    sessions = create_session_factory(create_engine(settings.database_url))
    tally: Counter[str] = Counter()
    async with sessions() as session:
        learners = list(
            await session.scalars(
                select(User).where(
                    User.school_id.is_(None),
                    User.account_type == "individual",
                    User.retention_purged_at.is_(None),
                    ~User.email.like(SEEDED),
                    ~exists().where(StudentConceptLevelMastery.student_id == User.id),
                )
            )
        )
        for user in learners:
            attempts = list(
                await session.scalars(
                    select(LessonQuestionAttempt)
                    .where(
                        LessonQuestionAttempt.student_id == user.id,
                        LessonQuestionAttempt.submitted_at < SWITCHED_ON,
                        LessonQuestionAttempt.source.in_(["checkpoint", "assessment"]),
                    )
                    .order_by(
                        LessonQuestionAttempt.submitted_at, LessonQuestionAttempt.attempt_number
                    )
                )
            )
            seen_correct: set[tuple[object, str, str]] = set()
            for attempt in attempts:
                tally["answers"] += 1
                key = (attempt.session_id, attempt.question_id, attempt.source)
                # As apply_marked_attempt: unmarked answers and a repeat
                # pass on a question already passed count for nothing.
                if attempt.correct is None or (attempt.correct and key in seen_correct):
                    tally["skipped: unmarked or repeat pass"] += 1
                    continue
                if attempt.correct:
                    seen_correct.add(key)
                question = attempt.question_snapshot
                concept_id = question.get("conceptId")
                concept = await session.get(Concept, UUID(str(concept_id))) if concept_id else None
                if concept is None or not await concept_reachable(session, user, concept):
                    tally["skipped: no idea to credit"] += 1
                    continue
                row = await session.scalar(
                    select(StudentConceptMastery).where(
                        StudentConceptMastery.student_id == user.id,
                        StudentConceptMastery.concept_id == concept.id,
                    )
                )
                if row is None:
                    tally["skipped: no idea to credit"] += 1
                    continue
                state = MasteryState(
                    **{
                        name: getattr(row, name)
                        for name in MasteryState.__dataclass_fields__
                        if name != "concept_name"
                    },
                    concept_name=readable_concept_name(concept.name),
                )
                counted = await apply_level_mastery(
                    session,
                    user,
                    concept,
                    attempt,
                    state=state,
                    effective_hints=await _effective_hints(session, attempt, question),
                    at=attempt.submitted_at,
                )
                tally["counted" if counted else "skipped: not a reviewed levelled question"] += 1
                # Each live answer is its own transaction; without autoflush the
                # next answer would not see a level row this one just made.
                await session.flush()
        tally["level rows now"] = len(
            list(
                await session.scalars(
                    select(StudentConceptLevelMastery.id).where(
                        StudentConceptLevelMastery.student_id.in_([u.id for u in learners])
                    )
                )
            )
        )
        tally["learners"] = len(learners)
        if write:
            await session.commit()
        else:
            await session.rollback()
    return tally


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    for name, count in sorted(asyncio.run(replay(write=args.write)).items()):
        print(f"{name}: {count}")
    print("written" if args.write else "preview only, nothing written")


if __name__ == "__main__":
    main()
