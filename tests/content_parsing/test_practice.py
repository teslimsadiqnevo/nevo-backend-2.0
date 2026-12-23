"""Practice for every section (Lydia's breakdown, 23 Dec): what is kept, and marking."""

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from nevo.ai_gateway.prompts import PromptRenderer
from nevo.content_parsing import practice
from nevo.domain.ai_gateway.entities import PromptTemplate
from nevo.domain.ai_gateway.vocabulary import AiService

ORDER = {
    "kind": "execution",
    "type": "order",
    "prompt": "Put the steps in order.",
    "parts": ["Evaporation", "Condensation", "Precipitation"],
    "explanation": "Water rises, cools, then falls.",
}
CHOOSE = {
    "kind": "scenario",
    "type": "choose",
    "prompt": "Dew forms on a cold bottle. Which stage is this?",
    "parts": ["Evaporation", "Condensation", "Precipitation"],
    "answer": "Condensation",
    "explanation": "Vapour cooled into drops.",
}
SORT = {
    "kind": "execution",
    "type": "sort",
    "prompt": "Sort them.",
    "groups": ["Metal", "Not a metal"],
    "parts": [
        {"text": "Iron", "group": "Metal"},
        {"text": "Copper", "group": "Metal"},
        {"text": "Wood", "group": "Not a metal"},
    ],
    "explanation": "Iron and copper are metals.",
}
COMPLETE = {
    "kind": "execution",
    "type": "complete",
    "prompt": "Fill the gaps.",
    "sentence": "Water vapour [[1]] into [[2]].",
    "parts": ["condenses", "drops", "melts"],
    "answer": ["condenses", "drops"],
    "explanation": "Cooling makes drops.",
}
NUMBER = {
    "kind": "scenario",
    "type": "number",
    "prompt": "Five students share. The mean is 400 naira. What is the total?",
    "answer": "2,000",
    "unit": "naira",
    "explanation": "5 times 400.",
}


def _clean(row, **kwargs):
    item = practice.clean_item(row, **kwargs)
    assert item is not None
    return item


@pytest.mark.parametrize("row", [ORDER, CHOOSE, SORT, COMPLETE, NUMBER])
def test_the_right_answer_is_right_and_never_sent_to_the_learner(row) -> None:
    item = _clean(row)
    assert practice.is_right(item, item["answer"])
    shown = practice.for_learner(item, seed="ada")
    assert "answer" not in shown and "explanation" not in shown
    assert practice.for_learner(item, seed="ada") == shown


def test_wrong_and_malformed_answers_are_wrong_not_errors() -> None:
    order = _clean(ORDER)
    assert not practice.is_right(order, list(reversed(order["answer"])))
    for item in map(_clean, (ORDER, CHOOSE, SORT, COMPLETE, NUMBER)):
        for bad in ("", [], {}, "zz", ["x"], {"a": "b"}, 0, True):
            assert practice.is_right(item, bad) is False


def test_a_number_is_marked_as_a_number() -> None:
    item = _clean(NUMBER, calculation=True)
    for right in (2000, 2000.0, "2,000", "2000 naira"):
        assert practice.is_right(item, right)
    assert not practice.is_right(item, "200")


def test_an_order_is_never_handed_over_already_done() -> None:
    item = _clean(ORDER)
    for seed in range(60):
        shown = practice.for_learner(item, seed=str(seed))
        assert [part["id"] for part in shown["parts"]] != item["answer"]


@pytest.mark.parametrize(
    "row",
    [
        "text",
        {**ORDER, "prompt": ""},
        {**ORDER, "parts": ["One", "Two"]},
        {**ORDER, "parts": ["Same", "same", "Other"]},
        {**CHOOSE, "answer": "Melting"},
        {**SORT, "groups": ["Metal", "Not a metal", "Gas"]},
        {**COMPLETE, "sentence": "No gaps here."},
        {**COMPLETE, "answer": ["condenses"]},
        {**COMPLETE, "parts": ["condenses", "drops", ""]},
        {**NUMBER, "answer": "about ten"},
        {**CHOOSE, "type": "label"},
    ],
)
def test_an_item_that_does_not_hold_up_is_not_kept(row) -> None:
    assert practice.clean_item(row) is None


def test_a_calculation_keeps_its_solver_as_the_execution() -> None:
    assert practice.clean_item(ORDER, calculation=True) is None
    assert practice.clean_item(NUMBER, calculation=True) is not None


def test_execution_first_then_scenario_once_they_can() -> None:
    both = ["execution", "scenario"]
    assert practice.pick(both, can_do=False) == "execution"
    assert practice.pick(both, can_do=True) == "scenario"
    assert practice.pick(["scenario"], can_do=False) == "scenario"
    assert practice.pick([], can_do=True) is None


def _segment(
    body="Water rises, cools and falls again as rain over and over again, all through the year.",
):
    return SimpleNamespace(
        id=uuid4(), title="Water", body=body, calculation_variant=None, review_reasons=[]
    )


def test_a_one_line_section_gets_none() -> None:
    assert practice.supports_practice(_segment())
    assert not practice.supports_practice(_segment("Now let us look at rain."))
    held = _segment()
    held.review_reasons = ["safety_hold"]
    assert not practice.supports_practice(held)


class _Gateway:
    """Writes two items, then answers them as ``judge`` says."""

    def __init__(self, segment, judge, *, stub=False, skip_first=False) -> None:
        self.segment, self.judge, self.stub, self.skip = segment, judge, stub, skip_first
        self.checks: list[list[dict]] = []

    async def generate(self, request):
        if request.prompt_name == practice.WRITE_PROMPT:
            rows = [{**row, "segmentId": str(self.segment.id)} for row in (ORDER, CHOOSE)]
        else:
            shown = json.loads(request.variables["items"])
            self.checks.append(shown)
            rows = [self.judge(item) for item in shown]
            if self.skip and len(self.checks) == 1:
                rows = rows[:1]
        text = json.dumps({"items": rows})
        if self.stub:
            text = '{"items":[{"id":"placeholder"}]}\n\nCorrection: the full reply.\n\n' + text
        return SimpleNamespace(text=text, fallback_used=False, stop_reason="end_turn")


def _judge(**faults):
    def judge(item):
        letters = {part["text"]: part["id"] for part in item["parts"]}
        right = (
            [letters[text] for text in ORDER["parts"]]
            if item["type"] == "order"
            else letters["Condensation"]
        )
        verdict = dict.fromkeys(("taught", "onScreen", "canBeWrong", "oneAnswer", "correct"), True)
        return {"itemId": item["itemId"], "answer": right, **verdict, **faults}

    return judge


async def _write(judge, **kwargs):
    segment = _segment()
    lesson = SimpleNamespace(
        id=uuid4(), subject="Science", source_reference={}, source_type=SimpleNamespace(value="pdf")
    )
    gateway = _Gateway(segment, judge, **kwargs)
    return await practice.write_items(gateway, lesson, [segment], uuid4()), gateway


async def test_items_the_blind_check_agrees_with_are_kept() -> None:
    kept, gateway = await _write(_judge())
    assert [item["type"] for _, item in kept] == ["order", "choose"]
    # It is never shown the answer or why.
    assert all("answer" not in row and "explanation" not in row for row in gateway.checks[0])


@pytest.mark.parametrize(
    "fault",
    [
        {"taught": False},
        {"onScreen": False},
        {"canBeWrong": False},
        {"oneAnswer": False},
        {"correct": False},
        {"answer": "A wrong answer"},
        {"taught": None},
    ],
)
async def test_any_fault_or_a_different_answer_drops_it(fault) -> None:
    kept, _ = await _write(_judge(**fault))
    assert kept == []


async def test_a_stub_before_the_real_reply_is_read_past() -> None:
    kept, _ = await _write(_judge(), stub=True)
    assert len(kept) == 2


async def test_an_item_the_check_left_out_is_asked_about_once_more() -> None:
    kept, gateway = await _write(_judge(), skip_first=True)
    assert len(kept) == 2
    assert [len(rows) for rows in gateway.checks] == [2, 1]


def test_the_shipped_prompts_render() -> None:
    path = Path(__file__).resolve().parents[2] / "alembic/versions/20261223_0197_practice.py"
    spec = importlib.util.spec_from_file_location("m0197", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for system, user, names in (
        (module.WRITE_SYSTEM, module.WRITE_USER, {"source_text"}),
        (module.CHECK_SYSTEM, module.CHECK_USER, {"source_text", "items"}),
    ):
        template = PromptTemplate(
            id=uuid4(),
            service=AiService.LESSON_GENERATION,
            name="practice",
            version=1,
            system_template=system,
            user_template=user,
            required_variables=frozenset(names),
        )
        rendered = PromptRenderer().render(
            template, {"source_text": "Osmosis {moves} water.", "items": '[{"itemId": 1}]'}
        )
        assert "[[1]]" in rendered.system_instruction or "itemId" in rendered.system_instruction
        assert "{moves}" in rendered.user_content


async def test_one_refused_section_does_not_cost_the_others(monkeypatch) -> None:
    from contextlib import asynccontextmanager

    sections = [_segment(f"{_segment().body} Part {number}.") for number in range(6)]
    refused = sections[4].id
    seen: list[int] = []

    async def write_items(gateway, lesson, batch, actor_id):
        seen.append(len(batch))
        if any(segment.id == refused for segment in batch):
            raise RuntimeError("refused")
        return [(segment, {"kind": "scenario"}) for segment in batch]

    stored: list[object] = []

    async def store(sessions, lesson_id, kept):
        stored.extend(segment.id for segment, _ in kept)
        return len(kept)

    class Session:
        async def get(self, *_):
            return SimpleNamespace(id=uuid4())

        async def scalars(self, statement):
            return sections if "lesson_segments" in str(statement).split("WHERE")[0] else []

    @asynccontextmanager
    async def sessions():
        yield Session()

    monkeypatch.setattr(practice, "write_items", write_items)
    monkeypatch.setattr(practice, "_store", store)
    written = await practice.add_practice(sessions, object(), uuid4(), uuid4())
    assert written == {"sections": 6, "items": 5, "failed": 1}
    assert set(stored) == {segment.id for segment in sections} - {refused}
    assert max(seen) == 6 and len(seen) <= 7


async def test_the_writer_is_told_to_name_nobody() -> None:
    asked: list[object] = []

    class Spy(_Gateway):
        async def generate(self, request):
            asked.append((request.prompt_name, request.system_instruction_suffix))
            return await super().generate(request)

    segment = _segment()
    lesson = SimpleNamespace(
        id=uuid4(), subject="Science", source_reference={}, source_type=SimpleNamespace(value="pdf")
    )
    await practice.write_items(Spy(segment, _judge()), lesson, [segment], uuid4())
    assert asked == [(practice.WRITE_PROMPT, practice.NO_NAMES), (practice.CHECK_PROMPT, "")]
