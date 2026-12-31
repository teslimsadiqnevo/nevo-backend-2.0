from dataclasses import replace
from uuid import uuid4

import pytest

from nevo.content_parsing.service import ContentParsingService
from nevo.domain.ai_gateway.entities import AiGenerationResult
from nevo.domain.ai_gateway.vocabulary import AiProviderName
from nevo.domain.content_parsing.entities import ContentParseRequest, ParsedLesson
from nevo.domain.intelligence.vocabulary import (
    ContentModality,
    ContentParseStatus,
    LessonContentType,
    LessonSourceType,
)


class FakeGateway:
    def __init__(self, text: str) -> None:
        self.text = text
        self.requests = []

    async def generate(self, request):
        self.requests.append(request)
        return AiGenerationResult(
            text=self.text,
            provider=AiProviderName.CLAUDE,
            model="claude-haiku-4-5",
            prompt_name=request.prompt_name,
            prompt_version=1,
            fallback_used=False,
            compliance_retries=0,
            call_id=uuid4(),
        )


class FakeRepository:
    def __init__(self) -> None:
        self.parsed: ParsedLesson | None = None

    async def store(
        self,
        *,
        request,
        parsed,
        requested_by_user_id,
        existing_lesson_id=None,
        parse_run_id=None,
    ):
        self.parsed = parsed
        return type(
            "Stored",
            (),
            {
                "lesson_id": uuid4(),
                "parse_run_id": uuid4(),
                "status": ContentParseStatus.COMPLETED_WITH_REVIEW
                if parsed.review_notes or any(segment.needs_review for segment in parsed.segments)
                else ContentParseStatus.COMPLETED,
                "title": parsed.title,
                "segment_count": len(parsed.segments),
                "review_segment_count": sum(
                    1 for segment in parsed.segments if segment.needs_review
                ),
                "confirmation_summary": parsed.confirmation_summary,
                "review_notes": parsed.review_notes,
                "segments": parsed.segments,
            },
        )()


class FakeAudioGeneration:
    configured = True

    def __init__(self) -> None:
        self.scripts: list[str] = []

    async def generate(self, script: str) -> dict[str, object]:
        self.scripts.append(script)
        return {
            "script": script,
            "audioUrl": f"https://audio.example/{len(self.scripts)}.mp3",
            "storagePath": f"audio/{len(self.scripts)}.mp3",
            "durationMs": 0,
            "provider": "yarngpt",
            "voice": "Idera",
            "format": "mp3",
            "requiresAuthentication": False,
        }


@pytest.mark.asyncio
async def test_parses_ai_segments_and_normalizes_calculation_variant() -> None:
    repository = FakeRepository()
    gateway = FakeGateway(
        """
        {
          "segments": [
            {
              "segment_key": "calc-1",
              "content_type": "calculation",
              "sequence_order": 1,
              "title": "Add fractions",
              "body": "1/2 + 1/4",
              "availableModalities": ["text", "audio"],
              "calculation_variant": {
                "fullEquation": "1/2 + 1/4",
                "answer": "3/4",
                "steps": [
                  {
                    "stepId": "s1",
                    "prompt": "What common denominator can we use?",
                    "expectedInput": "numeric",
                    "answer": 4,
                    "hint": "Look for a shared multiple.",
                    "confirmationText": "Yes, fourths work.",
                    "visualUpdate": "Highlight denominators.",
                    "equationState": "1/2 + 1/4"
                  },
                  {
                    "stepId": "s2",
                    "prompt": "What is one half in fourths?",
                    "expectedInput": "numeric",
                    "answer": "2/4",
                    "hint": "Two fourths equal one half.",
                    "confirmationText": "Correct.",
                    "visualUpdate": "Show two shaded fourths.",
                    "equationState": "2/4 + 1/4"
                  }
                ],
                "completionStatement": "Three fourths."
              }
            }
          ]
        }
        """
    )
    service = ContentParsingService(repository=repository, ai_gateway=gateway)

    result = await service.parse(
        request=ContentParseRequest(
            title="Fractions",
            source_type=LessonSourceType.TEXT,
            source_text="Add 1/2 and 1/4.",
        ),
        requested_by_user_id=uuid4(),
    )

    # Step narration is optional media: made later by the deferred-media
    # worker and reviewed (8564f5d, 23 October), so the core lesson is
    # reviewable now and says what it is waiting for.
    assert result.status is ContentParseStatus.COMPLETED_WITH_REVIEW
    segment = repository.parsed.segments[0]  # type: ignore[union-attr]
    assert segment.review_reasons == ("optional_media_pending_review",)
    assert segment.content_type is LessonContentType.CALCULATION
    assert segment.available_modalities == (ContentModality.INTERACTIVE,)
    assert segment.calculation_variant is not None
    assert segment.calculation_variant["steps"][0]["narrationAudio"] is None
    source = repository.parsed.optional_media_sources[0]  # type: ignore[union-attr]
    narration = source.calculation_variant["steps"][0]["narrationAudio"]
    assert narration["provider"] == "tts_provider_tbd"


@pytest.mark.asyncio
async def test_segment_audio_is_left_to_the_media_worker() -> None:
    """Audio used to be made inside the parse; since 23 October (8564f5d) the
    parse hands it to the deferred-media worker and does not wait for it."""
    repository = FakeRepository()
    audio = FakeAudioGeneration()
    service = ContentParsingService(
        repository=repository,
        ai_gateway=FakeGateway(
            """
            {"segments": [{
              "segment_key": "audio-1",
              "content_type": "explanatory_text",
              "body": "Equivalent fractions have the same value.",
              "availableModalities": ["text", "audio"]
            }]}
            """
        ),
        audio_generation=audio,  # type: ignore[arg-type]
    )

    await service.parse(
        request=ContentParseRequest(
            title="Fractions",
            source_type=LessonSourceType.TEXT,
            source_text="Equivalent fractions have the same value.",
        ),
        requested_by_user_id=uuid4(),
    )

    segment = repository.parsed.segments[0]  # type: ignore[union-attr]
    assert audio.scripts == []
    assert segment.audio_variant is None
    assert ContentModality.AUDIO not in segment.available_modalities
    assert "optional_media_pending_review" in segment.review_reasons
    source = repository.parsed.optional_media_sources[0]  # type: ignore[union-attr]
    assert ContentModality.AUDIO in source.available_modalities


@pytest.mark.asyncio
async def test_falls_back_to_reviewable_segments_when_ai_json_is_invalid() -> None:
    repository = FakeRepository()
    service = ContentParsingService(
        repository=repository,
        ai_gateway=FakeGateway("not-json"),
    )

    result = await service.parse(
        request=ContentParseRequest(
            title="Photosynthesis",
            source_type=LessonSourceType.TEXT,
            source_text="Plants use sunlight.\n\nSummary: energy is stored.",
        ),
        requested_by_user_id=uuid4(),
    )

    assert result.status is ContentParseStatus.COMPLETED_WITH_REVIEW
    assert result.segment_count == 2
    assert result.review_segment_count == 2
    assert result.review_notes[0]["code"] == "ai_parse_fallback"
    assert repository.parsed.segments[0].available_modalities[0] is ContentModality.TEXT  # type: ignore[union-attr]


@pytest.mark.asyncio
async def test_visual_modality_is_removed_when_generated_image_is_missing() -> None:
    repository = FakeRepository()
    service = ContentParsingService(
        repository=repository,
        ai_gateway=FakeGateway(
            """
            {
              "segments": [
                {
                  "segment_key": "visual-1",
                  "content_type": "explanatory_text",
                  "body": "A numerator shows selected equal parts.",
                  "availableModalities": ["text", "visual", "audio"],
                  "visual_variant": {
                    "type": "ai_generated_image",
                    "prompt": "Equal parts diagram",
                    "provider": "image-provider",
                    "generatedAt": "2026-08-22T10:00:00Z"
                  }
                }
              ]
            }
            """
        ),
    )

    result = await service.parse(
        request=ContentParseRequest(
            title="Fractions",
            source_type=LessonSourceType.TEXT,
            source_text="A numerator shows selected equal parts.",
        ),
        requested_by_user_id=uuid4(),
    )

    segment = repository.parsed.segments[0]  # type: ignore[union-attr]
    assert result.status is ContentParseStatus.COMPLETED_WITH_REVIEW
    assert ContentModality.VISUAL not in segment.available_modalities
    assert segment.visual_variant is None
    # Not lost: deferred to the media worker, and the lesson says so.
    assert "optional_media_pending_review" in segment.review_reasons
    source = repository.parsed.optional_media_sources[0]  # type: ignore[union-attr]
    assert ContentModality.VISUAL in source.available_modalities


def test_a_cut_off_answer_is_told_apart_from_a_badly_written_one() -> None:
    """More room and a better prompt are different fixes.

    This was guessed by counting braces across the whole response, and got it
    wrong on the live case: the parser reads a slice from the first brace to
    the LAST one, so an answer cut off mid-object is trimmed to something
    balanced and the guess described text the parser never saw. It reported
    "not truncated" on a response that ended at character 24,537.
    """
    from nevo.content_parsing.service import _response_forensics

    class Result:
        def __init__(self, text: str, stop_reason: str | None, tokens: int = 0) -> None:
            self.text = text
            self.stop_reason = stop_reason
            self.output_tokens = tokens

    cut_off = _response_forensics(Result('{"segments": [{"title": "A"', "max_tokens", 9004))
    assert cut_off["truncated"] is True
    assert cut_off["stopReason"] == "max_tokens"
    assert cut_off["outputTokens"] == 9004

    # The shape that defeated brace-counting: balanced text, still cut off.
    balanced = _response_forensics(Result('{"segments": [{"title": "A"}', "max_tokens"))
    assert balanced["truncated"] is True

    finished = _response_forensics(Result('{"segments": []}', "end_turn"))
    assert finished["truncated"] is False
    assert finished["responseChars"] == len('{"segments": []}')

    # The tail is what the parser actually tried to read, so a cut-off answer
    # shows where it stopped rather than being described second-hand.
    assert finished["responseTail"].endswith("]}")

    blank = _response_forensics(None)
    assert blank["truncated"] is False
    assert "responseTail" not in blank


def test_the_parse_asks_for_enough_room_to_answer() -> None:
    """At 4,096 the model ran out mid-object and every lesson silently fell
    back to deterministic text."""
    from nevo.content_parsing.service import PARSE_OUTPUT_TOKENS

    assert PARSE_OUTPUT_TOKENS >= 16_000


def test_a_lesson_parse_asks_for_the_time_it_needs() -> None:
    """Raising the token budget without the timeout only moved the failure:
    the model was still writing when the shared 20s ceiling cut it off."""
    from nevo.content_parsing.service import PARSE_TIMEOUT_SECONDS

    assert PARSE_TIMEOUT_SECONDS >= 120


async def test_media_generation_runs_a_few_at_a_time_not_all_at_once() -> None:
    """Unbounded lost media to provider rate limits; sequential was slow."""
    import asyncio

    from nevo.content_parsing.service import VISUAL_CONCURRENCY, _in_parallel

    in_flight = 0
    peak = 0

    async def step(segment):  # type: ignore[no-untyped-def]
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        await asyncio.sleep(0.01)
        in_flight -= 1
        return segment

    segments = [object() for _ in range(8)]

    result = await _in_parallel(step, segments, limit=VISUAL_CONCURRENCY)  # type: ignore[arg-type]

    assert len(result) == 8
    assert peak <= VISUAL_CONCURRENCY
    assert VISUAL_CONCURRENCY > 1


def test_a_lost_picture_says_why() -> None:
    """ "visual_generation_failed" on its own told nobody anything, which is
    how every image in a lesson went missing for two days. Pictures are made
    by the deferred-media worker now, so the reason goes on its job."""
    from nevo.content_parsing.deferred_media import visual_failure
    from nevo.visuals import VisualGenerationError

    failure, result = visual_failure(
        VisualGenerationError("Image generation exceeded its time budget")
    )

    assert failure == "generation_unavailable"
    assert "time budget" in str(result["reason"])
    assert visual_failure(VisualGenerationError("It failed educational review"))[0] == (
        "educational_review_failed"
    )


def test_the_image_budget_is_not_the_thing_that_fails_a_lesson() -> None:
    """210 seconds was under what a high-quality image plus its review takes."""
    from nevo.visuals.config import VisualGenerationSettings

    assert VisualGenerationSettings().budget_seconds >= 600


def test_a_calculation_without_an_answer_is_refused() -> None:
    """The contract carries an answer so no client has to infer one. Since S220
    the server reads it from a last step typed as a number; with any other
    last step, a variant without it would leave the field permanently empty."""
    from nevo.content_parsing.service import _validated_calculation_variant

    steps = [
        {"prompt": "What is 3 x 4?", "expectedInput": "numeric", "answer": 12},
        {
            "prompt": "Now add 5.",
            "expectedInput": "selection",
            "answer": 17,
            "options": [{"value": 17, "label": "17"}, {"value": 19, "label": "19"}],
        },
    ]

    without, reason = _validated_calculation_variant(
        {"fullEquation": "3 x 4 + 5", "steps": steps, "completionStatement": "Done."}
    )
    assert without is None
    assert reason == "calculation_variant_missing_answer"

    with_answer, reason = _validated_calculation_variant(
        {
            "fullEquation": "3 x 4 + 5",
            "answer": "17",
            "steps": steps,
            "completionStatement": "Done.",
        }
    )
    assert reason is None
    assert with_answer is not None
    assert with_answer["answer"] == "17"


def test_every_review_reason_the_parser_emits_is_one_the_console_knows() -> None:
    """The enum exists so a console can render copy per reason rather than
    printing the raw token. Two calculation reasons were outside it."""
    import re
    from pathlib import Path

    from nevo.domain.intelligence.vocabulary import SegmentReviewReason

    source = Path("src/nevo/content_parsing/service.py").read_text()
    emitted = set(re.findall(r'"(calculation_variant_[a-z_]+)"', source))

    assert emitted
    assert emitted <= {item.value for item in SegmentReviewReason}


@pytest.mark.asyncio
async def test_a_fallback_note_carries_what_the_provider_said() -> None:
    """The note is the only record of why a lesson degraded.

    Three parses failed three different ways in three days and the notes could
    not tell them apart, because the one diagnostic on them was a guess made by
    counting brackets. What the provider says about its own answer goes on the
    note now.
    """

    class CutOffGateway(FakeGateway):
        async def generate(self, request):
            result = await super().generate(request)
            return replace(result, stop_reason="max_tokens", output_tokens=9004)

    repository = FakeRepository()
    service = ContentParsingService(
        repository=repository,
        ai_gateway=CutOffGateway('{"segments": [{"title": "Simple Interest"'),
    )

    result = await service.parse(
        request=ContentParseRequest(
            title="Simple Interest",
            source_type=LessonSourceType.WORD,
            source_text="Interest is what a bank pays you.\n\nSummary: it adds up.",
        ),
        requested_by_user_id=uuid4(),
    )

    note = result.review_notes[0]
    assert note["code"] == "ai_parse_fallback"
    assert note["stopReason"] == "max_tokens"
    assert note["truncated"] is True
    assert note["outputTokens"] == 9004
    assert note["responseChars"] == len('{"segments": [{"title": "Simple Interest"')
    assert note["responseTail"].endswith('"Simple Interest"')
