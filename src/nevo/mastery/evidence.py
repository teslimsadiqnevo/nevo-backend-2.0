"""Capture observations in the answer transaction, without storing answer text.

Only the live marked-attempt path writes here. Legacy level replays remain
reconstructions and do not manufacture observed transitions.
"""

import hashlib
import json
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.core.config import get_settings
from nevo.db.models.account import StudentClassEnrollment, User
from nevo.db.models.frontend_support import Concept
from nevo.db.models.mastery import StudentConceptLevelMastery
from nevo.db.models.mastery_evidence import MasteryTransitionEvidence
from nevo.db.models.product import LessonQuestionAttempt
from nevo.domain.mastery.entities import MasteryState


@dataclass(frozen=True)
class LevelUpdateEvidence:
    status: str
    before: dict[str, object] | None = None
    after: dict[str, object] | None = None

    @property
    def collected(self) -> bool:
        return self.status == "collected"


def level_snapshot(row: StudentConceptLevelMastery | None) -> dict[str, object] | None:
    if row is None:
        return None
    # Local import: the existing shared reader also imports the runtime.
    # Reuse its state rule rather than maintaining a second set of thresholds.
    from nevo.mastery.read import level_state

    return {
        "state": level_state(row) or "no_evidence",
        "probability": row.mastery_probability,
        "practiceCount": row.practice_count,
        "independentPassCount": row.independent_pass_count,
        "supportedPassCount": row.supported_pass_count,
        "strengthenedAt": row.strengthened_at.isoformat() if row.strengthened_at else None,
    }


def mastery_snapshot(state: MasteryState) -> dict[str, object]:
    return {
        "conceptProbability": state.mastery_probability_concept,
        "readingProbability": state.mastery_probability_reading,
        "practiceCount": state.practice_count,
        "guessProbability": state.guess_probability,
        "slipProbability": state.slip_probability,
        "transitionProbability": state.transition_probability,
        "modelVersion": state.model_version,
        "seedSource": state.seeding_source,
        "failureAttribution": state.last_failure_attribution.value,
        "lastResponseCorrect": state.last_response_correct,
        "attentionWeights": {str(key): value for key, value in state.attention_weights.items()},
    }


async def recorded_attempt(session: AsyncSession, attempt: LessonQuestionAttempt) -> bool:
    # The session factory disables autoflush. Include evidence awaiting the
    # same commit as well as rows already in the database.
    return any(
        isinstance(row, MasteryTransitionEvidence) and row.attempt_id == attempt.id
        for row in session.new
    ) or bool(
        await session.scalar(
            select(MasteryTransitionEvidence.id).where(
                MasteryTransitionEvidence.attempt_id == attempt.id
            )
        )
    )


async def record_transition(
    session: AsyncSession,
    user: User,
    concept: Concept,
    attempt: LessonQuestionAttempt,
    *,
    before: MasteryState,
    after: MasteryState,
    started_from_seed: bool,
    level: LevelUpdateEvidence,
    effective_hints: int,
) -> None:
    from nevo.intelligence.learner_scope import is_individual
    from nevo.intelligence.learning_runtime import MASTERY_THRESHOLD, minimum_reading_time
    from nevo.intelligence.progression import LEVEL_INDEPENDENT_PASSES

    settings = get_settings()
    individual = is_individual(user)
    classes = (
        list(
            await session.scalars(
                select(StudentClassEnrollment.class_id)
                .where(StudentClassEnrollment.student_id == user.id)
                .order_by(StudentClassEnrollment.class_id)
            )
        )
        if not individual
        else []
    )
    question_level = attempt.question_snapshot.get("masteryLevel")
    session.add(
        MasteryTransitionEvidence(
            student_id=user.id,
            attempt_id=attempt.id,
            lesson_id=attempt.lesson_id,
            session_id=attempt.session_id,
            concept_id=concept.id,
            segment_id=attempt.segment_id,
            question_id=attempt.question_id,
            source=attempt.source,
            route="individual" if individual else "school",
            school_id=user.school_id,
            class_ids=[str(value) for value in classes],
            synthetic=user.synthetic,
            occurred_at=attempt.submitted_at,
            evidence_version=1,
            question_version=hashlib.sha256(
                json.dumps(
                    attempt.question_snapshot, sort_keys=True, separators=(",", ":")
                ).encode()
            ).hexdigest(),
            marking_key_version=attempt.marking_key_version,
            attempt_context={
                "correct": attempt.correct,
                "attemptNumber": attempt.attempt_number,
                "effectiveHintCount": effective_hints,
                "supported": bool(
                    effective_hints or attempt.question_snapshot.get("supportStatus") == "supported"
                ),
                "responseTimeMs": attempt.response_time_ms,
                "minimumResponseTimeMs": minimum_reading_time(attempt.question_snapshot),
                "offlineMarked": attempt.offline_marked,
                "serverVerifiedAt": attempt.server_verified_at.isoformat()
                if attempt.server_verified_at
                else None,
            },
            started_from_seed=started_from_seed,
            mastery_before=mastery_snapshot(before),
            mastery_after=mastery_snapshot(after),
            mastery_level=question_level
            if question_level in {"knowledge", "application", "analysis"}
            else None,
            level_status=level.status,
            level_before=level.before,
            level_after=level.after,
            collection_context={
                "schoolCollectionEnabled": settings.collects_level_mastery_for(individual=False),
                "individualCollectionEnabled": settings.collects_level_mastery_for(individual=True),
                "focusTimingVerified": settings.focus_timing_verified,
                "levelRuleVersion": 1,
                "masteryThreshold": MASTERY_THRESHOLD,
                "independentPasses": LEVEL_INDEPENDENT_PASSES,
                "cohortBasis": "enrollment_at_processing",
            },
        )
    )
