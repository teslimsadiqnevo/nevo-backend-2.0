from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import ColumnElement, delete, exists, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.api.lesson_contracts import checkpoint_payloads
from nevo.content_parsing.chunks import reading_chunks
from nevo.content_parsing.delivery import validated_delivery
from nevo.content_parsing.descriptions import clean_lesson_description
from nevo.content_parsing.failures import new_incident
from nevo.content_parsing.key_points import confidence as key_point_confidence
from nevo.db.models.account import User
from nevo.db.models.ai_gateway import AiGatewayCall
from nevo.db.models.content import (
    ContentParseRun,
    Lesson,
    LessonKeyPoint,
    LessonSegment,
)
from nevo.db.models.frontend_support import Concept
from nevo.db.models.probe import ProbeItem
from nevo.db.models.product import LessonModule, UploadJob, UploadSourceBlob
from nevo.db.models.safety import ContentSafetyEvent
from nevo.db.models.subject import SchoolSubject
from nevo.domain.accounts.vocabulary import UserStatus
from nevo.domain.content_parsing.entities import (
    ContentParseRequest,
    ParsedLesson,
    ParsedLessonSegment,
    ParseRunState,
    StoredParsedLesson,
)
from nevo.domain.intelligence.vocabulary import (
    ContentModality,
    ContentParseStatus,
    KeyPointConfidence,
    KeyPointReviewState,
    LessonContentType,
)
from nevo.subjects.resolution import normalise


class SqlAlchemyContentParsingRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def requester_school_id(self, user_id: UUID) -> UUID | None:
        async with self._sessions() as session:
            return await session.scalar(
                select(User.school_id).where(
                    User.id == user_id,
                    User.status != UserStatus.DEACTIVATED,
                )
            )

    async def begin_run(
        self,
        *,
        request: ContentParseRequest,
        requested_by_user_id: UUID,
        existing_lesson_id: UUID | None = None,
    ) -> tuple[UUID, UUID]:
        """Record that a parse has started, before any of it is done.

        The run row used to be written only once the whole pipeline finished,
        which is why a call that was still working looked identical to one
        that had died: there was nothing to look at either way. Creating it up
        front is what makes the work observable.

        Returns ``(lesson_id, parse_run_id)``.
        """
        school_id = await self.requester_school_id(requested_by_user_id)
        lesson_id = existing_lesson_id or uuid4()
        parse_run_id = uuid4()
        async with self._sessions.begin() as session:
            if existing_lesson_id is None:
                session.add(
                    Lesson(
                        id=lesson_id,
                        school_id=school_id,
                        created_by_user_id=requested_by_user_id,
                        title=request.title,
                        subject=(
                            str(request.source_metadata["subject"])
                            if request.source_metadata.get("subject")
                            else None
                        ),
                        source_type=request.source_type,
                        source_reference=request.source_metadata,
                        parser_version=1,
                        status=ContentParseStatus.PROCESSING,
                        segment_count=0,
                        review_segment_count=0,
                        estimated_minutes=0,
                        confirmation_summary=None,
                    )
                )
            else:
                lesson = await session.get(Lesson, existing_lesson_id)
                if lesson is None or lesson.school_id != school_id:
                    raise ValueError("lesson is not available to this school")
            await session.flush()
            session.add(
                ContentParseRun(
                    id=parse_run_id,
                    lesson_id=lesson_id,
                    requested_by_user_id=requested_by_user_id,
                    status=ContentParseStatus.PROCESSING,
                    source_type=request.source_type,
                    source_metadata=request.source_metadata,
                    chunk_count=1,
                    gemini_call_count=0,
                    calculation_segment_count=0,
                    tts_call_count=0,
                    review_notes=[],
                )
            )
        return lesson_id, parse_run_id

    @staticmethod
    async def _refuse_downgrade(
        session: AsyncSession,
        *,
        lesson_id: UUID,
        parsed: ParsedLesson,
    ) -> None:
        """Never replace a written lesson with deterministic fallback text.

        Regenerating against an environment with no model configured produces
        a lesson of split-up source text, and storing it silently destroys
        work that was good. Whatever went wrong, the answer is to fail the run
        and leave the lesson alone.
        """
        if not parsed.segments:
            raise ValueError("the parse produced no segments")
        if not all(
            "deterministic_parse_used" in segment.review_reasons for segment in parsed.segments
        ):
            return
        existing = list(
            await session.scalars(
                select(LessonSegment.review_reasons).where(LessonSegment.lesson_id == lesson_id)
            )
        )
        had_real_content = any(
            "deterministic_parse_used" not in (reasons or []) for reasons in existing
        )
        if had_real_content:
            raise ValueError(
                "refusing to replace a written lesson with fallback text: the "
                "model produced nothing usable on this run"
            )

    async def fail_run(
        self,
        parse_run_id: UUID,
        *,
        reason: str,
        failure_reason: str | None = None,
        incident_id: str | None = None,
    ) -> None:
        """Say why a run stopped, rather than leaving it processing forever.

        ``reason`` is raw and stays raw. ``failure_reason`` is the sentence a
        teacher reads, and ``incident_id`` is what they quote.
        """
        async with self._sessions.begin() as session:
            run = await session.get(ContentParseRun, parse_run_id)
            if run is None:
                return
            run.status = ContentParseStatus.FAILED
            run.error_message = reason[:2000]
            run.failure_reason = failure_reason
            run.incident_id = incident_id
            run.completed_at = datetime.now(UTC)
            lesson = await session.get(Lesson, run.lesson_id)
            if lesson is not None and lesson.status is ContentParseStatus.PROCESSING:
                lesson.status = ContentParseStatus.FAILED
                # Carried onto the lesson too: the library list has the lesson
                # and not the run, and a card saying "couldn't be processed"
                # with no reason would be one read per row to render a sentence.
                lesson.failure_reason = failure_reason
                lesson.incident_id = incident_id

    async def fail_stale_runs(self, *, older_than: timedelta) -> int:
        """Close out runs whose worker went away.

        A parse runs in the process that accepted it, so a deploy or a crash
        mid-run leaves a row saying "processing" that nothing will ever
        finish. A client polling that row would wait for ever.
        """
        cutoff = datetime.now(UTC) - older_than
        async with self._sessions.begin() as session:
            runs = list(
                await session.scalars(
                    select(ContentParseRun).where(
                        ContentParseRun.status == ContentParseStatus.PROCESSING,
                        ContentParseRun.created_at < cutoff,
                    )
                )
            )
            for run in runs:
                run.status = ContentParseStatus.FAILED
                run.completed_at = datetime.now(UTC)
                run.error_message = (
                    "The parse did not finish. It was most likely interrupted by a "
                    "restart; start it again."
                )
                run.failure_reason = "Preparation was interrupted. Please upload the file again."
                run.incident_id = new_incident()
                lesson = await session.get(Lesson, run.lesson_id)
                if lesson is not None and lesson.status is ContentParseStatus.PROCESSING:
                    lesson.status = ContentParseStatus.FAILED
                    lesson.failure_reason = run.failure_reason
                    lesson.incident_id = run.incident_id
            jobs = list(
                await session.scalars(
                    select(UploadJob)
                    .where(
                        UploadJob.status.in_(("processing", "pending")),
                        UploadJob.created_at < cutoff,
                        ~exists(
                            select(UploadSourceBlob.upload_id).where(
                                UploadSourceBlob.upload_id == UploadJob.id
                            )
                        ),
                    )
                    .with_for_update(skip_locked=True)
                )
            )
            for job in jobs:
                job.status = "failed"
                job.completed_at = datetime.now(UTC)
                job.failure_reason = "Preparation was interrupted. Please upload the file again."
                job.error_message = "Upload preparation timed out after worker interruption."
                job.incident_id = new_incident()
        return len(runs) + len(jobs)

    async def run_state(self, parse_run_id: UUID) -> ParseRunState | None:
        async with self._sessions() as session:
            row = (
                await session.execute(
                    select(ContentParseRun, Lesson.school_id)
                    .join(Lesson, Lesson.id == ContentParseRun.lesson_id)
                    .where(ContentParseRun.id == parse_run_id)
                )
            ).first()
        if row is None:
            return None
        run, school_id = row
        async with self._sessions() as session:
            segments = list(
                await session.scalars(
                    select(LessonSegment.review_reasons).where(LessonSegment.parse_run_id == run.id)
                )
            )
        fallback_segments = sum(
            1 for reasons in segments if "deterministic_parse_used" in (reasons or [])
        )
        return ParseRunState(
            parse_run_id=run.id,
            lesson_id=run.lesson_id,
            school_id=school_id,
            status=run.status,
            requested_by_user_id=run.requested_by_user_id,
            started_at=run.created_at,
            completed_at=run.completed_at,
            # Prose if we worked one out, and nothing rather than the raw
            # text if we did not - this field's name is a promise.
            failure_reason=run.failure_reason,
            review_notes=tuple(run.review_notes or ()),
            segment_count=len(segments),
            fallback_segment_count=fallback_segments,
            error=run.error_message,
            incident_id=run.incident_id,
        )

    async def store(
        self,
        *,
        request: ContentParseRequest,
        parsed: ParsedLesson,
        requested_by_user_id: UUID,
        existing_lesson_id: UUID | None = None,
        parse_run_id: UUID | None = None,
    ) -> StoredParsedLesson:
        # Never publish a completed parse whose variants cannot be read back.
        # Validation runs before opening the write transaction or replacing rows.
        unbound_segments = tuple(
            replace(
                segment,
                comprehension_checkpoints=tuple(
                    {**checkpoint, "conceptId": None}
                    for checkpoint in segment.comprehension_checkpoints
                ),
            )
            for segment in parsed.segments
        )
        parsed = replace(
            parsed,
            description=clean_lesson_description(parsed.description),
            segments=tuple(validated_delivery(segment) for segment in unbound_segments),
            assessment=tuple(
                checkpoint_payloads(
                    list(parsed.assessment), segment_key="lesson-assessment", strict=True
                )
            ),
        )
        parse_run_id = parse_run_id or uuid4()
        if existing_lesson_id is None:
            async with self._sessions() as session:
                previous_run = await session.get(ContentParseRun, parse_run_id)
                if (
                    previous_run is not None
                    and previous_run.requested_by_user_id == requested_by_user_id
                    and previous_run.source_type == request.source_type
                ):
                    existing_lesson_id = previous_run.lesson_id
        lesson_id = existing_lesson_id or uuid4()
        school_id = await self.requester_school_id(requested_by_user_id)
        review_segment_count = sum(1 for segment in parsed.segments if segment.needs_review)
        status = (
            ContentParseStatus.COMPLETED_WITH_REVIEW
            if review_segment_count or parsed.review_notes
            else ContentParseStatus.COMPLETED
        )
        calculation_segment_count = sum(
            1
            for segment in parsed.segments
            if segment.content_type is LessonContentType.CALCULATION
        )
        tts_call_count = _count_tts_calls(parsed.segments)
        async with self._sessions.begin() as session:
            if existing_lesson_id is None:
                session.add(
                    Lesson(
                        id=lesson_id,
                        school_id=school_id,
                        created_by_user_id=requested_by_user_id,
                        title=parsed.title,
                        description=parsed.description,
                        subject=(
                            str(request.source_metadata["subject"])
                            if request.source_metadata.get("subject")
                            else None
                        ),
                        source_type=request.source_type,
                        source_reference=request.source_metadata,
                        parser_version=1,
                        status=status,
                        segment_count=len(parsed.segments),
                        review_segment_count=review_segment_count,
                        estimated_minutes=sum(
                            segment.estimated_minutes for segment in parsed.segments
                        ),
                        confirmation_summary=parsed.confirmation_summary,
                        recap=parsed.recap,
                        assessment=list(parsed.assessment),
                    )
                )
            else:
                lesson = await session.get(Lesson, existing_lesson_id)
                if lesson is None or lesson.school_id != school_id:
                    raise ValueError("lesson is not available to this school")
                await self._refuse_downgrade(
                    session,
                    lesson_id=existing_lesson_id,
                    parsed=parsed,
                )
                lesson.title = parsed.title
                lesson.description = parsed.description
                lesson.subject = (
                    str(request.source_metadata["subject"])
                    if request.source_metadata.get("subject")
                    else lesson.subject
                )
                lesson.source_type = request.source_type
                lesson.source_reference = request.source_metadata
                lesson.parser_version += 1
                lesson.status = status
                lesson.segment_count = len(parsed.segments)
                lesson.review_segment_count = review_segment_count
                lesson.estimated_minutes = sum(
                    segment.estimated_minutes for segment in parsed.segments
                )
                lesson.confirmation_summary = parsed.confirmation_summary
                lesson.recap = parsed.recap
                lesson.assessment = list(parsed.assessment)
                await session.execute(
                    delete(LessonSegment).where(LessonSegment.lesson_id == lesson_id)
                )
            await session.flush()
            run = await session.get(ContentParseRun, parse_run_id)
            if run is None:
                run = ContentParseRun(
                    id=parse_run_id,
                    lesson_id=lesson_id,
                    requested_by_user_id=requested_by_user_id,
                    source_type=request.source_type,
                    source_metadata=request.source_metadata,
                )
                session.add(run)
            run.status = status
            run.completed_at = datetime.now(UTC)
            run.error_message = None
            run.chunk_count = parsed.chunk_count
            run.gemini_call_count = parsed.gemini_call_count
            run.calculation_segment_count = calculation_segment_count
            run.tts_call_count = tts_call_count
            run.review_notes = list(parsed.review_notes)
            await session.flush()
            await _stamp_lesson_on_upload(session, upload_id=parse_run_id, lesson_id=lesson_id)
            subject_name = str(request.source_metadata.get("subject") or "").strip()
            school_subject = (
                await session.scalar(
                    select(SchoolSubject).where(
                        SchoolSubject.school_id == school_id,
                        SchoolSubject.normalised_name == normalise(subject_name),
                    )
                )
                if subject_name
                else None
            )
            await session.execute(
                ProbeItem.__table__.update()
                .where(ProbeItem.lesson_id == lesson_id)
                .values(retired=True)
            )
            for segment in parsed.segments:
                checkpoints: list[dict[str, object]] = []
                for index, checkpoint in enumerate(segment.comprehension_checkpoints, start=1):
                    concept_name = str(
                        checkpoint.get("conceptName") or segment.title or parsed.title
                    ).strip()
                    concept = await session.scalar(
                        select(Concept).where(
                            Concept.school_id == school_id,
                            _own_lesson_scope(school_id, lesson_id),
                            Concept.name == concept_name,
                            Concept.subject
                            == (
                                str(request.source_metadata.get("subject"))
                                if request.source_metadata.get("subject")
                                else None
                            ),
                        )
                    )
                    if concept is None:
                        concept = Concept(
                            school_id=school_id,
                            lesson_id=lesson_id,
                            name=concept_name,
                            subject=(
                                str(request.source_metadata.get("subject"))
                                if request.source_metadata.get("subject")
                                else None
                            ),
                            source="lesson_parser",
                            curriculum_position=(segment.sequence_order - 1)
                            / max(1, len(parsed.segments) - 1),
                        )
                        session.add(concept)
                        await session.flush()
                    elif concept.lesson_id is None:
                        concept.lesson_id = lesson_id
                    normalized = checkpoint_payloads(
                        # Database concept ownership is never supplied by the model.
                        [{**checkpoint, "conceptId": str(concept.id)}],
                        segment_key=f"{segment.segment_key}-{index}",
                        concept_id=concept.id,
                    )
                    checkpoints.extend(normalized)
                    if school_subject is not None and normalized:
                        probe = normalized[0]
                        answer = probe.get("answerKey")
                        options = probe.get("options")
                        if (
                            probe.get("answerType") == "single_choice"
                            and answer is not None
                            and not isinstance(answer, list)
                            and isinstance(options, list)
                            and len(options) >= 2
                            and any(option.get("value") == answer for option in options)
                        ):
                            from nevo.probe.presentation import standalone_question
                            from nevo.probe.selection import starting_difficulty

                            if not standalone_question(str(probe.get("prompt") or "")):
                                continue
                            session.add(
                                ProbeItem(
                                    school_id=school_id,
                                    school_subject_id=school_subject.id,
                                    question=str(probe.get("prompt") or "").strip(),
                                    options=[
                                        {**option, "value": f"option-{position}"}
                                        for position, option in enumerate(options, start=1)
                                    ],
                                    correct_option=next(
                                        f"option-{position}"
                                        for position, option in enumerate(options, start=1)
                                        if option.get("value") == answer
                                    ),
                                    concept_id=concept.id,
                                    lesson_id=lesson_id,
                                    difficulty=starting_difficulty(probe.get("masteryLevel")),
                                )
                            )
                if not checkpoints:
                    name = segment.title or parsed.title
                    subject = str(request.source_metadata.get("subject") or "") or None
                    concept = await session.scalar(
                        select(Concept).where(
                            Concept.school_id == school_id,
                            _own_lesson_scope(school_id, lesson_id),
                            Concept.name == name,
                            Concept.subject == subject,
                        )
                    )
                    if concept is None:
                        concept = Concept(
                            school_id=school_id,
                            lesson_id=lesson_id,
                            name=name,
                            subject=subject,
                            source="lesson_parser",
                            curriculum_position=(segment.sequence_order - 1)
                            / max(1, len(parsed.segments) - 1),
                        )
                        session.add(concept)
                        await session.flush()
                row = LessonSegment(
                    lesson_id=lesson_id,
                    parse_run_id=parse_run_id,
                    segment_key=segment.segment_key,
                    concept_id=(
                        UUID(str(checkpoints[0]["conceptId"])) if checkpoints else concept.id
                    ),
                    content_type=segment.content_type,
                    sequence_order=segment.sequence_order,
                    title=segment.title,
                    body=segment.body,
                    reading_chunks=reading_chunks(segment.segment_key, segment.body),
                    available_modalities=[
                        modality.value for modality in segment.available_modalities
                    ],
                    comprehension_checkpoints=checkpoints,
                    text_variant=segment.text_variant,
                    visual_variant=segment.visual_variant,
                    audio_variant=segment.audio_variant,
                    interactive_variant=segment.interactive_variant,
                    calculation_variant=segment.calculation_variant,
                    depth_variants=segment.depth_variants,
                    needs_review=segment.needs_review,
                    review_reasons=list(segment.review_reasons),
                    estimated_minutes=segment.estimated_minutes,
                )
                session.add(row)
                await session.flush()
                _add_key_points(session, row)
                if parsed.defer_optional_media:
                    from nevo.content_parsing.deferred_media import enqueue_media

                    source = next(
                        (
                            item
                            for item in parsed.optional_media_sources
                            if item.segment_key == segment.segment_key
                        ),
                        None,
                    )
                    if source is not None:
                        enqueue_media(session, row, source, requested_by_user_id)
            await session.execute(delete(LessonModule).where(LessonModule.lesson_id == lesson_id))
            for position, module in enumerate(parsed.modules, start=1):
                module_row = LessonModule(
                    lesson_id=lesson_id,
                    title=module.title,
                    sequence_order=position,
                    segment_ids=list(module.segment_keys),
                    recap=module.recap,
                    preview=module.preview,
                )
                session.add(module_row)
                await session.flush()
                await session.execute(
                    update(LessonSegment)
                    .where(
                        LessonSegment.lesson_id == lesson_id,
                        LessonSegment.segment_key.in_(module.segment_keys),
                    )
                    .values(module_id=module_row.id)
                )
            if school_id is None:
                # A /me learner's own lesson: the safety check approves its
                # versions, there being no teacher to (ME-K24, Lydia 10 Dec).
                from nevo.me.own_versions import approve_own_versions

                await session.flush()
                approve_own_versions(
                    await session.scalars(
                        select(LessonSegment).where(LessonSegment.lesson_id == lesson_id)
                    ),
                    requested_by_user_id,
                    datetime.now(UTC),
                )
            from nevo.harness import trace

            trace.lesson_prepared(
                session,
                lesson_id=lesson_id,
                uploaded_by=requested_by_user_id,
                segments=parsed.segments,
                subject=request.source_metadata.get("subject"),
            )
        return StoredParsedLesson(
            lesson_id=lesson_id,
            parse_run_id=parse_run_id,
            status=status,
            title=parsed.title,
            description=parsed.description,
            segment_count=len(parsed.segments),
            review_segment_count=review_segment_count,
            confirmation_summary=parsed.confirmation_summary,
            recap=parsed.recap,
            assessment=parsed.assessment,
            review_notes=parsed.review_notes,
            segments=parsed.segments,
            modules=parsed.modules,
            page_total=parsed.page_total,
        )


def _own_lesson_scope(school_id: UUID | None, lesson_id: UUID) -> ColumnElement[bool]:
    """A school shares its concepts across its lessons. A /me learner has no
    school, and ``school_id IS NULL`` matched every other /me learner's
    concept of the same name, so one learner's lesson was bound to another's
    concept. Without a school, a concept belongs to its own lesson.
    """

    from sqlalchemy import true

    return true() if school_id is not None else Concept.lesson_id == lesson_id


def _count_tts_calls(segments: Sequence[ParsedLessonSegment]) -> int:
    calls = 0
    for segment in segments:
        if segment.audio_variant is not None:
            calls += 1
        if segment.calculation_variant is None:
            continue
        steps = segment.calculation_variant.get("steps")
        if isinstance(steps, list):
            calls += len(steps)
    return calls


def modalities_from_values(values: Sequence[str]) -> tuple[ContentModality, ...]:
    return tuple(ContentModality(value) for value in values)


def _add_key_points(session: AsyncSession, segment: LessonSegment) -> None:
    """Turn a segment's key points into rows a teacher can work through.

    The state is decided here rather than by the teacher opening the lesson:
    a point Nevo could ground in the segment it came from is settled and never
    asks for attention, and only a low-confidence one waits for a person.
    """

    variant = segment.text_variant if isinstance(segment.text_variant, dict) else {}
    points = variant.get("keyPoints")
    if not isinstance(points, list):
        return
    for position, raw in enumerate(points):
        text = str(raw).strip()
        if not text:
            continue
        confidence = key_point_confidence(text, segment.body)
        session.add(
            LessonKeyPoint(
                lesson_id=segment.lesson_id,
                segment_id=segment.id,
                position=position,
                extracted_text=text,
                source_text=segment.body,
                confidence=confidence,
                review_state=(
                    KeyPointReviewState.UNSURE
                    if confidence is KeyPointConfidence.LOW
                    else KeyPointReviewState.SETTLED
                ),
            )
        )


async def _stamp_lesson_on_upload(
    session: AsyncSession, *, upload_id: UUID, lesson_id: UUID
) -> None:
    """Name the lesson on everything its upload did before it existed.

    A first upload's model calls and safety checks run before the lesson is
    saved, so they carry only the upload. Lydia, 2 Dec: without the lesson on
    them there is no cost per lesson and no refusal rate per subject. Only
    rows still naming no lesson are touched.
    """
    await session.execute(
        update(AiGatewayCall)
        .where(AiGatewayCall.upload_id == upload_id, AiGatewayCall.lesson_id.is_(None))
        .values(lesson_id=lesson_id)
    )
    await session.execute(
        update(ContentSafetyEvent)
        .where(
            ContentSafetyEvent.lesson_context["upload_id"].astext == str(upload_id),
            ContentSafetyEvent.lesson_context["lesson_id"].astext.is_(None),
        )
        .values(
            lesson_context=ContentSafetyEvent.lesson_context.op("||")(
                func.jsonb_build_object("lesson_id", str(lesson_id))
            )
        )
    )
