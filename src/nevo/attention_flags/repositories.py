import uuid
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.attention_flags.service import session_engagement_score
from nevo.db.models.account import User
from nevo.db.models.attention_flag import (
    AttentionFlag,
    Escalation,
    InterventionRecommendation,
)
from nevo.db.models.signal_event import LessonSession, SignalEvent
from nevo.domain.attention_flags.entities import (
    AttentionDetectionContext,
    AttentionFlagDraft,
    AttentionFlagRecord,
    InterventionRecommendationRecord,
    SessionEngagementSnapshot,
)


class SqlAlchemyAttentionFlagRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def load_detection_context(
        self,
        *,
        student_id: UUID,
    ) -> AttentionDetectionContext:
        async with self._sessions() as session:
            lesson_sessions = (
                await session.scalars(
                    select(LessonSession)
                    .where(LessonSession.student_id == student_id)
                    .order_by(LessonSession.started_at.desc())
                    .limit(8)
                )
            ).all()
            ordered_sessions = tuple(sorted(lesson_sessions, key=lambda item: item.started_at))
            session_ids = [item.id for item in ordered_sessions]
            events_by_session: dict[UUID, list[SignalEvent]] = {
                session_id: [] for session_id in session_ids
            }
            if session_ids:
                events = (
                    await session.scalars(
                        select(SignalEvent)
                        .where(
                            SignalEvent.student_id == student_id,
                            SignalEvent.session_id.in_(session_ids),
                        )
                        .order_by(SignalEvent.timestamp)
                    )
                ).all()
                for event in events:
                    events_by_session.setdefault(event.session_id, []).append(event)
            return AttentionDetectionContext(
                student_id=student_id,
                sessions=tuple(
                    SessionEngagementSnapshot(
                        session_id=lesson_session.id,
                        started_at=lesson_session.started_at,
                        engagement_score=session_engagement_score(
                            events_by_session.get(lesson_session.id, ())
                        ),
                        event_count=len(events_by_session.get(lesson_session.id, ())),
                        lesson_id=lesson_session.lesson_id,
                    )
                    for lesson_session in ordered_sessions
                ),
            )

    async def reconcile_attention_flag(
        self,
        student_id: UUID,
        draft: AttentionFlagDraft | None,
    ) -> tuple[AttentionFlagRecord | None, bool]:
        async with self._sessions.begin() as session:
            await session.scalar(select(User.id).where(User.id == student_id).with_for_update())
            active = list(
                await session.scalars(
                    select(AttentionFlag)
                    .where(
                        AttentionFlag.student_id == student_id, AttentionFlag.resolved_at.is_(None)
                    )
                    .order_by(AttentionFlag.generated_at.desc())
                )
            )
            matching = next(
                (
                    item
                    for item in active
                    if draft is not None and item.flag_type == draft.flag_type
                ),
                None,
            )
            now = datetime.now(UTC)
            for item in active:
                if item is not matching:
                    item.resolved_at = now
            if draft is None:
                return None, False
            if matching is not None:
                return AttentionFlagRecord(
                    id=matching.id,
                    student_id=matching.student_id,
                    flag_type=matching.flag_type,
                    description=matching.description,
                    generated_at=matching.generated_at,
                ), False
            record = AttentionFlag(
                id=uuid.uuid4(),
                student_id=draft.student_id,
                flag_type=draft.flag_type,
                description=draft.description,
                evidence_series=[
                    score
                    for score in (draft.baseline_score, draft.current_score)
                    if score is not None
                ],
                action_targets=["view_student", "open_recommendation"],
            )
            session.add(record)
            await session.flush()
            return AttentionFlagRecord(
                id=record.id,
                student_id=record.student_id,
                flag_type=record.flag_type,
                description=record.description,
                generated_at=record.generated_at,
            ), True

    async def create_intervention_recommendation(
        self,
        *,
        attention_flag_id: UUID,
        student_id: UUID,
        recommendation_text: str,
        ai_gateway_call_id: UUID | None,
        lesson_id: UUID | None,
    ) -> InterventionRecommendationRecord:
        async with self._sessions.begin() as session:
            record = InterventionRecommendation(
                id=uuid.uuid4(),
                attention_flag_id=attention_flag_id,
                student_id=student_id,
                recommendation_text=recommendation_text,
                ai_gateway_call_id=ai_gateway_call_id,
                lesson_id=lesson_id,
            )
            session.add(record)
            await session.flush()
            return InterventionRecommendationRecord(
                id=record.id,
                attention_flag_id=record.attention_flag_id,
                student_id=record.student_id,
                recommendation_text=record.recommendation_text,
                ai_gateway_call_id=record.ai_gateway_call_id,
                lesson_id=record.lesson_id,
                generated_at=record.generated_at,
            )

    async def recent_recommendations(
        self,
        *,
        student_id: UUID,
        limit: int,
    ) -> list[InterventionRecommendationRecord]:
        async with self._sessions() as session:
            rows = (
                await session.scalars(
                    select(InterventionRecommendation)
                    .where(InterventionRecommendation.student_id == student_id)
                    .order_by(InterventionRecommendation.generated_at.desc())
                    .limit(limit)
                )
            ).all()
            return [
                InterventionRecommendationRecord(
                    id=row.id,
                    attention_flag_id=row.attention_flag_id,
                    student_id=row.student_id,
                    recommendation_text=row.recommendation_text,
                    ai_gateway_call_id=row.ai_gateway_call_id,
                    lesson_id=row.lesson_id,
                    generated_at=row.generated_at,
                )
                for row in rows
            ]

    async def create_escalation(
        self,
        *,
        student_id: UUID,
        teacher_id: UUID,
        teacher_note: str,
        attention_flag_id: UUID | None = None,
    ) -> UUID:
        async with self._sessions.begin() as session:
            record = Escalation(
                id=uuid.uuid4(),
                attention_flag_id=attention_flag_id,
                student_id=student_id,
                teacher_id=teacher_id,
                teacher_note=teacher_note,
            )
            session.add(record)
            await session.flush()
            return record.id
