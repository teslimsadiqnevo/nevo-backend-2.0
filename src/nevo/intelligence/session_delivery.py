from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.domain.intelligence.entities import LearnerProfileSnapshot
from nevo.intelligence.accommodation_repositories import SqlAlchemyAccommodationPatternRepository
from nevo.intelligence.accommodations import UdlAccommodationInferenceEngine
from nevo.intelligence.learner_state import learner_state

if TYPE_CHECKING:
    from nevo.api.response_models import EngineConfig


async def lesson_delivery_config(session: AsyncSession, student, lesson_id: UUID):
    from nevo.db.models.signal_event import LessonSession

    sitting = await session.scalar(
        select(LessonSession)
        .where(
            LessonSession.student_id == student.id,
            LessonSession.lesson_id == lesson_id,
            LessonSession.completion_status == "in_progress",
            LessonSession.ended_at.is_(None),
        )
        .order_by(LessonSession.started_at.desc())
        .limit(1)
    )
    return (
        ((sitting.delivery_state or {}).get("engineConfig") if sitting else None)
        or student.engine_config
        or {}
    )


def apply_learner_state(
    config: EngineConfig, state: LearnerProfileSnapshot, baseline: Mapping[str, Any]
) -> None:
    """Start a lesson where the learner's own lessons put them, not only onboarding.

    The same rule onboarding sets these by: strong support for a working
    memory of two or less, or an onboarding accuracy under seventy percent.
    """
    from nevo.domain.intelligence.vocabulary import ScaffoldingLevel

    if state.attention_span is not None:
        config.pacing.attention_window_minutes = state.attention_span
    memory = state.working_memory_capacity
    if memory is None:
        return
    accuracy = baseline.get("comprehension_accuracy")
    needs_support = memory <= 2 or (accuracy is not None and float(accuracy) < 0.7)
    config.support.initial_scaffold_level = (
        ScaffoldingLevel.STRONG if needs_support else ScaffoldingLevel.STANDARD
    )
    config.support.comprehension_check_interval = 2 if memory <= 2 else 3


async def delivery_snapshot(session: AsyncSession, student, lesson_session=None):
    """Freeze only session delivery, never an accommodation label on a user."""
    from nevo.api.response_models import EngineConfig

    if lesson_session is not None and lesson_session.delivery_state:
        from nevo.intelligence.delivery_preferences import delivery_for_read

        return delivery_for_read(lesson_session)
    aggregate = await SqlAlchemyAccommodationPatternRepository(
        async_sessionmaker(session.bind, expire_on_commit=False)
    ).aggregate_for_student(student_id=student.id)
    analysis = UdlAccommodationInferenceEngine().analyse(student_id=student.id, aggregate=aggregate)
    active = [signal.accommodation.value for signal in analysis.active]
    config = EngineConfig.model_validate(student.engine_config or {})
    config.support.number_problems_step_by_step = (
        config.support.number_problems_step_by_step or "numerical" in active
    )
    config.support.numerical_visuals = config.support.numerical_visuals or "numerical" in active
    config.support.shorter_text_blocks = config.support.shorter_text_blocks or bool(
        {"reading", "attention"} & set(active)
    )
    config.support.pause_between_segments = (
        config.support.pause_between_segments or "attention" in active
    )
    state = await learner_state(session, student)
    if state.from_lessons:
        apply_learner_state(config, state, student.baseline_profile or {})
    if "reading" in active:
        config.reading.font_scale = 1.15
        config.reading.line_spacing = 1.8
        config.reading.contrast = "soft"
    if lesson_session is not None and lesson_session.delivery_depth == "lower":
        from nevo.domain.intelligence.vocabulary import ScaffoldingLevel

        config.support.initial_scaffold_level = ScaffoldingLevel.STRONG
        config.support.shorter_text_blocks = True
        config.support.pause_between_segments = True
        config.reading.segment_word_target = min(80, config.reading.segment_word_target)
    snapshot = {
        "engineConfig": config.model_dump(by_alias=True, mode="json"),
        "accommodations": active,
        "capturedAt": datetime.now(UTC).isoformat(),
        "accommodationEvidence": [
            {
                "accommodation": signal.accommodation.value,
                "frontendSignal": signal.frontend_signal,
                "evidence": list(signal.evidence),
                "lessonCount": signal.lesson_count,
            }
            for signal in analysis.active
        ],
    }
    if lesson_session is not None:
        from nevo.intelligence.format_memory import usual_format

        # Lydia, 21 Dec: the learner's own pattern takes over the moment one
        # exists; until then onboarding's read-aloud decides the first lesson.
        usual = await usual_format(session, student.id)
        if usual is not None:
            if usual != "text":
                snapshot["openingFormat"] = usual
        elif await _first_lesson_opens_on_listen(session, student, lesson_session):
            snapshot["openingFormat"] = "audio"
        lesson_session.delivery_state = snapshot
    return snapshot


async def _first_lesson_opens_on_listen(
    session: AsyncSession, student: Any, lesson_session: Any
) -> bool:
    """Lydia, 21 Dec: onboarding's read-aloud decides the first lesson only.

    "used" is the one state that counts; a learner who saw the control and
    left it, never had it, or has nothing recorded opens on reading.
    """
    from nevo.db.models.signal_event import LessonSession

    read_aloud = (student.baseline_profile or {}).get("read_aloud") or {}
    if not isinstance(read_aloud, Mapping) or read_aloud.get("state") != "used":
        return False
    earlier = await session.scalar(
        select(LessonSession.id)
        .where(
            LessonSession.student_id == student.id,
            LessonSession.id != lesson_session.id,
        )
        .limit(1)
    )
    return earlier is None
