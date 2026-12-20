"""The mastery read: a state for each of the three levels, per learner, per concept.

S21, Lydia's engine specification of 26 November 2026, section 7. Four school
screens show mastery as two bars, understanding and reading, and hold that way
(the 9 November ruling) until the server holds per-level states. This is that
read. The screens switch to it together, in one release; the /me learner
view, which has no old model, takes it at once.

The three levels, named as the school proposal names them. The engine stores
the first as "knowledge"; nothing outside this module and the engine should
ever say so again:

    knowing_and_understanding, application, analysis_and_evaluation

Per level a learner is in one of three states, or in none:

    reached   the engine counts it as mastered - the same rule it uses to
              choose review work: probability at or above MASTERY_THRESHOLD
              with LEVEL_INDEPENDENT_PASSES passes without support.
    working   observed, at least one pass at this level, not yet reached.
    not       observed, and no pass at this level yet.
    (absent)  nothing observed at this level. Never guessed: an absent state
              and `not` are different facts and are drawn differently.

Reading is reported beside the levels and never as one. It says what the
material demands of the learner, not what they have mastered:

    at        reading is not what stands between them and the concept.
    support   reading is likely in the way: the engine's reading estimate is
              below its borderline, or it put their last miss down to the text.
    none      the concept has only been met in material that asks for very
              little reading, so there is nothing to say about it.
    (absent)  nothing observed.

The boundaries between working and not, and the meaning of reading `none`,
are this module's reading of the specification, which names the states and
not their edges. They are here and nowhere else, so a ruling changes one
place.

No score, no percentage and no probability leaves this module.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal
from uuid import UUID

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.content_parsing.concept_names import readable_concept_name
from nevo.db.models.frontend_support import Concept
from nevo.db.models.mastery import StudentConceptLevelMastery, StudentConceptMastery
from nevo.db.models.product import LessonQuestionAttempt
from nevo.domain.mastery.vocabulary import FailureAttribution
from nevo.intelligence.learning_runtime import MASTERY_THRESHOLD
from nevo.intelligence.progression import LEVEL_INDEPENDENT_PASSES
from nevo.mastery.engine import BORDERLINE_READING_THRESHOLD

Level = Literal["knowing_and_understanding", "application", "analysis_and_evaluation"]
LevelState = Literal["reached", "working", "not"]
ReadingState = Literal["at", "support", "none"]

#: In order: a learner works up through them.
LEVELS: tuple[Level, ...] = ("knowing_and_understanding", "application", "analysis_and_evaluation")

#: The engine's own names, which stay inside the engine and its tables.
_FROM_ENGINE: dict[str, Level] = {
    "knowledge": "knowing_and_understanding",
    "application": "application",
    "analysis": "analysis_and_evaluation",
}

#: Below this text density an item asks for very little reading (a sum, a
#: labelled diagram). Matches the engine's lightest weighting of reading.
TEXT_LIGHT = 0.2
#: What the engine assumes for a question that carries no density: heavy.
UNSTATED_DENSITY = 0.8


def level_from_engine(value: str) -> Level:
    return _FROM_ENGINE[value]


def level_state(row: StudentConceptLevelMastery | None) -> LevelState | None:
    if row is None or row.practice_count <= 0:
        return None
    if (
        row.mastery_probability >= MASTERY_THRESHOLD
        and row.independent_pass_count >= LEVEL_INDEPENDENT_PASSES
    ):
        return "reached"
    if row.independent_pass_count + row.supported_pass_count > 0:
        return "working"
    return "not"


def reading_state(
    row: StudentConceptMastery | None, *, max_text_density: float | None = None
) -> ReadingState | None:
    if row is None or row.practice_count <= 0:
        return None
    if max_text_density is not None and max_text_density < TEXT_LIGHT:
        return "none"
    if row.mastery_probability_reading < BORDERLINE_READING_THRESHOLD or (
        row.last_failure_attribution in {FailureAttribution.READING, FailureAttribution.MIXED}
    ):
        return "support"
    return "at"


def highest_reached(levels: dict[Level, LevelState]) -> Level | None:
    """The highest level reached in order: a gap stops the climb."""

    reached: Level | None = None
    for level in LEVELS:
        if levels.get(level) != "reached":
            break
        reached = level
    return reached


def next_level(reached: Level | None) -> Level | None:
    index = LEVELS.index(reached) + 1 if reached else 0
    return LEVELS[index] if index < len(LEVELS) else None


@dataclass(frozen=True)
class ConceptRead:
    concept_id: UUID
    concept_name: str
    #: Only the levels something was observed at.
    levels: dict[Level, LevelState] = field(default_factory=dict)
    reading: ReadingState | None = None
    #: When the learner last answered something on it. None on a class's read.
    last_seen_at: datetime | None = None

    @property
    def reached(self) -> Level | None:
        return highest_reached(self.levels)

    @property
    def working_towards(self) -> Level | None:
        return next_level(self.reached)


async def read_learner(
    session: AsyncSession, learner_id: UUID, *, concepts: ColumnElement[bool] | None = None
) -> list[ConceptRead]:
    """Every concept the learner has evidence on, with its level states."""

    return (await read_learners(session, [learner_id], concepts=concepts))[learner_id]


async def read_learners(
    session: AsyncSession,
    learner_ids: Iterable[UUID],
    *,
    concepts: ColumnElement[bool] | None = None,
) -> dict[UUID, list[ConceptRead]]:
    """read_learner for many learners at once: three queries, however many.

    Every learner asked for has an entry, empty when nothing is observed.
    """

    ids = list(dict.fromkeys(learner_ids))
    if not ids:
        return {}
    level_query = (
        select(StudentConceptLevelMastery, Concept)
        .join(Concept, Concept.id == StudentConceptLevelMastery.concept_id)
        .where(StudentConceptLevelMastery.student_id.in_(ids))
    )
    # Reading is read on its own: a concept with reading evidence and no
    # level evidence yet still appears, with its reading and no levels.
    reading_query = (
        select(StudentConceptMastery, Concept)
        .join(Concept, Concept.id == StudentConceptMastery.concept_id)
        .where(StudentConceptMastery.student_id.in_(ids))
    )
    if concepts is not None:
        level_query = level_query.where(concepts)
        reading_query = reading_query.where(concepts)

    by_learner: dict[UUID, dict[UUID, tuple[Concept, dict[Level, LevelState]]]] = {
        learner: {} for learner in ids
    }
    seen: dict[tuple[UUID, UUID], datetime] = {}

    def saw(learner: UUID, concept_id: UUID, at: datetime) -> None:
        key = (learner, concept_id)
        seen[key] = max(seen.get(key, at), at)

    for row, concept in (await session.execute(level_query)).all():
        saw(row.student_id, concept.id, row.last_updated)
        _, levels = by_learner[row.student_id].setdefault(concept.id, (concept, {}))
        state = level_state(row)
        if state is not None:
            levels[level_from_engine(row.mastery_level)] = state
    concept_key = LessonQuestionAttempt.question_snapshot["conceptId"].as_string()
    densest = {
        (learner, key): float(value)
        for learner, key, value in (
            await session.execute(
                select(
                    LessonQuestionAttempt.student_id,
                    concept_key,
                    func.max(
                        func.coalesce(
                            LessonQuestionAttempt.question_snapshot["textDensity"].as_float(),
                            UNSTATED_DENSITY,
                        )
                    ),
                )
                .where(LessonQuestionAttempt.student_id.in_(ids), concept_key.is_not(None))
                .group_by(LessonQuestionAttempt.student_id, concept_key)
            )
        ).all()
    }
    reading: dict[tuple[UUID, UUID], ReadingState | None] = {}
    for row, concept in (await session.execute(reading_query)).all():
        saw(row.student_id, concept.id, row.last_updated)
        by_learner[row.student_id].setdefault(concept.id, (concept, {}))
        reading[(row.student_id, concept.id)] = reading_state(
            row, max_text_density=densest.get((row.student_id, str(row.concept_id)))
        )

    result: dict[UUID, list[ConceptRead]] = {}
    for learner, by_concept in by_learner.items():
        items = [
            ConceptRead(
                concept_id=concept.id,
                concept_name=readable_concept_name(concept.name),
                levels=levels,
                reading=reading.get((learner, concept.id)),
                last_seen_at=seen.get((learner, concept.id)),
            )
            for concept, levels in by_concept.values()
            if levels or reading.get((learner, concept.id))
        ]
        # The id settles two concepts of one name, so the order never shuffles.
        result[learner] = sorted(
            items, key=lambda item: (item.concept_name.casefold(), str(item.concept_id))
        )
    return result


@dataclass(frozen=True)
class CohortCounts:
    learner_count: int
    #: Learners whose highest level reached, in order, is each level.
    at_level: dict[Level, int]
    #: Learners with evidence on the concept and no level reached yet.
    not_yet: int


async def cohort_counts(
    session: AsyncSession, learner_ids: Iterable[UUID], concept_id: UUID
) -> CohortCounts:
    """For a group on one concept: how many stand at each level.

    Counted over learners with any evidence on the concept, each once, at the
    highest level they have reached in order. The caller applies the floor.
    """

    ids = list(learner_ids)
    rows = (
        await session.scalars(
            select(StudentConceptLevelMastery).where(
                StudentConceptLevelMastery.concept_id == concept_id,
                StudentConceptLevelMastery.student_id.in_(ids),
            )
        )
        if ids
        else []
    )
    per_learner: dict[UUID, dict[Level, LevelState]] = {}
    for row in rows:
        state = level_state(row)
        if state is not None:
            per_learner.setdefault(row.student_id, {})[level_from_engine(row.mastery_level)] = state
    highest = Counter(highest_reached(levels) for levels in per_learner.values())
    return CohortCounts(
        learner_count=len(per_learner),
        at_level={level: highest.get(level, 0) for level in LEVELS},
        not_yet=highest.get(None, 0),
    )


# A class's own state (S60, L113). Decided here, from the per-pupil states
# above, so the app never adds pupils up itself. The edges are this module's
# reading of the ruling and live only here:
#
#   per level, over the pupils with a state at that level
#     reached   more than half of them reached it
#     not       more than half of them are `not`
#     working   anything else: the class is part-way
#     (absent)  no pupil observed at that level
#
#   reading, over the pupils with a reading state on the concept
#     support   at least half need support: half a class held back by the
#               text is the class's reading problem, not a few pupils'
#     none      more than half met it only in very light-reading material
#     at        anything else


def class_level_state(states: list[LevelState]) -> LevelState | None:
    if not states:
        return None
    counts = Counter(states)
    if counts["reached"] * 2 > len(states):
        return "reached"
    if counts["not"] * 2 > len(states):
        return "not"
    return "working"


def class_reading_state(states: list[ReadingState]) -> ReadingState | None:
    if not states:
        return None
    counts = Counter(states)
    if counts["support"] * 2 >= len(states):
        return "support"
    if counts["none"] * 2 > len(states):
        return "none"
    return "at"


def class_concepts(reads: dict[UUID, list[ConceptRead]]) -> list[ConceptRead]:
    """One ConceptRead per concept any pupil has evidence on, for the class."""

    names: dict[UUID, str] = {}
    levels: dict[UUID, dict[Level, list[LevelState]]] = {}
    reading: dict[UUID, list[ReadingState]] = {}
    for items in reads.values():
        for item in items:
            names[item.concept_id] = item.concept_name
            per_level = levels.setdefault(item.concept_id, {})
            for level, state in item.levels.items():
                per_level.setdefault(level, []).append(state)
            if item.reading is not None:
                reading.setdefault(item.concept_id, []).append(item.reading)
    result = []
    for concept_id, name in names.items():
        decided: dict[Level, LevelState] = {}
        for level in LEVELS:
            decision = class_level_state(levels.get(concept_id, {}).get(level, []))
            if decision is not None:
                decided[level] = decision
        result.append(
            ConceptRead(
                concept_id=concept_id,
                concept_name=name,
                levels=decided,
                reading=class_reading_state(reading.get(concept_id, [])),
            )
        )
    return sorted(result, key=lambda item: item.concept_name.casefold())


# D09d, the year-group counts screen (S122, Lydia's rulings of 8 Dec). Unlike
# cohort_counts above, which counts each child once at their highest level:
#
#   level columns   a child counts at every level they have reached, so a
#                   child at analysis is in all three ("reached").
#   not yet         children with data and no level reached: their own
#                   column, because they are the children who are stuck.
#   reading         children for whom reading is likely in the way (`support`).
#
# "With data" is level evidence, as the floor counts it on the single
# year-group read, so the two never disagree about whether a row shows.


@dataclass(frozen=True)
class YearGroupCounts:
    learner_count: int
    reached: dict[Level, int]
    not_yet: int
    reading_in_the_way: int


def year_group_counts(reads: Iterable[ConceptRead]) -> YearGroupCounts:
    """Counts over the children of one year group, each read on one concept."""

    with_data = [item for item in reads if item.levels]
    return YearGroupCounts(
        learner_count=len(with_data),
        reached={
            level: sum(1 for item in with_data if item.levels.get(level) == "reached")
            for level in LEVELS
        },
        not_yet=sum(
            1 for item in with_data if not any(s == "reached" for s in item.levels.values())
        ),
        reading_in_the_way=sum(1 for item in with_data if item.reading == "support"),
    )
