import asyncio
import json
import logging
import math
import re
import time
from collections.abc import Awaitable, Callable, Coroutine, Iterable
from dataclasses import replace
from datetime import timedelta
from typing import Any
from uuid import UUID

from nevo.ai_gateway.errors import AiGatewayError
from nevo.ai_gateway.service import AiGatewayService
from nevo.api.lesson_contracts import (
    UnclassifiableQuestionError,
    app_can_deliver,
    checkpoint_payloads,
)
from nevo.audio.service import AudioGenerationError, AudioGenerationService
from nevo.content_parsing.activity import activity_for_delivery
from nevo.content_parsing.activity import activity_observations as _activity_observations
from nevo.content_parsing.concept_names import readable_concept_name
from nevo.content_parsing.depth import (
    DEPTH_CONCURRENCY,
    DepthVariantError,
    DepthVariantService,
)
from nevo.content_parsing.descriptions import clean_lesson_description
from nevo.content_parsing.failures import failure_reason, new_incident
from nevo.content_parsing.levels import LEVEL_RULE
from nevo.content_parsing.repositories import SqlAlchemyContentParsingRepository
from nevo.content_parsing.standard_form import typeable_steps, written
from nevo.domain.ai_gateway.entities import AiGenerationRequest
from nevo.domain.ai_gateway.vocabulary import AiService
from nevo.domain.content_parsing.entities import (
    ContentParseRequest,
    ParsedLesson,
    ParsedLessonModule,
    ParsedLessonSegment,
    ParseRunState,
    SourcePage,
    StoredParsedLesson,
)
from nevo.domain.intelligence.vocabulary import (
    ContentModality,
    LessonContentType,
    LessonSourceType,
    ManipulativeKind,
    SegmentReviewReason,
    UploadStage,
)
from nevo.ops.provider_health import LESSON_AUDIO, LESSON_IMAGES, PROVIDERS
from nevo.visuals import EducationalImageService, VisualGenerationError

#: The note a teacher reads when safety held back a section's picture. The
#: upload's notes and the media read (S116) both send it.
VISUAL_BLOCKED_MESSAGE = (
    "A safety check held back the picture for this section, so "
    "the section has no picture. Its teaching text is unchanged. "
    "If that looks wrong, use Share feedback in the sidebar, "
    "naming the lesson and this section, and we will look at "
    "the check rather than at your material."
)

logger = logging.getLogger(__name__)


class LessonTooLongError(ValueError):
    """The source has more parts than can be written in the time allowed."""


#: Told when the parse reaches a stage a person is waiting through.
StageCallback = Callable[[UploadStage], Awaitable[None]]
#: S114: told the sections and modules once they are found, before the long
#: media stage, so the upload can show the structure while the rest runs.
StructureCallback = Callable[
    [list["ParsedLessonSegment"], list["ParsedLessonModule"]], Awaitable[None]
]


async def _report_structure(
    callback: "StructureCallback | None",
    segments: list["ParsedLessonSegment"],
    modules: list["ParsedLessonModule"],
) -> None:
    """S114: as _report, for the structure found so far."""

    if callback is None:
        return
    try:
        await callback(list(segments), list(modules))
    except Exception:
        logger.exception("Could not record the structure found so far")


async def _report(callback: "StageCallback | None", stage: UploadStage) -> None:
    """Report progress, and never let reporting it cost the lesson."""

    if callback is None:
        return
    try:
        await callback(stage)
    except Exception:
        logger.exception("Could not record parse stage %s", stage.value)


STALE_RUN_AFTER = timedelta(minutes=30)
"""Longer than any real parse, short enough that nobody polls a dead run for
an afternoon."""

PARSE_OUTPUT_TOKENS = 16_384
"""Room for the lesson the prompt actually asks for.

The prompt requires at least three segments, each with variants, checkpoints
and a narration script. At 4,096 tokens the model ran out of room mid-object
and every response failed to parse, so every lesson in the library was
deterministic fallback while the call log said the provider had succeeded.
"""

VISUAL_CONCURRENCY = 2
"""How many pictures are made at once.

Sequential cost a lesson the sum of every generation. Unbounded went the
other way and lost media to provider rate limits - a four-segment lesson
came back missing audio on two segments and a picture on a third. Pictures
are the tightly limited provider (OpenAI image generation plus a Claude
review), so two at a time stays.
"""

AUDIO_CONCURRENCY = 4
"""How many audio clips are made at once, counting calculation step narrations.

Audio used to share the picture limit of two, and at 30 to 40 seconds a clip
an 11-segment lesson spent over three minutes waiting on speech alone. Clips
are short requests the speech provider handles in parallel, so they get their
own, higher limit. The limit is on clips, not segments: a segment with six
narrated steps does not get to fire all of them at once.
"""

PARSE_TIMEOUT_SECONDS = 180.0
"""A lesson takes minutes to write, not the twenty seconds a question takes.

Raising the token budget without this simply moved the failure: the model
was still writing when the shared twenty-second ceiling cut it off, and the
gateway recorded provider_unavailable and fell back to splitting the source.
"""

#: How much the parse writes per character of source, measured on a real run:
#: 4,612 characters of Simple Interest came back as 9,004 output tokens. Every
#: character of a lesson becomes roughly two tokens of structured answer, since
#: the source is rewritten into segments, variants, checkpoints and a narration
#: script rather than summarised.
OUTPUT_TOKENS_PER_SOURCE_CHAR = 2.0

#: Headroom, because the ratio is an average over four documents and a verbose
#: run on a dense one should still fit.
CHUNK_HEADROOM = 0.8

#: Derived, never set by hand. These two numbers were independent constants and
#: drifted into contradiction: a chunk was allowed to be 24,000 characters while
#: the answer to it was capped at 16,384 tokens, which is about a third of what
#: 24,000 characters needs. Any document long enough to fill a chunk could not
#: be answered inside the budget, so it was cut off mid-object and the whole
#: lesson fell back to the deterministic splitter.
MAX_CHUNK_CHARS = int(PARSE_OUTPUT_TOKENS / OUTPUT_TOKENS_PER_SOURCE_CHAR * CHUNK_HEADROOM)
PROMPT_NAME = "content_parse.default"

#: Source per part, so a part is written in under a minute. The model writes
#: about two tokens a character at roughly 85 tokens a second, so a part of
#: 4,400 characters took about 90 seconds: on 16 Dec a 1,729-word case study
#: was three of those, two at a time. 2,000 characters is about 45 seconds,
#: and every part is written at once (PARALLEL_PARTS), so the whole lesson
#: takes about as long as one part.
PART_CHARS = 2_000

#: Parts written at once. Anthropic allows this account 2 million output
#: tokens and 10,000 requests a minute (16 Dec), so the limit that matters is
#: the gateway's own: AI_MAX_CONCURRENCY and AI_REQUESTS_PER_MINUTE.
PARALLEL_PARTS = 8

#: Source checks run at once. Every check reads and writes the database, and
#: the process holds eleven connections. On 18 Dec a textbook started 1,380
#: together, and the run failed waiting for a connection.
PARALLEL_CHECKS = 8

#: The most parts a lesson may have. Eight at a time, at about a minute each,
#: is the worker's whole twenty minutes, so a longer source cannot finish.
#: It fails at once instead, with the same sentence. The longest lesson
#: prepared by 19 Dec had 16.
MAX_PARTS = 160
CALCULATION_INPUT_TYPES = {"selection", "numeric", "text", "drag"}
#: The kinds that need something on screen to choose between. Numeric and text
#: are typed, so an empty options list is correct for those and only those.
CHOICE_INPUT_TYPES = {"selection", "drag"}
AI_GENERATED_IMAGE_TYPE = "ai_generated_image"


class ContentParsingService:
    def __init__(
        self,
        *,
        repository: SqlAlchemyContentParsingRepository,
        ai_gateway: AiGatewayService,
        audio_generation: AudioGenerationService | None = None,
        visual_generation: EducationalImageService | None = None,
        depth_variants: DepthVariantService | None = None,
    ) -> None:
        self._repository = repository
        self._ai_gateway = ai_gateway
        self._audio_generation = audio_generation
        self._visual_generation = visual_generation
        # Defaults on rather than off: the adaptation engine already returns
        # "simplify" and "expand", and a deployment where those mean nothing
        # is the bug this closes. It still needs a configured provider.
        self._depth_variants = depth_variants or DepthVariantService(ai_gateway=ai_gateway)
        self._running: set[asyncio.Task[None]] = set()

    async def start(
        self,
        *,
        request: ContentParseRequest,
        requested_by_user_id: UUID,
        existing_lesson_id: UUID | None = None,
    ) -> tuple[UUID, UUID]:
        """Record the run, hand back its id, and do the work behind it.

        A full parse is minutes of image generation and speech synthesis, so
        it cannot be an HTTP request that a client waits on: every proxy
        between here and the browser will hang up first, and hanging up on
        work that is still running is indistinguishable from a backend that
        never answers.

        Returns ``(lesson_id, parse_run_id)``. The run id is what the client
        polls.
        """
        lesson_id, parse_run_id = await self._repository.begin_run(
            request=request,
            requested_by_user_id=requested_by_user_id,
            existing_lesson_id=existing_lesson_id,
        )
        task = asyncio.create_task(
            self._run(
                request=request,
                requested_by_user_id=requested_by_user_id,
                lesson_id=lesson_id,
                parse_run_id=parse_run_id,
            ),
            name=f"content-parse-{parse_run_id}",
        )
        # Held so the task is not garbage collected mid-flight.
        self._running.add(task)
        task.add_done_callback(self._running.discard)
        return lesson_id, parse_run_id

    async def _run(
        self,
        *,
        request: ContentParseRequest,
        requested_by_user_id: UUID,
        lesson_id: UUID,
        parse_run_id: UUID,
    ) -> None:
        try:
            await self.parse(
                request=request,
                requested_by_user_id=requested_by_user_id,
                existing_lesson_id=lesson_id,
                parse_run_id=parse_run_id,
            )
        except Exception as error:
            # Whatever went wrong, the run must stop saying "processing".
            incident = new_incident()
            logger.exception("Content parse run %s failed, incident %s", parse_run_id, incident)
            await self._repository.fail_run(
                parse_run_id,
                reason=f"{error.__class__.__name__}: {error}",
                failure_reason=failure_reason(error),
                incident_id=incident,
            )

    async def run_state(self, parse_run_id: UUID) -> ParseRunState | None:
        return await self._repository.run_state(parse_run_id)

    async def fail_stale_runs(self, *, older_than: timedelta = STALE_RUN_AFTER) -> int:
        return await self._repository.fail_stale_runs(older_than=older_than)

    async def parse(
        self,
        *,
        request: ContentParseRequest,
        requested_by_user_id: UUID,
        existing_lesson_id: UUID | None = None,
        parse_run_id: UUID | None = None,
        on_stage: StageCallback | None = None,
        on_structure: StructureCallback | None = None,
    ) -> StoredParsedLesson:
        """Parse a source into a lesson.

        ``on_stage`` is told when the work moves from reading the source to
        making the media, because those are minutes apart and a screen with
        no signal between them looks stopped. Its failure is never the
        parse's: a progress report that cannot be written is not a reason to
        lose a lesson.
        """
        started: set[asyncio.Task[Any]] = set()
        try:
            return await self._parse(
                request=request,
                requested_by_user_id=requested_by_user_id,
                existing_lesson_id=existing_lesson_id,
                parse_run_id=parse_run_id,
                on_stage=on_stage,
                on_structure=on_structure,
                started=started,
            )
        finally:
            # A run that stops early leaves nothing writing behind it.
            for task in started:
                task.cancel()

    async def _parse(
        self,
        *,
        request: ContentParseRequest,
        requested_by_user_id: UUID,
        existing_lesson_id: UUID | None,
        parse_run_id: UUID | None,
        on_stage: StageCallback | None,
        on_structure: StructureCallback | None,
        started: set[asyncio.Task[Any]],
    ) -> StoredParsedLesson:
        source = _source_for_prompt(request)
        # Before any check or model call, so a whole book costs nothing.
        readable, navigation_pages = _without_contents_pages(source)
        chunks = _bounded_chunks(readable.strip(), min(PART_CHARS, MAX_CHUNK_CHARS - 2100))
        if len(chunks) > MAX_PARTS:
            raise LessonTooLongError(f"{len(chunks)} parts, and the most is {MAX_PARTS}")
        from nevo.ai_gateway.safety import LessonSafetyContext

        lesson_safety_context = LessonSafetyContext(
            subject=str(request.source_metadata.get("subject") or "unspecified"),
            level=str(request.source_metadata.get("level") or "unspecified"),
            curriculum=str(request.source_metadata.get("curriculum") or "unspecified"),
            source_type=request.source_type.value,
            uploader_provenance="authenticated_account",
            review_status="not_reviewed",
            lesson_id=str(existing_lesson_id) if existing_lesson_id else None,
            # On a first upload there is no lesson yet - it is created only
            # after the parse succeeds - so a refusal here would name nothing,
            # which is the state all thirteen refused uploads are in. The parse
            # run exists before the check does and carries the file name, so it
            # is what the record can point at.
            upload_id=str(parse_run_id) if parse_run_id else None,
        )
        from nevo.me import safety as me_safety

        individual = me_safety.for_individual(request.source_metadata)
        source_checked_by_chunk = isinstance(
            self._ai_gateway, AiGatewayService
        ) and self._ai_gateway.safety_guard.uses_v2(individual=individual)
        if isinstance(self._ai_gateway, AiGatewayService) and not source_checked_by_chunk:
            await self._ai_gateway.check_content(
                source,
                requester_user_id=requested_by_user_id,
                phase="lesson_source",
                lesson_context=lesson_safety_context,
                individual=individual,
            )
        missing_pages = _missing_text_pages(source)
        source = readable
        modules = []
        await _report(on_stage, UploadStage.READING_DOCUMENT)
        chunk_pages = _pages_per_chunk(source.strip(), chunks)
        blocked_source = {}
        safe_chunks = list(chunks)
        if source_checked_by_chunk:
            from nevo.ai_gateway.safety import SafetyBlocked

            async def check_source_chunk(index: int, chunk: str):
                try:
                    await self._ai_gateway.check_content(
                        chunk,
                        requester_user_id=requested_by_user_id,
                        phase="lesson_source",
                        lesson_context=lesson_safety_context.model_copy(
                            update={"section_id": f"source-chunk-{index}"}
                        ),
                        individual=individual,
                    )
                    return None
                except SafetyBlocked as error:
                    return error

            check_limit = asyncio.Semaphore(PARALLEL_CHECKS)

            async def limited_check(index: int, chunk: str) -> Any:
                async with check_limit:
                    return await check_source_chunk(index, chunk)

            decisions = await _all_or_none(
                limited_check(index, chunk) for index, chunk in enumerate(chunks, 1)
            )
            for index, decision in enumerate(decisions, 1):
                if decision is not None:
                    blocked_source[index] = decision
                    safe_chunks[index - 1] = "This source section is held for safety review."
        await _report(on_stage, UploadStage.FINDING_SECTIONS)
        segments: list[ParsedLessonSegment] = []
        review_notes: list[dict[str, object]] = (
            [{"code": "page_text_missing", "pageNumbers": missing_pages}] if missing_pages else []
        )
        # Only when that reader visibly struggled, not merely because it was
        # the one used. Every PDF goes through it: checking the uploads, every
        # PDF since 23 October was read on the server and only .txt files ever
        # arrived as console-extracted text. A note on every PDF lesson would
        # be ignored inside a day and would take the real ones with it.
        #
        # A page that came back with no text at all is the evidence that the
        # read went badly - a scan, a column layout, an image of a table. When
        # every page yielded text, the read was fine and there is nothing to
        # tell the teacher.
        if request.source_metadata.get("readByBackupReader") and missing_pages:
            review_notes.append(
                {
                    "code": "source_read_by_backup_reader",
                    "pageNumbers": missing_pages,
                    "message": (
                        "Nevo read this file with a reader that ignores layout and "
                        "cannot read a scanned page, and some pages gave up no text "
                        "at all. Columns, tables and anything handwritten may have "
                        "come through jumbled or be missing. Check the sections "
                        "against the original, and if the lesson looks thin, try "
                        "uploading the text itself."
                    ),
                }
            )
        #: Questions no renderer could take, after repair had already tried
        #: three times. Collected across passes and reported as a note, so a
        #: teacher is told what was left out instead of quietly receiving a
        #: shorter lesson.
        dropped: list[str] = []
        if navigation_pages:
            review_notes.append(
                {
                    "code": "source_navigation_pages",
                    "pageNumbers": navigation_pages,
                    "message": (
                        "Contents pages remain in the original file but are not teaching sections."
                    ),
                }
            )
        ai_call_count = 0
        recap: str | None = None
        description: str | None = None
        title: str | None = None
        assessment: list[dict[str, object]] = []

        pass_limit = asyncio.Semaphore(PARALLEL_PARTS)

        # Depth versions start the moment a part is written, not after every
        # part: on 16 Dec they waited for the slowest part and then took
        # another minute. A section is matched later by title and body, which
        # nothing between here and assembly changes; a section that is then
        # dropped (a repeat, a wrap-up) has its early call cancelled.
        depth_limit = asyncio.Semaphore(DEPTH_CONCURRENCY)
        early_depth: dict[tuple[str | None, str], asyncio.Task[Any]] = {}

        def start_depth(index: int, candidate: dict[str, Any]) -> None:
            if not self._depth_variants.configured:
                return
            try:
                found = _segments_from_payload_list(candidate, sequence_offset=0)
            except Exception:
                return
            for segment in found:
                key = (segment.title, segment.body)
                if (
                    key in early_depth
                    or _is_wrapup(segment.title)
                    or not self._depth_variants.worth_rewriting(segment.body)
                ):
                    continue

                async def write(segment: ParsedLessonSegment = segment) -> Any:
                    async with depth_limit:
                        return await self._depth_variants.generate(
                            **_depth_arguments(
                                segment,
                                requested_by_user_id,
                                lesson_safety_context,
                                section_id=f"chunk-{index}-{segment.segment_key}",
                            )
                        )

                task = asyncio.create_task(write())
                task.add_done_callback(lambda done: done.cancelled() or done.exception())
                early_depth[key] = task
                started.add(task)

        async def read_pass(index: int, chunk: str):
            if index in blocked_source:
                return blocked_source[index], 0
            async with pass_limit:
                calls = 1
                generated = None
                try:
                    generated = await generate_pass(index, "")
                    candidate = _json_payload(generated.text)
                    _mark_source_authorship(candidate, chunks[index - 1])
                    try:
                        _segments_from_payload_list(candidate, sequence_offset=0)
                        if index == len(chunks):
                            _assessment_questions(candidate)
                    except UnclassifiableQuestionError:
                        from nevo.content_parsing.question_repair import repair_questions

                        calls += 1
                        try:
                            candidate = await repair_questions(
                                candidate,
                                source=_pass_source(safe_chunks, index),
                                gateway=self._ai_gateway,
                                requester_user_id=requested_by_user_id,
                                lesson_safety_context=lesson_safety_context.model_copy(
                                    update={"section_id": f"source-chunk-{index}"}
                                ),
                            )
                        except UnclassifiableQuestionError:
                            # Repair gave up rather than returning something
                            # still unusable. 859fb02 only handled the second
                            # of those, because this call sits inside the
                            # except block it was catching from - so the
                            # raise went straight past it and Pressure.pdf
                            # still lost three uploads on 8 November.
                            #
                            # candidate keeps its pre-repair value, since the
                            # assignment never happened, and that is what the
                            # drop below works on.
                            pass
                        _mark_source_authorship(candidate, chunks[index - 1])
                        try:
                            _segments_from_payload_list(candidate, sequence_offset=0)
                            if index == len(chunks):
                                _assessment_questions(candidate)
                        except UnclassifiableQuestionError:
                            # Repair has had its three goes. Drop the
                            # questions that still cannot be rendered and
                            # keep the lesson, rather than losing a whole
                            # upload to one open-ended question a teacher
                            # wrote - "Why does an egg float in very salty
                            # water?" sank a parse on 8 November and the
                            # retry produced a text-only fallback with no
                            # checks, no key points and nothing to review.
                            #
                            # This raised because an unrenderable question
                            # must not reach a child. Since SCRUM-307 it
                            # cannot: a question without a current sign-off
                            # is withheld from delivery, and a lesson with
                            # any unreviewed check is not assignable at all.
                            # So failing the parse now buys no safety and
                            # costs the teacher their lesson.
                            dropped.extend(_drop_unusable_questions(candidate))
                            _segments_from_payload_list(candidate, sequence_offset=0)
                            if index == len(chunks):
                                _assessment_questions(candidate)
                        generated = replace(generated, text=json.dumps(candidate))
                    from nevo.content_parsing.calculation_answer import add_missing_answers

                    asked = await add_missing_answers(
                        candidate,
                        gateway=self._ai_gateway,
                        requester_user_id=requested_by_user_id,
                        lesson_safety_context=lesson_safety_context.model_copy(
                            update={"section_id": f"source-chunk-{index}"}
                        ),
                    )
                    if asked:
                        calls += asked
                        generated = replace(generated, text=json.dumps(candidate))
                    start_depth(index, candidate)
                    return generated, calls
                except json.JSONDecodeError:
                    # Keep provider stop/token metadata on the fallback diagnostic.
                    return generated, calls
                except (AiGatewayError, ValueError) as error:
                    return error, calls

        async def generate_pass(index: int, correction: str):
            try:
                return await self._ai_gateway.generate(
                    AiGenerationRequest(
                        requester_user_id=requested_by_user_id,
                        lesson_safety_context=lesson_safety_context.model_copy(
                            update={"section_id": f"source-chunk-{index}"}
                        ),
                        service=AiService.LESSON_GENERATION,
                        prompt_name=PROMPT_NAME,
                        variables={
                            "lesson_title": request.title,
                            "source_type": request.source_type.value,
                            "chunk_number": str(index),
                            "chunk_count": str(len(chunks)),
                            "source_text": (
                                correction
                                + "Question answerType must be single_choice, multiple_choice, "
                                "text, numeric or boolean, never selection. Choice questions "
                                "require two or more value-label options and matching answerKey "
                                "values. Use camelCase answerType and answerKey.\n\n"
                                "For each checkpoint and after-lesson assessment item, "
                                + LEVEL_RULE
                                + "\n\n"
                                + "For every checkpoint and after-lesson assessment question, "
                                "include a short hint that "
                                "does not reveal its answer and guidedQuestions with two or "
                                "three questions grounded in the supplied teaching material. "
                                "For each in-lesson checkpoint also include guidedSteps: two or "
                                "three question-specific markable steps, each with unique id, "
                                "prompt, answerType (single_choice, multiple_choice, numeric or "
                                "boolean), options as value-label objects and a source-supported "
                                "answerKey. Any explanation is feedback after a wrong answer: "
                                "it must explain the reasoning without stating, repeating, or "
                                "naming the correct answer or its option label. These steps lead "
                                "toward the checkpoint, not a new topic. "
                                "No free-text judgement or generic concept-key prompts. "
                                "Do not invent facts or add a new topic.\n\n"
                                "For activities, inProgress and outcome are optional "
                                "source-authored lines. Copy them verbatim from the "
                                "upload only when explicitly present. Do not compose, infer, "
                                "or default either line; omit absent fields.\n\n"
                                + _pass_source(safe_chunks, index)
                            ),
                        },
                        max_output_tokens=PARSE_OUTPUT_TOKENS,
                        timeout_seconds=PARSE_TIMEOUT_SECONDS,
                        json_output=True,
                        model=_parse_model(),
                    )
                )
            except (AiGatewayError, ValueError):
                raise

        results = await _all_or_none(
            read_pass(index, chunk) for index, chunk in enumerate(chunks, start=1)
        )
        recap_parts: list[str] = []
        seen_bodies: set[str] = set()

        for index, chunk in enumerate(chunks, start=1):
            result, attempts = results[index - 1]
            ai_call_count += attempts
            try:
                if isinstance(result, Exception):
                    raise result
                payload = _json_payload(result.text)
                _mark_source_authorship(payload, chunk)
                chunk_segments = _segments_from_payload_list(payload, sequence_offset=len(segments))
                from nevo.content_parsing.activity import source_activity_observations

                chunk_segments = [
                    replace(
                        segment,
                        interactive_variant=source_activity_observations(
                            segment.interactive_variant,
                            "\n\n".join(safe_chunks) if source_checked_by_chunk else source,
                        ),
                    )
                    for segment in chunk_segments
                ]
                if len(chunks) > 1:
                    retained = []
                    for segment in chunk_segments:
                        if _is_wrapup(segment.title):
                            recap_parts.append(segment.body)
                            continue
                        signature = " ".join(segment.body.casefold().split())
                        if signature in seen_bodies:
                            continue
                        seen_bodies.add(signature)
                        retained.append(
                            replace(segment, sequence_order=len(segments) + len(retained) + 1)
                        )
                    chunk_segments = retained
                chunk_modules = _modules_from_payload(payload, chunk_segments)
                if len(chunks) > 1:
                    key_map = {
                        segment.segment_key: f"chunk-{index}-{position}-{segment.segment_key}"[:120]
                        for position, segment in enumerate(chunk_segments, start=1)
                    }
                    if len(key_map) != len(chunk_segments):
                        raise ValueError("AI provider returned duplicate section keys")
                    chunk_segments = [
                        replace(
                            segment,
                            segment_key=key_map[segment.segment_key],
                            comprehension_checkpoints=tuple(
                                {**checkpoint, "id": f"chunk-{index}-{checkpoint['id']}"}
                                if checkpoint.get("id")
                                else checkpoint
                                for checkpoint in segment.comprehension_checkpoints
                            ),
                        )
                        for segment in chunk_segments
                    ]
                    chunk_modules = [
                        replace(
                            module, segment_keys=tuple(key_map[key] for key in module.segment_keys)
                        )
                        for module in chunk_modules
                    ]
                modules.extend(chunk_modules)
                segments.extend(chunk_segments)
                # The lesson's ending comes from whichever chunk wrote one.
                # A multi-chunk source closes once, not once per chunk.
                chunk_recap = _optional_string(payload.get("recap"))
                if chunk_recap:
                    recap_parts.append(chunk_recap)
                description = description or clean_lesson_description(payload.get("description"))
                # Likewise its name. The filename is a fallback, not a title:
                # nobody writing a lesson is naming it for a teacher's library.
                title = title or _lesson_title(payload.get("title"))
                if index == len(chunks):
                    assessment = _assessment_questions(payload)
            except (AiGatewayError, ValueError, json.JSONDecodeError) as error:
                # An unusable question used to be re-raised here, which lost
                # the whole upload. By the time one reaches this point repair
                # has had its three goes and the unrenderable questions have
                # already been dropped, so what is left is a payload broken
                # in some way dropping questions cannot fix - a checkpoint
                # list that is not a list, duplicate section keys. Raising
                # then hands the teacher nothing at all; falling through
                # hands them the teaching text with a note saying the AI
                # structure was unusable, which is the same deal every other
                # malformed response already gets.
                #
                # It is not a safety question: an unreviewed check is withheld
                # from delivery since SCRUM-307 and a lesson carrying one is
                # not assignable, so no child can be shown an unrenderable
                # question whichever way this goes.
                #
                # Say what went wrong, not just that something did. This note
                # was the only record that the AI had contributed nothing, and
                # it named the exception class and no more - which is how a
                # whole library of fallback lessons went unnoticed.
                from nevo.ai_gateway.safety import SafetyBlocked

                if isinstance(error, SafetyBlocked):
                    # Its own note, so the teacher is told a safety check held
                    # the lesson back rather than silently receiving two plain
                    # segments with no questions in them. Food Chains 5815fe01
                    # did exactly that on 9 November: the source passed and the
                    # generated lesson was refused, and nothing said so.
                    #
                    # The teacher gets the reason category and event reference,
                    # never the rejected generated output.
                    logger.warning(
                        "Lesson text refused by safety chunk=%s phase=%s categories=%s",
                        index,
                        error.phase,
                        ",".join(sorted(error.categories or ())) or "unnamed",
                    )
                    from nevo.me import safety as me_safety

                    if me_safety.for_individual(request.source_metadata):
                        # /me (Lydia, ruling A): no school reviews a learner's
                        # own upload. Flagged text is released with the passage
                        # named; Nevo's refused output gives way to the learner's
                        # own text, which passed; hard refusals hold, as below.
                        handling = me_safety.treatment(error)
                        pages = chunk_pages[index - 1]
                        category = error.categories[0] if error.categories else None
                        if handling != "hard":
                            review_notes.append(
                                {
                                    "code": (
                                        "lesson_text_flagged_released"
                                        if handling == "flagged"
                                        else "generated_content_withheld"
                                    ),
                                    "chunkNumber": index,
                                    "pageNumbers": pages,
                                    "reasonCategory": category or "unspecified",
                                    "safetyEventId": (
                                        str(error.event_id) if error.event_id else None
                                    ),
                                }
                            )
                            segments.extend(
                                replace(
                                    segment,
                                    review_reasons=(
                                        (*segment.review_reasons, "safety_flagged")
                                        if handling == "flagged"
                                        else segment.review_reasons
                                    ),
                                )
                                for segment in _fallback_segments(
                                    chunk, sequence_offset=len(segments)
                                )
                            )
                            continue
                        from nevo.notifications.me_copy import hard_refusal_message

                        review_notes.append(
                            {
                                "code": "lesson_text_refused_hard",
                                "chunkNumber": index,
                                "pageNumbers": pages,
                                "reasonCategory": category or "unspecified",
                                "safetyEventId": str(error.event_id) if error.event_id else None,
                                "message": hard_refusal_message(
                                    category=category, page=pages[0] if pages else None
                                ),
                            }
                        )
                        held_text = "This section is held for safety review."
                        segments.extend(
                            replace(
                                segment,
                                body=held_text,
                                text_variant={"body": held_text},
                                audio_variant=None,
                                available_modalities=(ContentModality.TEXT,),
                                review_reasons=(*segment.review_reasons, "safety_hold"),
                            )
                            for segment in _fallback_segments(
                                held_text, sequence_offset=len(segments)
                            )
                        )
                        continue
                    review_notes.append(
                        {
                            "code": "lesson_text_blocked_by_safety",
                            #: Which check held it, as a word rather than as
                            #: an inference.
                            #:
                            #: The two situations are not alike. A hold at
                            #: the first check means the teacher's own file
                            #: has something in it. A hold later means the
                            #: file was fine and Nevo's generated content was
                            #: refused, which is our problem and not theirs.
                            #: The message said so, but the code did not, so
                            #: the screen showed one banner for both and a
                            #: teacher read "held" as "your file was
                            #: rejected" - which is behind at least one of
                            #: last week's false-positive escalations.
                            #:
                            #: textRetained happened to carry the same
                            #: distinction, but as a double negative about
                            #: something else. T12 / SCRUM-354, 20 November.
                            "heldAtCheck": (
                                "lesson_source"
                                if error.phase == "lesson_source"
                                else "generated_content"
                            ),
                            "textRetained": error.phase != "lesson_source",
                            "chunkNumber": index,
                            "safetyEventId": str(error.event_id) if error.event_id else None,
                            "reasonCategory": (
                                error.categories[0] if error.categories else "unspecified"
                            ),
                            "message": (
                                "A safety check held source material in this part of your file. "
                                "The lesson cannot be assigned until this part is resolved."
                                if error.phase == "lesson_source"
                                else "Your file was not the problem. A safety check held "
                                "Nevo's generated content for this part. We will look at the "
                                "check; the lesson cannot be assigned until it is resolved."
                            ),
                            "pageNumbers": chunk_pages[index - 1],
                        }
                    )
                    held_text = (
                        "This section is held for safety review."
                        if error.phase == "lesson_source"
                        else chunk
                    )
                    segments.extend(
                        replace(
                            segment,
                            body=held_text,
                            text_variant={"body": held_text},
                            audio_variant=None,
                            available_modalities=(ContentModality.TEXT,),
                            review_reasons=(*segment.review_reasons, "safety_hold"),
                        )
                        for segment in _fallback_segments(
                            held_text,
                            sequence_offset=len(segments),
                        )
                    )
                    continue
                review_notes.append(
                    {
                        "code": "ai_parse_fallback",
                        "textRetained": True,
                        "chunkNumber": index,
                        "message": (
                            "This chunk used deterministic parsing because the AI "
                            "could not return valid structured lesson data."
                        ),
                        "error": error.__class__.__name__,
                        "reason": str(error)[:300],
                        **_response_forensics(locals().get("result")),
                        "pageNumbers": chunk_pages[index - 1],
                    }
                )
                segments.extend(
                    _fallback_segments(
                        chunk,
                        sequence_offset=len(segments),
                    )
                )

        recap = "\n\n".join(dict.fromkeys(recap_parts)) or recap
        # Segments are independent, and so are pictures and audio: audio reads
        # the script or the body, pictures only set the visual. So the two run
        # side by side, each under its own limit, and their results are merged
        # per segment. The providers rate limit, and a dropped image is a
        # segment the learner never sees, which is why each has a cap.
        media_notes: list[dict[str, object]] = []
        await _report_structure(on_structure, segments, modules)
        await _report(on_stage, UploadStage.PREPARING_ADAPTATIONS)
        try:
            prepared_segments = await _in_parallel(
                lambda segment: self._generate_segment_depth(
                    segment,
                    media_notes,
                    requested_by_user_id=requested_by_user_id,
                    lesson_safety_context=lesson_safety_context,
                    early=early_depth,
                ),
                segments,
                limit=DEPTH_CONCURRENCY,
            )
        finally:
            for task in early_depth.values():
                task.cancel()
        from nevo.content_parsing.deferred_media import core_only

        normalized_segments = [
            _normalize_segment(core_only(segment)) for segment in prepared_segments
        ]

        # Checks the student app cannot put in front of a child.
        #
        # Valid here and undeliverable there were two different things, and
        # only the first was being tested. Heat Transfer had four checks a
        # teacher read and approved; the class saw one. The other three
        # passed review and were dropped by the app at delivery with nothing
        # said, so she believed she had approved four questions no child was
        # ever asked.
        #
        # Approved by Lydia on 10 November: drop them and tell the teacher,
        # rather than lose them silently. Delivering them properly is ranked
        # straight after the three levels pieces, and when that lands this
        # filter narrows to nothing on its own, because the set it checks is
        # APP_DELIVERABLE_ANSWER_TYPES and widening that set is the change.
        undeliverable: list[str] = []
        normalized_segments, assessment = _drop_undeliverable_checks(
            normalized_segments, assessment, undeliverable
        )
        if undeliverable:
            review_notes.append(
                {
                    "code": "question_unusable",
                    "textRetained": True,
                    "reason": "not_deliverable_by_app",
                    "questionCount": len(undeliverable),
                    "questions": undeliverable,
                    "message": (
                        "The app cannot yet ask "
                        f"{'these questions' if len(undeliverable) > 1 else 'this question'} "
                        "in a way a child can answer and have marked, so "
                        f"{'they are' if len(undeliverable) > 1 else 'it is'} not in "
                        "the lesson. The rest of the lesson is unaffected. It only "
                        "asks multiple-choice questions today - a question with a "
                        "number or a typed answer is waiting on that. Nothing is "
                        "wrong with the question itself."
                    ),
                }
            )

        if dropped:
            review_notes.append(
                {
                    "code": "question_unusable",
                    "textRetained": True,
                    "questionCount": len(dropped),
                    "questions": dropped,
                    "message": (
                        "Nevo could not turn "
                        f"{'these questions' if len(dropped) > 1 else 'this question'} "
                        "into something a child can answer and have marked, so "
                        f"{'they were' if len(dropped) > 1 else 'it was'} left out "
                        "of the lesson. The rest of the lesson is unaffected. An "
                        "open question with no single right answer is the usual "
                        "reason; add it back as a discussion point if you want it."
                    ),
                }
            )
        review_notes.extend(_in_segment_order(media_notes, segments))
        parsed = ParsedLesson(
            title=title or request.title,
            segments=tuple(normalized_segments),
            description=description or _lesson_description(normalized_segments),
            review_notes=tuple(review_notes),
            confirmation_summary=_confirmation_summary(segments),
            recap=recap,
            assessment=tuple(assessment),
            gemini_call_count=ai_call_count,
            chunk_count=len(chunks),
            modules=tuple(complete_modules(normalized_segments, modules)),
            defer_optional_media=True,
            optional_media_sources=tuple(prepared_segments),
            page_total=_source_page_total(request.source_text),
        )
        return await self._repository.store(
            request=request,
            parsed=parsed,
            requested_by_user_id=requested_by_user_id,
            existing_lesson_id=existing_lesson_id,
            parse_run_id=parse_run_id,
        )

    async def _generate_media(
        self,
        segments: list[ParsedLessonSegment],
        notes: list[dict[str, object]],
        *,
        requested_by_user_id: UUID,
    ) -> list[ParsedLessonSegment]:
        """Pictures, audio and the depth rewrites at once, merged per segment.

        ``notes`` belongs to this parse, not to the service, so two lessons
        parsing at once cannot see each other's notes. Every note names its
        segment. Both passes run on one event loop, so appends never race.
        """
        visuals_on = self._visual_generation is not None and self._visual_generation.configured
        audio_on = self._audio_generation is not None and self._audio_generation.configured
        depth_on = self._depth_variants.configured
        if not visuals_on and not audio_on and not depth_on:
            return list(segments)

        async def unchanged() -> list[ParsedLessonSegment]:
            return list(segments)

        audio_limit = asyncio.Semaphore(AUDIO_CONCURRENCY)
        visual_pass = (
            _in_parallel(
                lambda segment: self._generate_segment_visual(
                    segment, notes, requested_by_user_id=requested_by_user_id
                ),
                segments,
                limit=VISUAL_CONCURRENCY,
            )
            if visuals_on
            else unchanged()
        )
        audio_pass = (
            asyncio.gather(
                *(self._generate_segment_audio(segment, audio_limit, notes) for segment in segments)
            )
            if audio_on
            else unchanged()
        )
        depth_pass = (
            _in_parallel(
                lambda segment: self._generate_segment_depth(
                    segment, notes, requested_by_user_id=requested_by_user_id
                ),
                segments,
                limit=DEPTH_CONCURRENCY,
            )
            if depth_on
            else unchanged()
        )
        with_visuals, with_audio, with_depth = await asyncio.gather(
            visual_pass, audio_pass, depth_pass
        )
        return [
            _merge_media(original, visual, audio, depth)
            for original, visual, audio, depth in zip(
                segments, with_visuals, with_audio, with_depth, strict=True
            )
        ]

    async def _generate_segment_depth(
        self,
        segment: ParsedLessonSegment,
        notes: list[dict[str, object]],
        *,
        requested_by_user_id: UUID,
        lesson_safety_context=None,
        early: dict[tuple[str | None, str], asyncio.Task[Any]] | None = None,
    ) -> ParsedLessonSegment:
        """The simpler and the longer version of one segment's text.

        A failure here is never a failure of the lesson. The segment keeps the
        teacher's own body, which is what a learner sees today, and the note
        says which segment went without so a teacher is not left guessing.
        """

        if not self._depth_variants.worth_rewriting(segment.body):
            return segment
        started = (early or {}).pop((segment.title, segment.body), None)
        try:
            if started is not None:
                variants, model = await started
            else:
                variants, model = await self._depth_variants.generate(
                    **_depth_arguments(
                        segment,
                        requested_by_user_id,
                        lesson_safety_context,
                        section_id=segment.segment_key,
                    )
                )
        except DepthVariantError as error:
            notes.append(
                {
                    "code": "depth_variants_failed",
                    "segment": segment.segment_key,
                    "reason": str(error)[:300],
                }
            )
            return segment
        if variants.empty:
            notes.append(
                {
                    "code": "depth_variants_rejected",
                    "segment": segment.segment_key,
                    "reason": "Neither rewrite passed the checks against the source.",
                }
            )
            return segment
        for kind in ("simplified", "expanded"):
            if getattr(variants, kind) is None:
                reason = variants.rejection_reasons.get(kind, "missing_rewrite")
                explanations = {
                    "missing_rewrite": "was not generated",
                    "unchanged_source": "repeated the original text",
                    "source_claim_anchors_missing": "did not preserve enough source content",
                    "invented_figures": "introduced numbers absent from the original",
                    "source_figures_missing": "left out numbers from the original",
                    "source_equation_missing": "left out an equation from the original",
                    "not_shorter": "was not shorter than the original",
                    "not_expanded": "did not add enough explanation",
                    "invalid_retry_output": "could not be read on the second attempt",
                }
                notes.append(
                    {
                        "code": "depth_variants_rejected",
                        "segment": segment.segment_key,
                        "variant": kind,
                        "reasonCode": reason,
                        "reason": (
                            f"The {kind} rewrite "
                            + explanations.get(reason, "did not pass the source checks")
                            + ". The original section remains available."
                        ),
                    }
                )
        return replace(
            segment,
            depth_variants=variants.payload(model=model, source_body=segment.body),
            needs_review=True,
            review_reasons=tuple(
                dict.fromkeys((*segment.review_reasons, "depth_variant_review_required"))
            ),
        )

    async def _generate_segment_audio(
        self,
        segment: ParsedLessonSegment,
        limit: asyncio.Semaphore,
        notes: list[dict[str, object]],
    ) -> ParsedLessonSegment:
        generator = self._audio_generation
        if generator is None:
            return segment
        reasons = list(segment.review_reasons)
        needs_review = segment.needs_review
        audio_variant = segment.audio_variant
        calculation_variant = segment.calculation_variant

        async def clip(script: str) -> dict[str, object]:
            # The limit is on clips, so a segment's own narrations queue behind
            # it the same as another segment's audio does.
            async with limit:
                try:
                    clip_result = await generator.generate(script)
                except AudioGenerationError as error:
                    PROVIDERS.record(LESSON_AUDIO, ok=False, detail=str(error))
                    raise
                PROVIDERS.record(LESSON_AUDIO, ok=True)
                return clip_result

        async def segment_audio() -> None:
            nonlocal audio_variant, needs_review
            if audio_variant is None:
                return
            try:
                audio_variant = await clip(str(audio_variant.get("script") or segment.body))
            except AudioGenerationError as error:
                needs_review = True
                reasons.append("audio_generation_failed")
                notes.append(
                    {
                        "code": "audio_generation_failed",
                        "segment": segment.segment_key,
                        "reason": str(error)[:300],
                    }
                )

        async def step_audio(step: dict[str, object]) -> tuple[dict[str, object], bool]:
            """The step with its narration made, and whether that failed."""
            generated_step = dict(step)
            narration = _dict_or_none(step.get("narrationAudio"))
            if narration is None:
                return generated_step, False
            try:
                generated_audio = await clip(
                    str(narration.get("script") or step.get("prompt") or "")
                )
            except AudioGenerationError:
                return generated_step, True
            generated_step["narrationAudio"] = {
                **generated_audio,
                "stepId": str(step.get("stepId") or ""),
            }
            return generated_step, False

        steps = (
            _dict_list(calculation_variant.get("steps")) if calculation_variant is not None else []
        )
        _, step_results = await asyncio.gather(
            segment_audio(),
            asyncio.gather(*(step_audio(step) for step in steps)),
        )

        if calculation_variant is not None:
            calculation_variant = dict(calculation_variant)
            calculation_variant["steps"] = [step for step, _ in step_results]
            if any(failed for _, failed in step_results):
                needs_review = True
                reasons.append("calculation_audio_generation_failed")

        return replace(
            segment,
            audio_variant=audio_variant,
            calculation_variant=calculation_variant,
            needs_review=needs_review,
            review_reasons=tuple(dict.fromkeys(reasons)),
        )

    async def _generate_segment_visual(
        self,
        segment: ParsedLessonSegment,
        notes: list[dict[str, object]],
        *,
        requested_by_user_id: UUID | None = None,
        lesson_safety_context=None,
    ) -> ParsedLessonSegment:
        generator = self._visual_generation
        # Calculation drawings are deterministic scaffold data. A generated
        # picture beside that model can disagree with it, so calculations
        # never enter the image pipeline.
        if segment.content_type is LessonContentType.CALCULATION:
            return replace(segment, visual_variant=None)
        # Practice-question pictures can reveal the answer. Teaching sections
        # with a separate check may have a picture, but the reviewer receives
        # the check and expected answer as review-only context.
        if segment.content_type == LessonContentType.PRACTICE_QUESTION:
            return replace(segment, visual_variant=None)
        if generator is None or ContentModality.VISUAL not in segment.available_modalities:
            return segment
        requested_prompt = None
        if segment.visual_variant is not None:
            requested_prompt = _optional_string(segment.visual_variant.get("prompt"))
        started = time.perf_counter()
        try:
            kwargs = {}
            if isinstance(generator, EducationalImageService):
                if segment.comprehension_checkpoints:
                    kwargs["review_context"] = (
                        f"{segment.body}\n\nAssessment checks and expected answers "
                        "(review only): "
                        f"{json.dumps(segment.comprehension_checkpoints, default=str)}"
                    )

            if isinstance(generator, EducationalImageService) and requested_by_user_id is not None:

                async def source_check():
                    return await self._ai_gateway.check_content(
                        segment.body,
                        requester_user_id=requested_by_user_id,
                        phase="illustration_source",
                        lesson_context=lesson_safety_context,
                    )

                kwargs["source_check"] = source_check
            visual = await generator.generate(
                title=segment.title,
                lesson_text=segment.body,
                requested_prompt=requested_prompt,
                **kwargs,
            )
            PROVIDERS.record(LESSON_IMAGES, ok=True)
        except VisualGenerationError as error:
            from nevo.ai_gateway.safety import SafetyBlocked

            blocked = error.__cause__ if isinstance(error.__cause__, SafetyBlocked) else None
            if blocked is not None:
                # Used to re-raise, which cost the teacher the whole upload
                # because one segment's picture was refused. The block here is
                # about the image prompt or the drawn image, not the lesson:
                # the source itself is checked once at the top of the parse and
                # still fails the upload if it is refused. So this costs the
                # segment its picture, the way a dropped connection or a failed
                # educational review already does.
                #
                # The categories and the phase go to the log, not to the note.
                # A teacher is told that a safety check held the picture back
                # and never which rule fired or what in her material matched
                # it (Lydia, 9 November). We still need the detail to tell a
                # real refusal from a Food Chains-style false positive, so it
                # is recorded where we can read it and she cannot.
                PROVIDERS.record(LESSON_IMAGES, ok=False, detail=str(blocked))
                logger.warning(
                    "Picture refused by safety segment=%s title=%s phase=%s categories=%s",
                    segment.segment_key,
                    segment.title,
                    blocked.phase,
                    ",".join(sorted(blocked.categories or ())) or "unnamed",
                )
                notes.append(
                    {
                        "code": "visual_blocked_by_safety",
                        "segment": segment.segment_key,
                        "message": VISUAL_BLOCKED_MESSAGE,
                        "secondsSpent": round(time.perf_counter() - started, 1),
                    }
                )
                return replace(
                    segment,
                    visual_variant=None,
                    needs_review=True,
                    review_reasons=tuple(
                        dict.fromkeys((*segment.review_reasons, "visual_blocked_by_safety"))
                    ),
                )
            PROVIDERS.record(LESSON_IMAGES, ok=False, detail=str(error))
            # Into the run's notes, not only the log. "visual_generation_failed"
            # on its own told nobody why, which is how every image in a lesson
            # went missing for two days without anyone being able to say what
            # had gone wrong.
            notes.append(
                {
                    "code": "visual_generation_failed",
                    "segment": segment.segment_key,
                    "reason": str(error)[:300],
                    "secondsSpent": round(time.perf_counter() - started, 1),
                }
            )
            return replace(
                segment,
                visual_variant=None,
                needs_review=True,
                review_reasons=tuple(
                    dict.fromkeys((*segment.review_reasons, "visual_generation_failed"))
                ),
            )
        return replace(segment, visual_variant=visual)


def _merge_media(
    original: ParsedLessonSegment,
    with_visual: ParsedLessonSegment,
    with_audio: ParsedLessonSegment,
    with_depth: ParsedLessonSegment,
) -> ParsedLessonSegment:
    """One segment from the passes that each worked on a copy of it.

    Each pass changes its own fields and nothing else, so the merge takes
    every field from the pass that owns it: the picture from the visual pass,
    the narration and the calculation steps from the audio pass, the two
    rewrites from the depth pass. Review state is the one thing they share, so
    it is combined - a failure in any pass stays flagged, and a reason raised
    twice is not repeated.
    """
    reasons = dict.fromkeys(
        (
            *original.review_reasons,
            *with_visual.review_reasons,
            *with_audio.review_reasons,
            *with_depth.review_reasons,
        )
    )
    return replace(
        original,
        visual_variant=with_visual.visual_variant,
        audio_variant=with_audio.audio_variant,
        calculation_variant=with_audio.calculation_variant,
        depth_variants=with_depth.depth_variants,
        needs_review=original.needs_review or with_visual.needs_review or with_audio.needs_review,
        review_reasons=tuple(reasons),
    )


def _in_segment_order(
    notes: list[dict[str, object]],
    segments: list[ParsedLessonSegment],
) -> list[dict[str, object]]:
    """Notes arrive in whatever order the providers answered; read them in the
    order of the lesson."""
    position: dict[object, int] = {}
    for index, segment in enumerate(segments):
        position.setdefault(segment.segment_key, index)
    return sorted(
        notes,
        key=lambda note: (position.get(note.get("segment"), len(position)), str(note["code"])),
    )


def _source_for_prompt(request: ContentParseRequest) -> str:
    if request.pages:
        return "\n\n".join(_page_text(page) for page in request.pages)
    if request.source_text and request.source_text.strip():
        return request.source_text.strip()
    reference = request.source_metadata.get("importReference")
    if request.source_type in {
        LessonSourceType.GOOGLE_DRIVE,
        LessonSourceType.ONEDRIVE,
    } and isinstance(reference, str):
        return reference
    raise ValueError("content parsing requires source text, pages, or import reference")


def _page_text(page: SourcePage) -> str:
    return f"[Page {page.page_number}]\n{page.text.strip()}"


def _chunks(source: str) -> list[str]:
    return _bounded_chunks(source.strip(), MAX_CHUNK_CHARS)


def _pass_source(chunks: list[str], index: int) -> str:
    if len(chunks) == 1:
        return chunks[0]
    previous = chunks[index - 2][-500:] if index > 1 else ""
    following = chunks[index][:500] if index < len(chunks) else ""
    return (
        f"Part {index} of {len(chunks)} of ONE continuous lesson. Convert only CURRENT SOURCE. "
        "Neighbour context is orientation, never extra source to repeat. Do not reintroduce "
        "earlier concepts. Do not add a lesson introduction except in part 1. Only the final "
        "part may add a wrap-up or assessment; other parts return recap null and assessment [].\n"
        f"PREVIOUS CONTEXT ONLY:\n{previous}\nCURRENT SOURCE:\n{chunks[index - 1]}"
        f"\nNEXT CONTEXT ONLY:\n{following}"
    )


def _without_contents_pages(source: str) -> tuple[str, list[int]]:
    """Keep navigation in the retained source, not generated teaching content."""
    markers = list(re.finditer(r"(?m)^\[Page (\d+)\][ \t]*$", source))
    if not markers:
        return source, []
    retained = [source[: markers[0].start()]]
    omitted: list[int] = []
    in_contents = False
    for index, marker in enumerate(markers):
        end = markers[index + 1].start() if index + 1 < len(markers) else len(source)
        page = source[marker.start() : end]
        heading = bool(re.search(r"(?im)^\s*(?:table of )?contents\s*$", page))
        listing_lines = len(re.findall(r"(?m)(?:\.\s*){3,}\d+\s*$", page))
        in_contents = listing_lines >= 3 and (heading or in_contents)
        if in_contents:
            omitted.append(int(marker.group(1)))
        else:
            retained.append(page)
    content = "".join(retained)
    if omitted and not content.strip():
        raise ValueError("No teaching content was found beyond the contents pages")
    return content, omitted


def _is_wrapup(title: str | None) -> bool:
    return bool(
        re.match(
            r"^(?:lesson recap|lesson summary|key takeaways|wrap[ -]?up|conclusion)\b",
            (title or "").strip(),
            re.IGNORECASE,
        )
    )


def _bounded_chunks(source: str, limit: int) -> list[str]:
    """Prefer structural boundaries but enforce the cap even on one huge line."""
    chunks: list[str] = []
    start = 0
    boundaries = (
        r"(?m)^\[Page \d+\][ \t]*$",
        r"\n{2,}",
        r"(?<!\d[.])(?<=[.!?])\s+",
        r"\n",
        r"\s+",
    )
    while len(source) - start > limit:
        window = source[start : start + limit]
        cut = limit
        for pattern in boundaries:
            matches = [match for match in re.finditer(pattern, window) if match.start() > 0]
            if matches:
                cut = matches[-1].start()
                break
        chunks.append(source[start : start + cut])
        start += cut
    if start < len(source):
        chunks.append(source[start:])
    return chunks or [""]


def _parse_model() -> str | None:
    """AI_PARSE_MODEL, read per upload so a config change needs no deploy of code."""

    from nevo.ai_gateway.config import AiGatewaySettings

    return AiGatewaySettings().parse_model or None


def _depth_arguments(
    segment: ParsedLessonSegment,
    requested_by_user_id: UUID,
    lesson_safety_context: Any,
    *,
    section_id: str,
) -> dict[str, Any]:
    """What a section's depth call is asked with, wherever it starts."""

    return {
        "title": segment.title,
        "body": segment.body,
        "requested_by_user_id": requested_by_user_id,
        "lesson_safety_context": (
            lesson_safety_context.model_copy(update={"section_id": section_id})
            if lesson_safety_context
            else None
        ),
        "key_terms": [
            str(item.get("term"))
            for item in (segment.text_variant or {}).get("keyTerms", [])
            if isinstance(item, dict) and item.get("term")
        ],
    }


def _missing_text_pages(source: str) -> list[int]:
    markers = list(re.finditer(r"(?m)^\[Page (\d+)\][ \t]*$", source))
    return [
        int(marker.group(1))
        for index, marker in enumerate(markers)
        if not source[
            marker.end() : markers[index + 1].start() if index + 1 < len(markers) else len(source)
        ].strip()
    ]


def _assessment_questions(payload: dict[str, object]) -> list[dict[str, object]]:
    """The questions a lesson closes on, in checkpoint shape.

    Same shape as a segment checkpoint on purpose: one renderer serves both,
    and a client that can already ask a mid-lesson question can ask an
    end-of-lesson one without new code.
    """
    return checkpoint_payloads(
        _question_list(payload.get("assessment")),
        segment_key="lesson-assessment",
        strict=True,
    )


def _source_has_answer(source: str, question: dict[str, object]) -> bool:
    """Only an explicit source answer beside the same question counts as authored."""
    prompt = " ".join(str(question.get("prompt") or "").split()).casefold()
    key = question.get("answerKey")
    if len(prompt) < 12 or key is None or isinstance(key, (list, dict)):
        return False
    normalized = " ".join(source.split()).casefold()
    start = normalized.find(prompt)
    if start < 0:
        return False
    following = normalized[start + len(prompt) : start + len(prompt) + 700]
    answer = re.escape(str(key).strip().casefold())
    return bool(re.search(rf"\b(?:correct\s+)?answer\s*[:=-]\s*{answer}(?!\w)", following))


def _mark_source_authorship(payload: dict[str, object], source: str) -> None:
    normalized = " ".join(source.split()).casefold()
    groups = [
        item.get("comprehension_checkpoints") or item.get("comprehensionCheckpoints")
        for item in payload.get("segments", [])
        if isinstance(item, dict)
    ]
    for group in [*groups, payload.get("assessment")]:
        if not isinstance(group, list):
            continue
        for question in group:
            if not isinstance(question, dict):
                continue
            prompt = " ".join(str(question.get("prompt") or "").split()).casefold()
            authored = (
                _source_has_answer(source, question)
                if question.get("answerKey") is not None
                else len(prompt) >= 12 and prompt in normalized
            )
            question["authoredBy"] = "person" if authored else "nevo"
            if question.get("masteryLevel") in {"knowledge", "application", "analysis"}:
                # The parser's classification is generated even when the underlying
                # question and answer are present verbatim in the teacher's source.
                question["masteryLevelAuthoredBy"] = "nevo"
            else:
                question.pop("masteryLevel", None)
                question.pop("masteryLevelAuthoredBy", None)


def _drop_unusable_questions(payload: dict[str, Any]) -> list[str]:
    """Remove questions no renderer can take, and say which they were.

    Returns the prompt of each one dropped, so the teacher is told what was
    left out rather than quietly getting a shorter lesson. An upload losing
    a question silently is the failure the ai_parse_fallback note exists to
    prevent, and this is the same hazard by a different route.

    A question is dropped only after targeted repair has already failed on
    it three times. The commonest case is an open question a teacher wrote
    for discussion - there is no answer to mark against, so nothing can ask
    it of a child and score it.
    """

    dropped: list[str] = []

    def _usable(question: object) -> bool:
        if not isinstance(question, dict):
            dropped.append("a question that was not structured")
            return False
        try:
            checkpoint_payloads([question], segment_key="probe", strict=True)
        except (UnclassifiableQuestionError, TypeError, ValueError):
            label = " ".join(str(question.get("prompt") or "").split())[:160]
            dropped.append(label or str(question.get("id") or "an unnamed question"))
            return False
        return True

    # Both spellings, as _mark_source_authorship reads them: the model
    # returns one or the other and filtering only one would leave the
    # unusable question in place and the parse still failing.
    for segment in payload.get("segments") or []:
        if not isinstance(segment, dict):
            continue
        for key in ("comprehension_checkpoints", "comprehensionCheckpoints"):
            questions = segment.get(key)
            if isinstance(questions, list):
                segment[key] = [q for q in questions if _usable(q)]
    assessment = payload.get("assessment")
    if isinstance(assessment, list):
        payload["assessment"] = [q for q in assessment if _usable(q)]
    return dropped


def _question_list(value):
    if value is None:
        return []
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise UnclassifiableQuestionError(
            "Unclassifiable question: expected structured question items"
        )
    return value


def _segments_from_payload_list(
    payload: dict[str, object],
    *,
    sequence_offset: int,
) -> list[ParsedLessonSegment]:
    items = _dict_list(payload.get("segments"))
    if not items:
        raise ValueError("AI provider payload had no segments")
    return [
        _segment_from_payload(item, sequence_order=sequence_offset + index)
        for index, item in enumerate(items, start=1)
    ]


def _segments_from_ai(
    text: str,
    *,
    sequence_offset: int,
) -> tuple[ParsedLessonSegment, ...]:
    payload = _json_payload(text)
    raw_segments = payload.get("segments")
    if not isinstance(raw_segments, list) or not raw_segments:
        raise ValueError("AI provider returned no parseable segments")
    parsed: list[ParsedLessonSegment] = []
    for index, item in enumerate(raw_segments, start=1):
        if not isinstance(item, dict):
            continue
        parsed.append(
            _segment_from_payload(
                item,
                sequence_order=sequence_offset + index,
            )
        )
    if not parsed:
        raise ValueError("AI provider returned only malformed segments")
    return tuple(parsed)


async def _all_or_none[T](work: Iterable[Coroutine[Any, Any, T]]) -> list[T]:
    """Every result in order, or the first failure with the rest stopped.

    ``asyncio.gather`` alone raises the first failure and leaves the others
    running. On 18 Dec two failed textbook uploads left about 2,300 checks
    running behind them, and a three-page file waited twelve minutes for them.
    """

    tasks = [asyncio.create_task(item) for item in work]
    try:
        return list(await asyncio.gather(*tasks))
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise


async def _in_parallel(
    step: Callable[[ParsedLessonSegment], Awaitable[ParsedLessonSegment]],
    segments: list[ParsedLessonSegment],
    *,
    limit: int,
) -> list[ParsedLessonSegment]:
    gate = asyncio.Semaphore(limit)

    async def bounded(segment: ParsedLessonSegment) -> ParsedLessonSegment:
        async with gate:
            return await step(segment)

    return await _all_or_none(bounded(segment) for segment in segments)


def _duration_ms(value: object) -> int | None:
    """Keep a measured length, and keep not-measured as not-measured."""
    if not isinstance(value, (int, float, str)):
        return None
    try:
        measured = int(value)
    except (TypeError, ValueError):
        return None
    return measured or None


def _response_forensics(result: object) -> dict[str, object]:
    """Enough about the answer to tell a cut-off one from a badly written one.

    These need opposite fixes - more room versus a better prompt - and the
    exception alone cannot tell them apart. This used to be guessed by counting
    braces across the whole response, which was wrong twice over: the parser
    reads a slice from the first brace to the LAST one, so an answer cut off
    mid-object gets trimmed to something balanced, and the guess then described
    text the parser had never seen. It reported "not truncated" on a response
    that ended at character 24,537 of its own output.

    So stop guessing. The provider says why it stopped; "max_tokens" is the
    answer being cut off and nothing else is.
    """

    text = getattr(result, "text", None)
    text = text if isinstance(text, str) else ""
    stop_reason = getattr(result, "stop_reason", None)
    forensics: dict[str, object] = {
        "stopReason": stop_reason,
        "truncated": stop_reason == "max_tokens",
        "responseChars": len(text),
        "outputTokens": getattr(result, "output_tokens", 0),
    }
    if text:
        # The last of what the parser actually tried to read. A cut-off answer
        # ends mid-key or mid-number and says so at a glance.
        forensics["responseTail"] = text.strip()[-180:]
    return forensics


def _json_payload(text: str) -> dict[str, object]:
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```(?:json)?", "", stripped).strip()
        stripped = re.sub(r"```$", "", stripped).strip()
    start = stripped.find("{")
    end = stripped.rfind("}")
    if start == -1 or end == -1:
        raise json.JSONDecodeError("missing JSON object", stripped, 0)
    payload = json.loads(stripped[start : end + 1])
    if not isinstance(payload, dict):
        raise ValueError("AI provider payload must be a JSON object")
    return payload


def _modules_from_payload(payload, segments) -> list[ParsedLessonModule]:
    available = {segment.segment_key for segment in segments}
    used = set()
    modules = []
    raw_modules = payload.get("modules")
    for item in raw_modules if isinstance(raw_modules, list) else []:
        if not isinstance(item, dict):
            continue
        keys = item.get("segmentKeys")
        if not isinstance(keys, list):
            indices = item.get("segment_indices") or []
            keys = [
                segments[index].segment_key
                for index in indices
                if isinstance(index, int) and 0 <= index < len(segments)
            ]
        keys = [str(key) for key in keys]
        title = str(item.get("title") or "").strip()
        if (
            not title
            or not keys
            or len(keys) != len(set(keys))
            or any(key not in available or key in used for key in keys)
        ):
            continue
        used.update(keys)
        modules.append(
            ParsedLessonModule(
                title=title,
                segment_keys=tuple(keys),
                recap=_optional_string(item.get("recap")),
                preview=_optional_string(item.get("preview")),
            )
        )
    return complete_modules(segments, modules if used == available else [])


def complete_modules(segments, modules):
    """Keep authored grouping, or group intact sections under their source titles."""
    keys = [key for module in modules for key in module.segment_keys]
    available = {segment.segment_key for segment in segments}
    if modules and len(keys) == len(set(keys)) and set(keys) == available:
        return list(modules)
    if len(segments) < 6:
        return []
    return [
        ParsedLessonModule(
            title=group[0].title or "Exploring this idea",
            segment_keys=tuple(segment.segment_key for segment in group),
            preview=group[0].body.split("\n", 1)[0][:240] or None,
        )
        for index in range(0, len(segments), 3)
        if (group := segments[index : index + 3])
    ]


def _segment_from_payload(
    item: dict[str, object],
    *,
    sequence_order: int,
) -> ParsedLessonSegment:
    content_type = _content_type(str(item.get("content_type", "")))
    body = str(item.get("body") or item.get("text") or "").strip()
    if not body:
        body = str(item.get("title") or "Review this segment.").strip()
    raw_modalities = item.get("availableModalities") or item.get("available_modalities")
    modalities = _modalities(raw_modalities)
    calculation_variant = _dict_or_none(item.get("calculation_variant"))
    review_reasons = _review_reasons(item.get("review_reasons"))
    needs_review = bool(item.get("needs_review")) or bool(item.get("needsReview"))
    # S153: the model says where a section's start or end in the source was
    # not clear. Kept as a reason only; it never holds the section back.
    if item.get("uncertain_boundary") is True or item.get("uncertainBoundary") is True:
        review_reasons.append("boundary_unclear")
    if calculation_variant is not None:
        content_type = LessonContentType.CALCULATION
        modalities = (ContentModality.INTERACTIVE, ContentModality.VISUAL)
        calculation_variant, calculation_review = _validated_calculation_variant(
            calculation_variant,
        )
        if calculation_variant:
            source = " ".join(body.casefold().split())
            steps = []
            for raw in calculation_variant.get("steps", []):
                step = dict(raw)
                parts = step.get("pendingParts") or []
                if parts and all(" ".join(part.casefold().split()) in source for part in parts):
                    step["parts"] = step.pop("pendingParts")
                    step["partsReviewStatus"] = "authored"
                steps.append(step)
            calculation_variant = {**calculation_variant, "steps": steps}
        if calculation_review:
            review_reasons.append(calculation_review)
            needs_review = True
    checkpoints = _question_list(
        item.get("comprehension_checkpoints") or item.get("comprehensionCheckpoints")
    )
    for checkpoint in checkpoints:
        checkpoint.setdefault(
            "conceptName",
            str(item.get("concept_name") or item.get("title") or body[:80]),
        )
        # The model is asked for the name of the idea and sometimes writes an
        # identifier instead - conductorVsInsulator, stack_pitfall. Fixed on
        # the way in as well as on the way out, so new lessons stop carrying
        # keys at all rather than relying on every reader to tidy them.
        readable = readable_concept_name(checkpoint.get("conceptName"))
        if readable:
            checkpoint["conceptName"] = readable
        # Generated guidance is never published directly to a learner. Teacher
        # approval covers both the open-ended prompts and their markable steps.
        if checkpoint.get("guidedSteps") or checkpoint.get("guidedQuestions"):
            checkpoint["guidedStepsReviewStatus"] = "pending_review"
    checkpoints = checkpoint_payloads(
        [{**checkpoint, "conceptId": None} for checkpoint in checkpoints],
        segment_key=str(item.get("segment_key") or sequence_order),
        strict=True,
    )
    return ParsedLessonSegment(
        segment_key=str(item.get("segment_key") or f"segment-{sequence_order}"),
        content_type=content_type,
        sequence_order=sequence_order,
        title=_optional_string(item.get("title")),
        body=body,
        available_modalities=modalities,
        comprehension_checkpoints=tuple(checkpoints),
        text_variant=_text_variant(item.get("text_variant"), body, authored_by="nevo"),
        visual_variant=_dict_or_none(item.get("visual_variant")),
        audio_variant=_audio_variant(item.get("audio_variant"), body),
        interactive_variant=_interactive_variant(
            item.get("interactive_variant"), body, title=_optional_string(item.get("title"))
        ),
        calculation_variant=calculation_variant,
        needs_review=needs_review,
        review_reasons=tuple(review_reasons),
    )


#: A page marker anywhere in a line, not only alone on one.
_PAGE_MARKER_ANYWHERE = re.compile(r"\[Page \d+\][ \t]*")


def _readable_body(part: str) -> str:
    """Tidy raw extracted text before a child is shown it.

    A fallback section is the PDF reader's own output, and two of its habits
    reach the child. It writes "[Page 1]" markers for our benefit, and Chidi
    read one on 12 November. And it breaks lines where the page broke them,
    so "A mixture contains two / or more substances" arrives as two lines
    mid-sentence.

    A line is joined to the next only when it does not end in sentence
    punctuation and the next begins in lower case. That is a wrapped
    sentence. A heading, a numbered step and a line ending in a full stop
    all keep their break, so the activity lists in a practical still read as
    lists.
    """

    without_markers = _PAGE_MARKER_ANYWHERE.sub("", part)
    lines = [line.rstrip() for line in without_markers.split("\n")]
    out: list[str] = []
    for line in lines:
        stripped = line.strip()
        if (
            out
            and stripped
            and out[-1]
            and not re.search(r"[.!?:;]$", out[-1])
            and stripped[:1].islower()
        ):
            out[-1] = f"{out[-1]} {stripped}"
            continue
        out.append(stripped)
    return "\n".join(out).strip()


def _fallback_segments(
    source: str,
    *,
    sequence_offset: int,
) -> tuple[ParsedLessonSegment, ...]:
    parts = [
        part.strip()
        for paragraph in re.split(r"\n{2,}", source)
        for part in _bounded_chunks(paragraph, 1800)
        if part.strip()
    ]
    if not parts:
        parts = [source.strip() or "Teacher review required."]
    segments: list[ParsedLessonSegment] = []
    for index, part in enumerate(parts, start=1):
        part = _readable_body(part)
        if not part:
            continue
        sequence_order = sequence_offset + index
        content_type = _infer_content_type(part)
        modalities = _fallback_modalities(content_type, part)
        segments.append(
            ParsedLessonSegment(
                segment_key=f"fallback-{sequence_order}",
                content_type=content_type,
                sequence_order=sequence_order,
                title=_fallback_title(part, sequence_order),
                body=part,
                available_modalities=modalities,
                # A generic prompt without an authored answer cannot be marked
                # and must never become a lesson gate. Fallback sections remain
                # teacher-reviewable, with no fabricated checkpoint.
                comprehension_checkpoints=(),
                text_variant={"body": part},
                audio_variant=_placeholder_audio_variant(part),
                interactive_variant=None,
                needs_review=True,
                review_reasons=("deterministic_parse_used",),
            )
        )
    return tuple(segments)


WORDS_READ_PER_MINUTE = 130
"""Deliberately below adult silent-reading pace: these are school learners
working through new material, not skimming."""

MINUTES_BY_CONTENT_TYPE = {
    LessonContentType.PRACTICE_QUESTION: 3,
    LessonContentType.CALCULATION: 3,
    LessonContentType.WORKED_EXAMPLE: 2,
}
"""Floor for segments whose cost is the thinking, not the reading."""


def estimate_segment_minutes(segment: ParsedLessonSegment) -> int:
    """Rough minutes to work through one segment.

    Reading time from word count, floored per content type so a two-line
    practice question is not billed at zero minutes. An estimate for planning,
    not a measurement — the review screen presents it as approximate.
    """
    words = len(segment.body.split())
    reading = math.ceil(words / WORDS_READ_PER_MINUTE) if words else 0
    floor = MINUTES_BY_CONTENT_TYPE.get(segment.content_type, 1)
    checkpoints = len(segment.comprehension_checkpoints)
    return max(reading + checkpoints, floor)


def _normalize_segment(segment: ParsedLessonSegment) -> ParsedLessonSegment:
    reasons = list(segment.review_reasons)
    needs_review = segment.needs_review
    modalities = tuple(dict.fromkeys(segment.available_modalities))
    if (
        segment.content_type is not LessonContentType.CALCULATION
        and segment.interactive_variant is not None
        and ContentModality.INTERACTIVE not in modalities
    ):
        modalities = (*modalities, ContentModality.INTERACTIVE)
    visual_variant = segment.visual_variant
    if not _is_generated_image_variant(visual_variant):
        visual_variant = None
    if (
        segment.content_type is not LessonContentType.CALCULATION
        and ContentModality.VISUAL in modalities
        and not _has_visual_delivery(segment)
    ):
        visual_variant = None
        modalities = tuple(
            modality for modality in modalities if modality is not ContentModality.VISUAL
        )
        needs_review = True
        reasons.append("visual_variant_image_generation_failed")
    audio_variant = segment.audio_variant
    if ContentModality.AUDIO in modalities and not _has_audio_delivery(audio_variant):
        audio_variant = None
        modalities = tuple(
            modality for modality in modalities if modality is not ContentModality.AUDIO
        )
        needs_review = True
        reasons.append("audio_generation_failed")
    if (
        segment.content_type is not LessonContentType.CALCULATION
        and ContentModality.INTERACTIVE in modalities
        and segment.interactive_variant is None
    ):
        modalities = tuple(
            modality for modality in modalities if modality is not ContentModality.INTERACTIVE
        )
        needs_review = True
        reasons.append("interactive_activity_missing")
    if segment.content_type is LessonContentType.CALCULATION:
        visual_variant = None
        modalities = (ContentModality.INTERACTIVE,) if segment.calculation_variant else ()
        if segment.calculation_variant is None:
            # Without the co-construction this is not a calculation any more,
            # whatever else survived. It used to fall back only when nothing
            # at all was left, so a rejected variant that still had a picture
            # went out as a lone image: a child got a diagram of a sum and no
            # words. The text is always there, so give it back.
            modalities = (ContentModality.TEXT, *modalities)
            if _has_audio_delivery(audio_variant):
                modalities = (*modalities, ContentModality.AUDIO)
            needs_review = True
            reasons.append("calculation_segment_has_no_interactive_delivery")
    elif ContentModality.TEXT not in modalities:
        modalities = (ContentModality.TEXT, *modalities)
    if len(modalities) < 2 and segment.content_type is not LessonContentType.CALCULATION:
        needs_review = True
        reasons.append("fewer_than_two_modalities")
    return ParsedLessonSegment(
        segment_key=segment.segment_key,
        content_type=segment.content_type,
        sequence_order=segment.sequence_order,
        title=segment.title,
        body=segment.body,
        available_modalities=modalities,
        comprehension_checkpoints=segment.comprehension_checkpoints,
        text_variant=segment.text_variant or {"body": segment.body},
        visual_variant=visual_variant,
        audio_variant=audio_variant,
        interactive_variant=segment.interactive_variant,
        calculation_variant=segment.calculation_variant,
        depth_variants=segment.depth_variants,
        needs_review=needs_review,
        review_reasons=tuple(dict.fromkeys(reasons)),
        estimated_minutes=segment.estimated_minutes or estimate_segment_minutes(segment),
    )


def _has_visual_delivery(segment: ParsedLessonSegment) -> bool:
    if segment.content_type is LessonContentType.CALCULATION and segment.calculation_variant:
        return False
    return _is_generated_image_variant(segment.visual_variant)


def _is_generated_image_variant(value: dict[str, object] | None) -> bool:
    if not isinstance(value, dict):
        return False
    if value.get("type") != AI_GENERATED_IMAGE_TYPE:
        return False
    required = ("imageUrl", "prompt", "provider", "generatedAt")
    return all(isinstance(value.get(field), str) and value.get(field) for field in required)


def _has_audio_delivery(value: dict[str, object] | None) -> bool:
    return bool(isinstance(value, dict) and str(value.get("audioUrl") or "").strip())


def _step_answer(value: object) -> str | int | float | bool | None:
    """What this step is answered with, left in the type the model sent.

    A numeric step answered "3000" and one answered 3000 are the same answer,
    and coercing either way loses something: quote a number and a client has
    to parse it back, stringify a fraction like "3/4" and it stops being one.
    """

    if isinstance(value, bool | int | float):
        return value
    text = str(value or "").strip()
    return text or None


def _manipulative(value: object) -> dict[str, object] | None:
    """What a drag step gives a learner to move, if the model described one.

    Refused rather than half-accepted: a fraction bar cut into no pieces, or
    into a shape we have no renderer for, is worse on screen than a step that
    asks the child to type.
    """

    if not isinstance(value, dict):
        return None
    kinds = {kind.value for kind in ManipulativeKind}
    kind = str(value.get("kind") or "").strip()
    kind = {"bar": "fraction_bar", "dots": "counters"}.get(kind, kind)
    if kind not in kinds:
        return None
    try:
        parts = int(value.get("parts") or 0)
        rows = int(value.get("rows") or 1)
    except (TypeError, ValueError):
        return None
    if not 1 <= parts <= 100 or not 1 <= rows <= 20:
        return None
    piece_ids = [
        str(item).strip()
        for item in (value.get("pieceIds") if isinstance(value.get("pieceIds"), list) else [])
        if str(item).strip()
    ]
    return {
        "kind": kind,
        "parts": parts,
        "rows": rows,
        "labels": _labels(value.get("labels")),
        "pieceIds": piece_ids[: parts * rows]
        or [f"piece-{index}" for index in range(1, parts * rows + 1)],
    }


def _calculation_scaffold(value: object) -> dict[str, object] | None:
    """Validate the finite drawing vocabulary the lesson player implements."""

    if not isinstance(value, dict):
        return None
    kind = str(value.get("kind") or "").strip()
    legacy_kinds = {"fraction_bar": "bar", "counters": "dots"}
    kind = legacy_kinds.get(kind, kind)
    if kind not in {"bar", "number_line", "dots", "array", "place_value"}:
        logger.warning(
            "Unsupported calculation scaffold kind %r; keeping the calculation steps", kind
        )
        return None
    try:
        parts = int(value.get("parts") or 0)
        rows = int(value.get("rows") or 1)
    except (TypeError, ValueError):
        return None
    if not 1 <= parts <= 100 or not 1 <= rows <= 20:
        return None
    raw_marks = value.get("marks")
    marks = (
        [item for item in raw_marks if isinstance(item, str | int | float)]
        if isinstance(raw_marks, list)
        else []
    )
    labels = _labels(value.get("labels"))
    mark_ids = [
        str(item).strip()
        for item in (value.get("markIds") if isinstance(value.get("markIds"), list) else [])
        if str(item).strip()
    ]
    label_ids = [
        str(item).strip()
        for item in (value.get("labelIds") if isinstance(value.get("labelIds"), list) else [])
        if str(item).strip()
    ]
    piece_ids = [
        str(item).strip()
        for item in (value.get("pieceIds") if isinstance(value.get("pieceIds"), list) else [])
        if str(item).strip()
    ]
    start = _step_answer(value.get("start"))
    return {
        "kind": kind,
        "parts": parts,
        "rows": rows,
        "start": (0 if kind == "number_line" and start is None else start),
        "marks": marks[:100],
        "labels": labels,
        "markIds": mark_ids[: len(marks)]
        or [f"mark-{index}" for index in range(1, len(marks) + 1)],
        "labelIds": label_ids[: len(labels)]
        or [f"label-{index}" for index in range(1, len(labels) + 1)],
        "pieceIds": piece_ids[: parts * rows]
        or [f"piece-{index}" for index in range(1, parts * rows + 1)],
    }


def _accepted_forms(step: dict[str, object], answer: object) -> list[str]:
    """The forms this step accepts, with the answer itself always among them.

    A step whose generated list somehow omits its own answer would mark a
    correct child wrong, so the answer is added rather than assumed present.
    Duplicates after normalising are collapsed: a list holding "0.5" twice
    teaches nobody anything and makes the stored payload bigger.
    """

    from nevo.steps.answers import normalise

    raw = step.get("accepted")
    candidates: list[str] = []
    if isinstance(raw, list):
        candidates.extend(str(item) for item in raw if isinstance(item, str | int | float))
    if answer is not None:
        candidates.append(str(answer))
    forms: dict[str, str] = {}
    for candidate in candidates:
        text = candidate.strip()
        if not text:
            continue
        forms.setdefault(normalise(text), text)
    return list(forms.values())[:40]


def _step_options(value: object) -> list[dict[str, object]]:
    """The choices a selection or drag step offers, in checkpoint shape."""

    if not isinstance(value, list):
        return []
    options: list[dict[str, object]] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        option_value = _step_answer(item.get("value"))
        label = str(item.get("label") or "").strip()
        if option_value is None or not label:
            continue
        options.append({"value": option_value, "label": label})
    return options


_PLACES = ("thousands", "hundreds", "tens", "ones", "tenths", "hundredths")


def _cells(value: object, width: int | None = None) -> list[str] | None:
    if not isinstance(value, list) or not value:
        return None
    cells = [str(item).strip() for item in value if isinstance(item, str | int | float)]
    if len(cells) != len(value) or (width is not None and len(cells) != width):
        return None
    return cells


def _asked(value: object, rows: int, columns: int) -> dict[str, int] | None:
    if not isinstance(value, dict):
        return None
    row, column = value.get("row"), value.get("column")
    if not isinstance(row, int) or not isinstance(column, int) or isinstance(row, bool):
        return None
    return {"row": row, "column": column} if 0 <= row < rows and 0 <= column < columns else None


def calculation_working(value: object, layout: object) -> dict[str, object] | None:
    """S78: a step's working as data, for its layout, or None.

    table: headers, rows and the asked cell. vertical: the operands stacked
    by place value, the operator and the place asked about. grid: the row and
    column headers, each cell and the asked cell. Anything that does not fit
    its layout is dropped, and the step keeps today's equation card.
    """

    if not isinstance(value, dict):
        return None
    if layout == "table":
        headers = _cells(value.get("headers"))
        raw_rows = value.get("rows")
        if headers is None or not isinstance(raw_rows, list) or not 1 <= len(raw_rows) <= 12:
            return None
        rows = [_cells(row, len(headers)) for row in raw_rows]
        if any(row is None for row in rows):
            return None
        asked = _asked(value.get("asked"), len(rows), len(headers))
        if asked is None:
            return None
        return {"kind": "table", "headers": headers, "rows": rows, "asked": asked}
    if layout == "vertical":
        operands = _cells(value.get("operands"))
        operator = str(value.get("operator") or "").strip()
        place = str(value.get("askedPlace") or "").strip()
        if operands is None or not 2 <= len(operands) <= 4 or operator not in {"+", "-", "−"}:
            return None
        if place not in _PLACES:
            return None
        return {"kind": "vertical", "operands": operands, "operator": operator, "askedPlace": place}
    if layout == "grid":
        row_headers = _cells(value.get("rowHeaders"))
        column_headers = _cells(value.get("columnHeaders"))
        raw_cells = value.get("cells")
        if row_headers is None or column_headers is None or not isinstance(raw_cells, list):
            return None
        if len(raw_cells) != len(row_headers):
            return None
        cells = [_cells(row, len(column_headers)) for row in raw_cells]
        if any(row is None for row in cells):
            return None
        asked = _asked(value.get("asked"), len(row_headers), len(column_headers))
        if asked is None:
            return None
        return {
            "kind": "grid",
            "rowHeaders": row_headers,
            "columnHeaders": column_headers,
            "cells": cells,
            "asked": asked,
        }
    return None


def _final_answer(value: object, last_step: dict[str, object], last_form: str = "") -> str:
    """What the whole calculation comes to, or "" when nobody said (S220).

    The model often leaves this out while every step is sound, and refusing
    the variant for it cost Lydia's lesson all five of its calculations on
    31 Dec. The last line of working is the answer when the learner types it
    as a number. A choice, a drag or a phrase may be a check on the result
    rather than the result, so those are not read as one. last_form is the
    last line's answer when it was in standard form and asked for in parts.
    """

    stated = "" if value is None or isinstance(value, bool) else str(written(value)).strip()
    if not stated and last_form:
        return last_form
    if stated or last_step["expectedInput"] != "numeric":
        return stated
    answer = str(last_step["answer"]).strip()
    return answer if re.fullmatch(r"[-\u2212]?\d[\d,]*(?:\.\d+)?", answer) else ""


def _validated_calculation_variant(
    variant: dict[str, object],
) -> tuple[dict[str, object] | None, str | None]:
    # Say which check refused it. "malformed" named a category and no cause,
    # so two rejected co-constructions in a live lesson told nobody which of
    # four things had gone wrong, and the only way to find out was to guess.
    steps = variant.get("steps")
    if not isinstance(steps, list):
        return None, "calculation_variant_too_few_steps"
    # First, since one step in standard form becomes two.
    steps, last_form = typeable_steps(steps)
    if len(steps) < 2:
        return None, "calculation_variant_too_few_steps"
    normalized_steps: list[dict[str, object]] = []
    for index, step in enumerate(steps, start=1):
        if not isinstance(step, dict):
            return None, "calculation_variant_malformed"
        prompt = str(step.get("prompt") or "").strip()
        expected_input = str(step.get("expectedInput") or "").strip()
        if not prompt:
            return None, "calculation_step_missing_prompt"
        if expected_input not in CALCULATION_INPUT_TYPES:
            # The single commonest way for this to fail: the model names a
            # gesture we do not have a renderer for.
            return None, "calculation_step_unknown_input_type"
        step_id = str(step.get("stepId") or f"step-{index}")
        hint = str(step.get("hint") or "").strip()
        step_answer = _step_answer(step.get("answer"))
        options = _step_options(step.get("options"))
        if step_answer is None:
            # A step that asks a child for something and does not say what the
            # something is cannot be marked, and a client has nothing to check
            # against. Better to reject the variant than ship a co-construction
            # that silently accepts anything.
            return None, "calculation_step_missing_answer"
        if expected_input in CHOICE_INPUT_TYPES and len(options) < 2:
            # Nothing to render. A selection step with no options is a prompt
            # with no way to answer it.
            return None, "calculation_step_missing_options"
        input_kind = str(step.get("input") or "").strip()
        if expected_input == "text" and not options:
            input_kind = "number"
        if input_kind not in {"tap", "choice", "number"}:
            input_kind = {
                "selection": "choice",
                "numeric": "number",
                "drag": "tap",
                "text": "choice",
            }[expected_input]
        raw_targets = step.get("targets")
        targets = (
            [item for item in raw_targets if isinstance(item, str | int | float | bool)]
            if isinstance(raw_targets, list)
            else [option["value"] for option in options]
        )
        tap_count = step.get("tapCount")
        if tap_count is not None and (
            not isinstance(tap_count, int) or isinstance(tap_count, bool) or tap_count < 1
        ):
            return None, "calculation_tap_count_not_whole_number"
        if input_kind == "tap" and tap_count is None:
            try:
                tap_count = int(str(step_answer).strip())
            except (TypeError, ValueError):
                return None, "calculation_tap_count_missing"
            if tap_count < 1 or str(tap_count) != str(step_answer).strip():
                return None, "calculation_tap_count_missing"
        raw_highlights = step.get("highlights")
        highlights = (
            [
                {
                    "target": str(item.get("target") or "").strip(),
                    "role": (
                        str(item.get("role"))
                        if item.get("role") in {"active", "source", "result"}
                        else "active"
                    ),
                }
                for item in raw_highlights
                if isinstance(item, dict) and str(item.get("target") or "").strip()
            ]
            if isinstance(raw_highlights, list)
            else [{"target": str(target), "role": "active"} for target in targets]
        )
        result_target_id = str(step.get("resultTargetId") or f"{step_id}-result").strip()
        if not any(
            highlight["target"] == result_target_id and highlight["role"] == "result"
            for highlight in highlights
        ):
            highlights.append({"target": result_target_id, "role": "result"})
        required_characters = [
            str(item)
            for item in (
                step.get("requiredCharacters")
                if isinstance(step.get("requiredCharacters"), list)
                else []
            )
            if len(str(item)) == 1 and not str(item).isspace()
        ]
        if not required_characters:
            required_characters = list(
                dict.fromkeys(
                    character
                    for character in str(step_answer)
                    if not character.isalnum() and not character.isspace()
                )
            )
        normalized_steps.append(
            {
                "stepId": step_id,
                "stepNumber": int(step.get("stepNumber") or index),
                "prompt": prompt,
                "expectedInput": expected_input,
                "hint": hint,
                "pendingParts": [
                    str(part).strip()
                    for part in step.get("parts", [])
                    if isinstance(part, str) and part.strip()
                ][:8]
                if isinstance(step.get("parts"), list)
                else [],
                "partsReviewStatus": "pending_review" if step.get("parts") else None,
                "answer": step_answer,
                "options": options,
                "unit": str(step.get("unit") or "").strip() or None,
                # S50: kept when the lesson named one we know; otherwise the
                # contract derives it.
                "layout": (
                    str(step.get("layout"))
                    if str(step.get("layout"))
                    in {"table", "vertical", "equation", "grid", "formula"}
                    else None
                ),
                "confirmationText": str(step.get("confirmationText") or "").strip(),
                "visualUpdate": str(step.get("visualUpdate") or "").strip(),
                "equationState": str(step.get("equationState") or "").strip(),
                # S78: the working the table, vertical and grid layouts draw.
                "working": calculation_working(step.get("working"), step.get("layout")),
                # S78: the line's note in a child's words, when the lesson gave one.
                "note": (str(step.get("note") or "").strip()[:160] or None),
                "narrationAudio": _placeholder_step_narration(
                    step_id=step_id,
                    prompt=prompt,
                    hint=hint,
                ),
                "input": input_kind,
                "targets": targets,
                "tapCount": tap_count,
                "assembles": str(step.get("assembles") or step.get("equationState") or "").strip(),
                "requiredCharacters": required_characters,
                "equationTokens": [
                    {
                        "id": result_target_id,
                        "text": str(step_answer),
                        "hiddenUntilAccepted": True,
                    }
                ],
                "resultTargetId": result_target_id,
                "highlights": highlights,
                # Every form that counts as correct for this step, generated
                # from this lesson at upload. One half, 0.5 and 50 percent are
                # all here; so are x+1 and 1+x. Nothing is judged at runtime
                # beyond matching against this list, which is why it works for
                # every subject. SCRUM-185.
                "accepted": _accepted_forms(step, step_answer),
            }
        )
    scaffold = _calculation_scaffold(variant.get("scaffold") or variant.get("manipulative"))
    manipulative = _manipulative(variant.get("manipulative"))
    if any(step["expectedInput"] == "drag" for step in normalized_steps) and scaffold is None:
        # A drag step with nothing to drag cannot be rendered, which is why
        # drag was being refused on generated content altogether.
        return None, "calculation_variant_missing_manipulative"
    if scaffold is not None:
        for step in normalized_steps:
            for index, mark in enumerate(scaffold["marks"]):
                if str(mark).strip().casefold() != str(step["answer"]).strip().casefold():
                    continue
                target = scaffold["markIds"][index]
                if not any(
                    highlight["target"] == target and highlight["role"] == "result"
                    for highlight in step["highlights"]
                ):
                    step["highlights"].append({"target": target, "role": "result"})
    answer = _final_answer(variant.get("answer"), normalized_steps[-1], last_form)
    if not answer:
        # The contract carries an answer so a client never has to infer one
        # from the last step. Accepting a variant without it would put the
        # field on the wire and leave it permanently empty, which is worse
        # than not having it.
        return None, "calculation_variant_missing_answer"
    return {
        "type": "co_construction",
        "fullEquation": str(variant.get("fullEquation") or "").strip(),
        "expression": str(variant.get("expression") or variant.get("fullEquation") or "").strip(),
        "scaffold": scaffold,
        "manipulative": manipulative,
        "answer": answer,
        "steps": normalized_steps,
        "completionStatement": str(variant.get("completionStatement") or "").strip(),
    }, None


def _modalities(value: object) -> tuple[ContentModality, ...]:
    if not isinstance(value, list):
        return (ContentModality.TEXT, ContentModality.AUDIO)
    parsed: list[ContentModality] = []
    for item in value:
        try:
            parsed.append(ContentModality(str(item)))
        except ValueError:
            continue
    return tuple(parsed) or (ContentModality.TEXT, ContentModality.AUDIO)


def _content_type(value: str) -> LessonContentType:
    try:
        return LessonContentType(value)
    except ValueError:
        return LessonContentType.EXPLANATORY_TEXT


def _infer_content_type(text: str) -> LessonContentType:
    lowered = text.casefold()
    lead = re.sub(r"^\[page \d+\]\s*", "", lowered.strip())[:300]
    if len(text) <= 900 and (
        re.match(r"^(?:practice question|question \d+|solve\b|calculate\b|compute\b)", lead)
        or re.search(r"\b\d+\s*[+×÷*/=-]\s*\d+\b", lead)
    ):
        return LessonContentType.PRACTICE_QUESTION
    if "example" in lowered:
        return LessonContentType.WORKED_EXAMPLE
    if lowered.startswith(("define", "definition")):
        return LessonContentType.DEFINITION
    if "summary" in lowered:
        return LessonContentType.SUMMARY
    return LessonContentType.EXPLANATORY_TEXT


def _fallback_modalities(
    content_type: LessonContentType,
    text: str,
) -> tuple[ContentModality, ...]:
    if any(word in text.casefold() for word in ("diagram", "chart", "graph")):
        return (ContentModality.TEXT, ContentModality.VISUAL)
    return (ContentModality.TEXT, ContentModality.AUDIO)


def _fallback_title(text: str, sequence_order: int) -> str:
    del sequence_order
    lines = [
        line.strip()
        for line in text.splitlines()
        if line.strip() and not re.fullmatch(r"\[Page \d+\]", line.strip())
    ]
    for line in lines[:12]:
        if len(line) <= 60 and len(line.split()) <= 9 and not line.endswith((".", "?", "!")):
            return line
    first = lines[0] if lines else "Teacher review required"
    sentence = re.split(r"(?<=[.!?])\s+", first, maxsplit=1)[0]
    return sentence[:80].rsplit(" ", 1)[0] if len(sentence) > 80 else sentence


def _audio_variant(value: object, body: str) -> dict[str, object] | None:
    if isinstance(value, dict):
        script = str(value.get("script") or body[:700]).strip()
        return {
            "script": script,
            "audioUrl": str(value.get("audioUrl") or ""),
            "durationMs": _duration_ms(value.get("durationMs")),
            "provider": str(value.get("provider") or "tts_provider_tbd"),
        }
    return _placeholder_audio_variant(body)


def _text_variant(value: object, body: str, *, authored_by: str = "person") -> dict[str, object]:
    """The text modality. Its body is the segment's body, always.

    These were two independently settable strings. The model could return a
    text_variant.body of its own and it would win, and then the teacher's
    review screen - which reads text_variant.body - and the student player -
    which reads segment.body - would be showing different words. A teacher
    would have approved text no child ever saw, and the approval gate would
    have been guarding the wrong string.

    It has never happened, because nothing asks the model for a separate one,
    so every segment in the library has the two identical. That is luck rather
    than a guarantee, and one prompt change away from not being true. So the
    override is refused here: there is one text, and text_variant.body is a
    view onto it for clients that read the variant.

    keyPoints are highlights that sit beside the body, not a shorter retelling
    of it - so a point that simply restates the whole body is dropped rather
    than shown twice.
    """

    source = value if isinstance(value, dict) else {}
    body = body.strip()
    points = []
    for point in _string_list(source.get("keyPoints")):
        stripped = point.strip()
        if stripped and stripped.casefold() != body.casefold():
            points.append(stripped)
    key_terms = []
    raw_terms = source.get("keyTerms")
    if isinstance(raw_terms, list):
        for raw in raw_terms:
            if not isinstance(raw, dict):
                continue
            term = str(raw.get("term") or "").strip()
            definition = str(raw.get("definition") or "").strip()
            if term and definition:
                key_terms.append(
                    {
                        "term": term[:120],
                        "definition": definition[:500],
                        "authoredBy": authored_by,
                    }
                )

    equations = []
    raw_equations = source.get("equationCallouts")
    if isinstance(raw_equations, list):
        for raw in raw_equations:
            if not isinstance(raw, dict):
                continue
            equation = str(raw.get("equation") or "").strip()
            if not equation:
                continue
            label = str(raw.get("label") or "").strip() or None
            equations.append(
                {
                    "equation": equation[:500],
                    "label": label[:160] if label else None,
                    "authoredBy": authored_by,
                }
            )

    return {
        "body": body,
        "keyPoints": points[:6],
        "keyTerms": key_terms[:12],
        "equationCallouts": equations[:8],
        "authoredBy": authored_by,
        "keyPointAuthorship": ["nevo" for _ in points[:6]],
    }


def _interactive_variant(
    value: object, body: str, *, title: str | None = None
) -> dict[str, object] | None:
    if not isinstance(value, dict):
        return _source_activity(body, title=title)
    raw_steps = value.get("steps")
    steps: list[dict[str, str]] = []
    if isinstance(raw_steps, list):
        for position, raw in enumerate(raw_steps, start=1):
            if isinstance(raw, dict):
                instruction = str(
                    raw.get("instruction") or raw.get("text") or raw.get("description") or ""
                ).strip()
                step_id = str(raw.get("id") or f"step-{position}")
            elif isinstance(raw, str):
                instruction = str(raw).strip()
                step_id = f"step-{position}"
            else:
                continue
            if instruction:
                steps.append({"id": step_id[:120], "instruction": instruction[:500]})
    if not steps:
        return _source_activity(body, title=title)
    return activity_for_delivery(
        {
            "type": "activity",
            "title": str(value.get("title") or "Try this activity")[:160],
            "introduction": _optional_string(value.get("introduction")),
            "materials": [str(item)[:120] for item in value.get("materials", [])]
            if isinstance(value.get("materials"), list)
            else [],
            "steps": steps[:12],
            **_activity_observations(value),
        },
        body,
    )


def _source_activity(body: str, *, title: str | None = None) -> dict[str, object] | None:
    """Recover explicit source instructions, never invent an experiment.

    Explanatory prose and question-only payloads are not activities. Preserve
    source context and observations separately from actionable steps, when
    the source already contains at least two clear procedural instructions.
    """
    from nevo.content_parsing.chunks import sentence_units

    sentences = [part.strip() for part in sentence_units(body) if part.strip()]
    imperative = re.compile(
        r"^(?:\d+[.)]\s*)?(?:take|place|rinse|add|boil|spread|measure|record|"
        r"observe|mix|pour|cut|draw|label|compare|repeat|collect|stir)\b",
        re.IGNORECASE,
    )
    actions = [index for index, sentence in enumerate(sentences) if imperative.match(sentence)]
    if len(actions) < 2:
        return None
    # Refuse rather than truncate a source instruction or a safety warning.
    if len(sentences) > 12 or any(len(sentence) > 500 for sentence in sentences):
        return None
    warnings = [sentence for sentence in sentences if re.match(r"^safety\s*:", sentence, re.I)]
    introduction = " ".join(
        sentence
        for index, sentence in enumerate(sentences)
        if index < actions[-1] and index not in actions and sentence not in warnings
    )
    outcome = " ".join(
        sentence
        for index, sentence in enumerate(sentences)
        if index > actions[-1] and sentence not in warnings
    )
    if len(outcome) > 500:
        return None
    instructions = [sentences[index] for index in actions]
    if warnings:
        instructions[0] = " ".join([*warnings, instructions[0]])
        if len(instructions[0]) > 500:
            return None
    return {
        "type": "activity",
        "title": (title or introduction or instructions[0])[:160],
        "introduction": introduction or None,
        "materials": [],
        "steps": [
            {"id": f"source-step-{index}", "instruction": sentence}
            for index, sentence in enumerate(instructions, start=1)
        ],
        **({"outcome": outcome} if outcome else {}),
    }


def _placeholder_audio_variant(body: str) -> dict[str, object]:
    return {
        "script": body[:700].strip(),
        "audioUrl": "",
        "durationMs": None,
        "provider": "tts_provider_tbd",
    }


def _placeholder_step_narration(
    *,
    step_id: str,
    prompt: str,
    hint: str,
) -> dict[str, object]:
    script = f"{prompt} {hint}".strip()
    return {
        "stepId": step_id,
        "script": script,
        "audioUrl": "",
        "durationMs": None,
        "provider": "tts_provider_tbd",
    }


def _dict_or_none(value: object) -> dict[str, object] | None:
    return value if isinstance(value, dict) else None


def _dict_list(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


#: Long enough to be a title, short enough to sit in a list without wrapping.
MAX_TITLE_CHARS = 120


def _lesson_title(value: object) -> str | None:
    """The lesson's own name, if the parser gave one worth using.

    A title has to survive a teacher's library list, so a sentence the model
    wrote about the lesson is no better than the filename it replaces.
    """

    title = _optional_string(value)
    if title is None:
        return None
    title = " ".join(title.split())
    if not title or len(title) > MAX_TITLE_CHARS:
        return None
    return title


def _review_reasons(value: object) -> list[str]:
    """Keep the reasons the console has copy for, and no others.

    The model is asked to flag segments for review and answers in its own
    words - a whole sentence about practice questions needing audio, say. The
    column takes it, because it is JSON; the response model does not, because
    it is an enum, so the sentence made the lesson unreadable and every read
    of it a 500. A reason the console cannot render is not a reason it can
    show anyone, so an unrecognised one becomes the fact that the model wanted
    a human to look, which is the part that matters.
    """

    known = {reason.value for reason in SegmentReviewReason}
    reasons: list[str] = []
    for reason in _string_list(value):
        reasons.append(
            reason if reason in known else SegmentReviewReason.MODEL_FLAGGED_FOR_REVIEW.value
        )
    return list(dict.fromkeys(reasons))


#: Page markers look like "[Page 12]" and are written by the PDF reader.
_PAGE_MARKER = re.compile(r"\[Page (\d+)\]")


def _source_page_total(source: str) -> int | None:
    """How many pages the source had, from the markers already in it.

    The extractor writes "[Page N]" into the text, so the highest marker is
    the page count and nothing new has to be stored or passed down. Pasted
    text has no markers and honestly has no page count, so that answers null
    rather than one. T11.
    """
    pages = [int(value) for value in _PAGE_MARKER.findall(source or "")]
    return max(pages) if pages else None


def _pages_per_chunk(source: str, chunks: list[str]) -> list[list[int]]:
    """Which pages of the file each chunk covers, including the one it continues.

    Reading the markers inside a chunk is not enough. A page longer than one
    chunk is split across several, and only the first of those carries its
    marker: a two-page source with one long page produced eight chunks, of
    which six reported no page at all. Lydia asked (10 November) whether the
    page numbers beside a held-back part are always set, and that was the
    honest answer - no.

    So each chunk also inherits the last page opened at or before it starts.
    The chunks concatenate to the source, so the offsets are exact rather
    than a search for matching text.
    """

    opened: list[tuple[int, int]] = [
        (match.start(), int(match.group(1))) for match in _PAGE_MARKER.finditer(source)
    ]
    per_chunk: list[list[int]] = []
    offset = 0
    for chunk in chunks:
        inside = [int(value) for value in _PAGE_MARKER.findall(chunk)]
        carried = [page for start, page in opened if start < offset]
        pages = sorted({*inside, *carried[-1:]})
        per_chunk.append(pages)
        offset += len(chunk)
    return per_chunk


def _drop_undeliverable_checks(
    segments: list[ParsedLessonSegment],
    assessment: list[dict[str, object]],
    dropped: list[str],
) -> tuple[list[ParsedLessonSegment], list[dict[str, object]]]:
    """Remove checks the student app cannot ask, recording which went.

    Returns the segments and the end-of-lesson questions with the
    undeliverable ones taken out. The prompts are collected into ``dropped``
    so the teacher can be told what is missing and why.
    """

    def label(question: dict[str, object]) -> str:
        written = " ".join(str(question.get("prompt") or "").split())[:160]
        return written or str(question.get("id") or "an unnamed question")

    kept_segments = []
    for segment in segments:
        checks = list(segment.comprehension_checkpoints or ())
        usable = [question for question in checks if app_can_deliver(question)]
        if len(usable) != len(checks):
            dropped.extend(label(q) for q in checks if not app_can_deliver(q))
            segment = replace(segment, comprehension_checkpoints=tuple(usable))
        kept_segments.append(segment)

    usable_assessment = [question for question in assessment if app_can_deliver(question)]
    if len(usable_assessment) != len(assessment):
        dropped.extend(label(q) for q in assessment if not app_can_deliver(q))

    return kept_segments, usable_assessment


def _labels(value: object) -> list[str]:
    """Scaffold labels as words, dropping anything with no words in it.

    The model writes a label as a string or as an object carrying its text
    and position. Stringifying the object put a Python dict in front of a
    child in Speed segment 4, so the text is taken out of it here.
    """
    from nevo.api.lesson_contracts import label_text

    if not isinstance(value, list):
        return []
    return [written for written in (label_text(item) for item in value) if written][:100]


def _string_list(value: object) -> Iterable[str]:
    if not isinstance(value, list):
        return ()
    return (str(item) for item in value if str(item).strip())


def _optional_string(value: object) -> str | None:
    if value is None:
        return None
    stripped = str(value).strip()
    return stripped or None


def _confirmation_summary(segments: list[ParsedLessonSegment]) -> str:
    return (
        f"Parsed {len(segments)} lesson segment"
        f"{'' if len(segments) == 1 else 's'} for teacher review."
    )


def _lesson_description(segments: list[ParsedLessonSegment]) -> str | None:
    """A short learner-facing preview when an older prompt omitted one."""
    for segment in segments:
        body = " ".join(segment.body.split())
        if not body:
            continue
        if len(body) <= 240:
            return body
        clipped = body[:237].rsplit(" ", 1)[0]
        return f"{clipped}..."
    return None
