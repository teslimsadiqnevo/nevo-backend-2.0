"""S220: a calculation whose overall answer was left out keeps its steps."""

import json
from uuid import uuid4

import pytest

from nevo.content_parsing.calculation_answer import PROMPT_NAME
from nevo.content_parsing.service import ContentParsingService, _validated_calculation_variant
from nevo.domain.content_parsing.entities import ContentParseRequest
from nevo.domain.intelligence.vocabulary import LessonContentType, LessonSourceType
from tests.content_parsing.test_service import FakeGateway, FakeRepository

MASS = {"prompt": "Find the molar mass.", "expectedInput": "numeric", "answer": 100}
CHOICE = {
    "prompt": "Which is the number of moles?",
    "expectedInput": "selection",
    "answer": "0.6 mol",
    "options": [{"value": item, "label": item} for item in ("0.6 mol", "6 mol")],
}


@pytest.mark.parametrize("last, answer", [(0.6, "0.6"), ("1,500", "1,500"), (0, "0"), ("-4", "-4")])
def test_the_last_typed_number_is_the_answer(last, answer):
    steps = [MASS, {"prompt": "Now n.", "expectedInput": "numeric", "answer": last}]
    variant, refused = _validated_calculation_variant({"steps": steps})
    assert refused is None
    assert variant is not None and variant["answer"] == answer


def test_a_stated_answer_wins_and_a_stated_nought_counts():
    steps = [MASS, {"prompt": "Now n.", "expectedInput": "numeric", "answer": 5}]
    for stated in ("0.6 mol", 0):
        variant, _ = _validated_calculation_variant({"steps": steps, "answer": stated})
        assert variant is not None and variant["answer"] == str(stated)


@pytest.mark.parametrize(
    "last", [CHOICE, {"prompt": "n?", "expectedInput": "numeric", "answer": "6 x 10^23"}]
)
def test_anything_but_a_typed_number_is_not_guessed_from(last):
    variant, refused = _validated_calculation_variant({"steps": [MASS, last]})
    assert variant is None
    assert refused == "calculation_variant_missing_answer"


def _section(last):
    return {
        "content_type": "calculation",
        "title": "Moles",
        "body": "How many moles are in 60 g of calcium carbonate?",
        "calculation_variant": {"steps": [MASS, last]},
    }


async def _parse(reply, *sections):
    class Gateway(FakeGateway):
        async def generate(self, request):
            if request.prompt_name == PROMPT_NAME:
                if isinstance(reply, Exception):
                    self.requests.append(request)
                    raise reply
                self.text = json.dumps(reply)
            else:
                self.text = json.dumps({"segments": list(sections)})
            return await super().generate(request)

    gateway = Gateway("")
    result = await ContentParsingService(repository=FakeRepository(), ai_gateway=gateway).parse(
        request=ContentParseRequest(
            title="The mole",
            source_type=LessonSourceType.TEXT,
            source_text="How many moles are in 60 g of calcium carbonate?",
        ),
        requested_by_user_id=uuid4(),
    )
    asked = [item for item in gateway.requests if item.prompt_name == PROMPT_NAME]
    return result.segments, asked


@pytest.mark.asyncio
async def test_the_ai_is_asked_once_for_every_answer_still_missing():
    typed = {"prompt": "Now n.", "expectedInput": "numeric", "answer": 0.6}
    segments, asked = await _parse(
        {"answers": [{"id": "calculation-2", "answer": 0.6}, {"id": "calculation-9", "answer": 1}]},
        _section(typed),
        _section(CHOICE),
    )
    assert len(asked) == 1
    assert [row["id"] for row in json.loads(asked[0].variables["calculations_json"])] == [
        "calculation-2"
    ]
    for segment in segments:
        assert segment.content_type is LessonContentType.CALCULATION
        assert segment.calculation_variant["answer"] == "0.6"
        assert len(segment.calculation_variant["steps"]) == 2


@pytest.mark.asyncio
async def test_nothing_is_asked_when_no_answer_is_missing():
    _, asked = await _parse({}, _section({**MASS, "answer": 0.6}))
    assert asked == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reply",
    [
        RuntimeError("provider down"),
        {"answers": "0.6"},
        {"answers": []},
        {"answers": [{"id": "calculation-1", "answer": None}]},
        {"answers": [{"id": "calculation-1", "answer": " "}]},
        {"answers": [{"id": "calculation-1", "answer": "x" * 81}]},
    ],
)
async def test_no_usable_reply_leaves_the_text_and_never_fails_the_upload(reply):
    segments, asked = await _parse(reply, _section(CHOICE))
    assert len(asked) == 1
    assert segments[0].calculation_variant is None
    assert "calculation_variant_missing_answer" in segments[0].review_reasons
    assert segments[0].body
