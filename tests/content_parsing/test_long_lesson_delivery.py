import asyncio
import json
from uuid import uuid4

import pytest

from nevo.api.lesson_contracts import EquationCallout
from nevo.api.response_models import LessonSegmentResponse
from nevo.content_parsing.service import (
    MAX_CHUNK_CHARS,
    ContentParsingService,
    _segment_from_payload,
)
from nevo.domain.content_parsing.entities import ContentParseRequest
from nevo.domain.intelligence.vocabulary import LessonSourceType

from .test_service import FakeGateway, FakeRepository


def test_invalid_image_proposal_and_authorship_alias_do_not_break_read():
    response = LessonSegmentResponse(
        id=uuid4(),
        segmentKey="notation",
        sequenceOrder=1,
        contentType="explanatory_text",
        title="Notation",
        body="Z describes a system.",
        availableModalities=["text"],
        comprehensionCheckpoints=[],
        visualVariant={"kind": "conceptual_diagram"},
        textVariant={
            "body": "Z describes a system.",
            "equationCallouts": [{"equation": "x = y", "authoredBy": "person-authored"}],
        },
    )
    assert response.visual_variant is None
    assert response.text_variant.equation_callouts[0].authored_by == "person"
    assert EquationCallout(equation="x = y", authoredBy="nevo-authored").authored_by == "nevo"
    segment = _segment_from_payload(
        {
            "body": "Notation",
            "text_variant": {
                "equationCallouts": [{"equation": "x = y", "authoredBy": "person-authored"}]
            },
        },
        sequence_order=1,
    )
    # Generated aids use server-owned provenance, not an author string from the model.
    assert segment.text_variant["equationCallouts"][0]["authoredBy"] == "nevo"


@pytest.mark.asyncio
async def test_passes_overlap_with_context_and_wrapups_are_only_at_the_end():
    class Gateway(FakeGateway):
        active = 0
        peak = 0

        async def generate(self, request):
            self.active += 1
            self.peak = max(self.peak, self.active)
            await asyncio.sleep(0.01)
            index = request.variables["chunk_number"]
            self.text = json.dumps(
                {
                    "segments": [
                        {
                            "segment_key": "topic",
                            "title": f"Topic {index}",
                            "body": f"Distinct teaching content {index}",
                            "availableModalities": ["text"],
                        },
                        {
                            "segment_key": "closing",
                            "title": "Lesson Recap",
                            "body": f"Closing observation {index}",
                            "availableModalities": ["text"],
                        },
                    ]
                }
            )
            result = await super().generate(request)
            self.active -= 1
            return result

    gateway = Gateway("")
    repository = FakeRepository()
    await ContentParsingService(repository=repository, ai_gateway=gateway).parse(
        request=ContentParseRequest(
            title="Long guide",
            source_type=LessonSourceType.TEXT,
            source_text="Some source material. " * 1000,
        ),
        requested_by_user_id=uuid4(),
    )
    # Bounded, but no longer two at a time: 16 Dec, a lesson waited on that.
    from nevo.content_parsing.service import PARALLEL_PARTS

    assert gateway.peak == PARALLEL_PARTS
    # Parts of about 2,000 characters, so each is written in under a minute.
    from nevo.content_parsing.service import PART_CHARS

    parts = int(gateway.requests[0].variables["chunk_count"])
    assert parts >= len("Some source material. " * 1000) // PART_CHARS
    assert len(gateway.requests) > 2
    # The budget is for what the model writes back, about two tokens per
    # character of CURRENT SOURCE. Neighbour context is orientation, never
    # rewritten (_pass_source says so to the model), so it is not counted.
    assert all(
        len(_current(request.variables["source_text"])) <= MAX_CHUNK_CHARS
        for request in gateway.requests
    )
    assert "PREVIOUS CONTEXT ONLY" in gateway.requests[1].variables["source_text"]
    parsed = repository.parsed
    assert all(segment.title != "Lesson Recap" for segment in parsed.segments)
    assert "Closing observation 1" in parsed.recap
    assert len({segment.segment_key for segment in parsed.segments}) == len(parsed.segments)


def _current(prompt: str) -> str:
    if "CURRENT SOURCE:\n" not in prompt:
        return prompt
    return prompt.split("CURRENT SOURCE:\n", 1)[1].split("\nNEXT CONTEXT ONLY:", 1)[0]


@pytest.mark.asyncio
async def test_depth_starts_as_each_part_lands_and_runs_once_per_section():
    """16 Dec: depth waited for the slowest part, then took another minute."""

    events: list[str] = []
    long_body = "Plants make food from light, water and air in their leaves. " * 6

    class Gateway(FakeGateway):
        async def generate(self, request):
            index = int(request.variables["chunk_number"])
            if index == 2:
                await asyncio.sleep(0.05)  # the slow part
            self.text = json.dumps(
                {
                    "segments": [
                        {
                            "segment_key": "topic",
                            "title": f"Topic {index}",
                            "body": f"{long_body} Part {index}.",
                            "availableModalities": ["text"],
                        }
                    ]
                }
            )
            events.append(f"part {index} written")
            return await super().generate(request)

    class Depth:
        configured = True

        def __init__(self):
            self.calls: list[str] = []

        def worth_rewriting(self, body):
            return True

        async def generate(self, *, title, **_):
            self.calls.append(title)
            events.append(f"depth {title}")
            raise RuntimeError("not needed for this test")

    depth = Depth()
    service = ContentParsingService(
        repository=FakeRepository(), ai_gateway=Gateway(""), depth_variants=depth
    )
    from nevo.content_parsing import service as parsing

    original = parsing.DepthVariantError
    parsing.DepthVariantError = RuntimeError  # a failed rewrite is a note, as in production
    try:
        await service.parse(
            request=ContentParseRequest(
                title="Two parts",
                source_type=LessonSourceType.TEXT,
                source_text=("Plants make food. " * 120) + "\n\n" + ("Leaves are green. " * 120),
            ),
            requested_by_user_id=uuid4(),
        )
    finally:
        parsing.DepthVariantError = original

    assert events.index("depth Topic 1") < events.index("part 2 written")
    assert sorted(depth.calls) == sorted(set(depth.calls))  # once per section


@pytest.mark.asyncio
async def test_the_writing_model_is_a_setting(monkeypatch):
    gateway = FakeGateway(json.dumps({"segments": [{"title": "A", "body": "Plants make food."}]}))
    service = ContentParsingService(repository=FakeRepository(), ai_gateway=gateway)
    request = ContentParseRequest(
        title="Model", source_type=LessonSourceType.TEXT, source_text="Plants make food."
    )

    monkeypatch.delenv("AI_PARSE_MODEL", raising=False)
    await service.parse(request=request, requested_by_user_id=uuid4())
    assert gateway.requests[-1].model is None  # the gateway's own default

    monkeypatch.setenv("AI_PARSE_MODEL", "claude-haiku-5-5")
    await service.parse(request=request, requested_by_user_id=uuid4())
    assert gateway.requests[-1].model == "claude-haiku-5-5"
