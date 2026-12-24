"""Practice for every section that supports it (Lydia's breakdown, 23 Dec).

Practice is the learner doing something with the idea. Two kinds: execution,
carrying the thing out (put the steps in order, sort, complete), and scenario,
meeting the idea in a situation and deciding what applies. It existed on
calculations only; this writes up to one of each for every section as the
lesson is prepared, after it reads ready, so nobody waits for it.

Her four rules, and what holds each:

- It may invent the situation, never content. A second model call answers
  every item from the lesson alone, without being shown the answer. An item it
  answers differently, or says needs something untaught, is dropped.
- Nothing off the screen. The prompt forbids it and the second call checks.
- It stays at the lesson's level. The step-up has its own mechanism.
- An item nobody can get wrong is a tap, not practice. The second call checks
  that too, and a section with nothing to practise gets nothing.

Marked on the server from the stored answer. Not a check: it gates nothing and
moves no mastery. Labelling a diagram is not written, because our pictures do
not record where each part is. A calculation keeps its solver as the
execution, so only a worded scenario is written for one.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

logger = logging.getLogger(__name__)

WRITE_PROMPT = "practice_items.default"
CHECK_PROMPT = "practice_check.default"
#: Tried on 25 real sections, 23 Dec. The smaller model kept false items as the
#: checker and lost right ones; this one kept 37 of 43, and each it dropped
#: deserved it.
MODEL = "claude-sonnet-5-5"
KINDS = ("execution", "scenario")
TYPES = ("order", "sort", "choose", "complete", "number")
#: Sections per model call, and calls at once.
SECTIONS_PER_CALL = 6
CONCURRENCY = 3
#: A one-line statement or a bridge between ideas holds nothing to practise.
MIN_WORDS = 15
MAX_TEXT = 400
#: Said beside the stored prompt. An invented "Ada" or "Tunde" is often a real
#: learner's name at that school, and the safety check then refuses the batch.
NO_NAMES = (
    "Never give a person in an item a name, invented or not. Say what they are instead: "
    "a trader, a farmer, a learner, a bus driver. Keep a name only where the section "
    "itself teaches about that person or company."
)
SOURCE_LIMIT = 24_000

BLANK = re.compile(r"\[\[(\d)\]\]")


def body_hash(body: str) -> str:
    """What an item was written from. A section edited since is not served it."""
    return hashlib.sha256(" ".join(body.split()).encode()).hexdigest()


def _part_id(text: str) -> str:
    # From the words, so an id never gives away the order it was written in.
    return hashlib.sha256(text.casefold().encode()).hexdigest()[:8]


def _text(value: object, limit: int = MAX_TEXT) -> str:
    return str(value).strip() if isinstance(value, str) and len(value.strip()) <= limit else ""


def _parts(values: object, low: int, high: int) -> list[dict[str, str]] | None:
    if not isinstance(values, list) or not low <= len(values) <= high:
        return None
    texts = [_text(value, 200) for value in values]
    parts = [{"id": _part_id(text), "text": text} for text in texts]
    if not all(texts) or len({part["id"] for part in parts}) != len(parts):
        return None
    return parts


def clean_item(row: object, *, calculation: bool = False) -> dict[str, Any] | None:
    """One written item in the shape that is stored, or None if it does not hold up."""

    if not isinstance(row, dict):
        return None
    kind, type_ = row.get("kind"), row.get("type")
    prompt, explanation = _text(row.get("prompt")), _text(row.get("explanation"))
    if kind not in KINDS or type_ not in TYPES or not prompt or not explanation:
        return None
    if calculation and kind != "scenario":
        return None
    item: dict[str, Any] = {
        "kind": kind,
        "type": type_,
        "prompt": prompt,
        "explanation": explanation,
    }
    answer = row.get("answer")
    if type_ == "order":
        parts = _parts(row.get("parts"), 3, 6)
        if parts is None:
            return None
        return {**item, "parts": parts, "answer": [part["id"] for part in parts]}
    if type_ == "choose":
        parts = _parts(row.get("parts"), 3, 4)
        right = _part_id(_text(answer, 200)) if isinstance(answer, str) else ""
        if parts is None or right not in {part["id"] for part in parts}:
            return None
        return {**item, "parts": parts, "answer": right}
    if type_ == "sort":
        groups = _parts(row.get("groups"), 2, 4)
        pairs = row.get("parts")
        if groups is None or not isinstance(pairs, list):
            return None
        if not all(isinstance(pair, dict) for pair in pairs):
            return None
        parts = _parts([pair.get("text") for pair in pairs], 3, 8)
        where = [_part_id(_text(pair.get("group"), 200)) for pair in pairs]
        # Every group used: an empty one gives the answer away by its emptiness.
        if parts is None or set(where) != {group["id"] for group in groups}:
            return None
        placed = {part["id"]: group for part, group in zip(parts, where, strict=True)}
        return {**item, "parts": parts, "groups": groups, "answer": placed}
    if type_ == "complete":
        sentence = _text(row.get("sentence"))
        blanks = BLANK.findall(sentence)
        parts = _parts(row.get("parts"), 3, 6)
        if parts is None or not isinstance(answer, list) or not 1 <= len(blanks) <= 3:
            return None
        chosen = [_part_id(_text(value, 200)) for value in answer]
        ids = {part["id"] for part in parts}
        if (
            blanks != [str(n + 1) for n in range(len(blanks))]
            or len(chosen) != len(blanks)
            or len(set(chosen)) != len(chosen)
            or not set(chosen) < ids
        ):
            return None
        filled = dict(zip(blanks, chosen, strict=True))
        return {**item, "sentence": sentence, "parts": parts, "answer": filled}
    number = str(answer).replace(",", "").strip()
    try:
        float(number)
    except ValueError:
        return None
    return {**item, "unit": _text(row.get("unit"), 20) or None, "answer": number}


def is_right(item: Mapping[str, Any], answer: object) -> bool:
    """The server's mark. The app never decides one."""

    key, type_ = item["answer"], item["type"]
    if type_ == "number":
        from nevo.content_parsing.answers import answer_matches

        if isinstance(answer, bool) or not isinstance(answer, str | int | float):
            return False
        text = str(answer).replace(",", "").strip()
        unit = str(item.get("unit") or "")
        if unit and text.casefold().endswith(unit.casefold()):
            text = text[: -len(unit)].strip()
        question = {"answerKey": key, "answerType": "numeric"}
        return bool(answer_matches(text, question))  # type: ignore[no-untyped-call]
    if type_ in {"sort", "complete"}:
        if not isinstance(answer, dict):
            return False
        return bool({str(k): str(v) for k, v in answer.items()} == key)
    return bool(answer == key)


def for_learner(item: Mapping[str, Any], *, seed: str) -> dict[str, Any]:
    """The item without its answer or explanation, its parts in a fixed shuffle."""

    def shuffled(parts: Sequence[Mapping[str, str]]) -> list[dict[str, str]]:
        return [
            dict(part)
            for part in sorted(
                parts, key=lambda p: hashlib.sha256(f"{seed}:{p['id']}".encode()).hexdigest()
            )
        ]

    shown = {k: item[k] for k in ("kind", "type", "prompt", "sentence", "unit") if item.get(k)}
    if item.get("parts"):
        parts = shuffled(item["parts"])
        if item["type"] == "order" and [part["id"] for part in parts] == item["answer"]:
            parts = [*parts[1:], parts[0]]  # never handed over already in order
        shown["parts"] = parts
    if item.get("groups"):
        shown["groups"] = shuffled(item["groups"])
    return shown


def lettered(item: Mapping[str, Any], *, seed: str) -> tuple[dict[str, Any], dict[str, str]]:
    """The item as the checker sees it: letters for ids, which a model copies
    without slips, and the way back to the real ones."""

    shown = for_learner(item, seed=seed)
    back: dict[str, str] = {}
    for field, names in (("parts", "ABCDEFGH"), ("groups", "WXYZ")):
        renamed = []
        for name, part in zip(names, shown.get(field, []), strict=False):
            back[name] = part["id"]
            renamed.append({"id": name, "text": part["text"]})
        if renamed:
            shown[field] = renamed
    return shown, back


def _unlettered(answer: object, back: Mapping[str, str]) -> object:
    if isinstance(answer, str):
        return back.get(answer.strip(), answer)
    if isinstance(answer, list):
        return [back.get(str(value).strip(), value) for value in answer]
    if isinstance(answer, dict):
        return {back.get(str(k), str(k)): back.get(str(v), v) for k, v in answer.items()}
    return answer


def passes(item: Mapping[str, Any], verdict: object) -> bool:
    """Whether the blind check reached the same answer and found no fault."""

    return (
        isinstance(verdict, dict)
        and verdict.get("taught") is True
        and verdict.get("onScreen") is True
        and verdict.get("canBeWrong") is True
        and verdict.get("oneAnswer") is True
        and verdict.get("correct") is True
        and is_right(item, verdict.get("answer"))
    )


def _is_calculation(segment: Any) -> bool:
    return bool((segment.calculation_variant or {}).get("steps"))


def supports_practice(segment: Any) -> bool:
    return "safety_hold" not in (segment.review_reasons or []) and (
        _is_calculation(segment) or len(segment.body.split()) >= MIN_WORDS
    )


def items_in(text: str) -> list[dict[str, Any]]:
    """The fullest items list in a reply.

    A reply sometimes opens with a stub object and then gives the real one, so
    the first object is not always the answer.
    """

    decoder, found, at = json.JSONDecoder(), None, text.find("{")
    while at >= 0:
        try:
            value, end = decoder.raw_decode(text, at)
        except json.JSONDecodeError:
            at = text.find("{", at + 1)
            continue
        rows = value.get("items") if isinstance(value, dict) else None
        if isinstance(rows, list) and len(rows) >= len(found or []):
            found = [row for row in rows if isinstance(row, dict)]
        at = text.find("{", end)
    if found is None:
        raise ValueError("no items in the reply")
    return found


async def _ask(
    gateway: Any, lesson: Any, segment: Any, actor_id: UUID, prompt: str, variables: dict[str, str]
) -> list[dict[str, Any]]:
    from nevo.domain.ai_gateway.entities import AiGenerationRequest
    from nevo.domain.ai_gateway.vocabulary import AiService
    from nevo.lesson_review.service import _lesson_safety_context

    result = await gateway.generate(
        AiGenerationRequest(
            requester_user_id=actor_id,
            lesson_safety_context=_lesson_safety_context(
                lesson, segment, review_status="generation_pending_review"
            ),
            service=AiService.LESSON_GENERATION,
            prompt_name=prompt,
            variables=variables,
            max_output_tokens=8192,
            timeout_seconds=120,
            json_output=True,
            model=MODEL,
            system_instruction_suffix=NO_NAMES if prompt == WRITE_PROMPT else "",
        )
    )
    if result.fallback_used or result.stop_reason == "max_tokens":
        raise ValueError("Practice generation unavailable")
    return items_in(result.text)


def source_text(batch: Sequence[Any]) -> str:
    return "\n\n".join(
        f"[segmentId {segment.id}]"
        f"{' [calculation]' if _is_calculation(segment) else ''} {segment.title or ''}\n"
        f"{segment.body}"
        for segment in batch
    )[:SOURCE_LIMIT]


async def write_items(
    gateway: Any, lesson: Any, batch: Sequence[Any], actor_id: UUID
) -> list[tuple[Any, dict[str, Any]]]:
    """Written, then answered blind; only what survives both."""

    source = source_text(batch)
    by_id = {str(segment.id): segment for segment in batch}
    written: dict[str, tuple[Any, dict[str, Any]]] = {}
    for row in await _ask(
        gateway, lesson, batch[0], actor_id, WRITE_PROMPT, {"source_text": source}
    ):
        segment = by_id.get(str(row.get("segmentId")))
        if segment is None:
            continue
        item = clean_item(row, calculation=_is_calculation(segment))
        if item is not None:
            written.setdefault(f"{segment.id}:{item['kind']}", (segment, item))

    said: dict[str, dict[str, Any]] = {}
    for _ in range(2):  # once more for any the check left out
        blind, back = [], {}
        for number, (item_id, (_segment, item)) in enumerate(written.items(), start=1):
            if item_id not in said:
                shown, names = lettered(item, seed=item_id)
                blind.append({"itemId": number, **shown})
                back[str(number)] = (item_id, names)
        if not blind:
            break
        for row in await _ask(
            gateway,
            lesson,
            batch[0],
            actor_id,
            CHECK_PROMPT,
            {"source_text": source, "items": json.dumps(blind, ensure_ascii=False)},
        ):
            if str(row.get("itemId")) in back:
                item_id, names = back[str(row["itemId"])]
                said[item_id] = {**row, "answer": _unlettered(row.get("answer"), names)}
    kept = [pair for item_id, pair in written.items() if passes(pair[1], said.get(item_id))]
    logger.info("Practice lesson=%s written=%s kept=%s", lesson.id, len(written), len(kept))
    return kept


async def add_practice(
    sessions: async_sessionmaker[AsyncSession], gateway: Any, lesson_id: UUID, actor_id: UUID
) -> dict[str, int]:
    """Write Practice for the sections that have none for their present text."""

    from nevo.db.models.content import Lesson, LessonSegment
    from nevo.db.models.practice import PracticeItem

    async with sessions() as session:
        lesson = await session.get(Lesson, lesson_id)
        if lesson is None:
            return {"sections": 0, "items": 0, "failed": 0}
        segments = list(
            await session.scalars(
                select(LessonSegment)
                .where(LessonSegment.lesson_id == lesson_id)
                .order_by(LessonSegment.sequence_order)
            )
        )
        held = {
            (row.segment_id, row.source_hash)
            for row in await session.scalars(
                select(PracticeItem).where(PracticeItem.lesson_id == lesson_id)
            )
        }
    wanted = [
        segment
        for segment in segments
        if supports_practice(segment) and (segment.id, body_hash(segment.body)) not in held
    ]
    batches = [wanted[i : i + SECTIONS_PER_CALL] for i in range(0, len(wanted), SECTIONS_PER_CALL)]
    limit = asyncio.Semaphore(CONCURRENCY)
    failed = 0

    async def one(batch: list[Any]) -> list[tuple[Any, dict[str, Any]]]:
        nonlocal failed
        async with limit:
            try:
                return await write_items(gateway, lesson, batch, actor_id)
            except Exception as error:  # optional: never the lesson's failure
                logger.warning(
                    "Practice failed lesson=%s sections=%s: %s",
                    lesson_id,
                    len(batch),
                    type(error).__name__,
                )
        if len(batch) == 1:
            failed += 1
            return []
        # One section the safety check holds, or one reply too long, must not
        # cost the others theirs. Every half is screened again in full.
        half = len(batch) // 2
        return [*await one(batch[:half]), *await one(batch[half:])]

    kept = [pair for found in await asyncio.gather(*map(one, batches)) for pair in found]
    added = await _store(sessions, lesson_id, kept) if kept else 0
    return {"sections": len(wanted), "items": added, "failed": failed}


async def _store(
    sessions: async_sessionmaker[AsyncSession],
    lesson_id: UUID,
    kept: Sequence[tuple[Any, dict[str, Any]]],
) -> int:
    from nevo.db.models.content import Lesson, LessonSegment
    from nevo.db.models.practice import PracticeItem

    now, added = datetime.now(UTC), 0
    async with sessions.begin() as session:
        lesson = await session.get(Lesson, lesson_id, with_for_update=True)
        if lesson is None:
            return 0
        # /me: no teacher to ask, and the safety screen has passed it (ME-K24).
        # In a school it waits for one, like everything else Nevo writes.
        own = lesson.school_id is None
        bodies = {
            row.id: row.body
            for row in await session.scalars(
                select(LessonSegment).where(LessonSegment.lesson_id == lesson_id)
            )
        }
        live = {
            (row.segment_id, row.kind): row
            for row in await session.scalars(
                select(PracticeItem).where(
                    PracticeItem.lesson_id == lesson_id, PracticeItem.status != "withdrawn"
                )
            )
        }
        for segment, item in kept:
            digest = body_hash(segment.body)
            if body_hash(bodies.get(segment.id, "")) != digest:
                continue  # edited while this was written
            old = live.get((segment.id, item["kind"]))
            if old is not None:
                if old.source_hash == digest:
                    continue  # two runs at once: the first stands
                old.status = "withdrawn"
                await session.flush()
            session.add(
                PracticeItem(
                    lesson_id=lesson_id,
                    segment_id=segment.id,
                    kind=item["kind"],
                    item={k: v for k, v in item.items() if k != "kind"},
                    source_hash=digest,
                    status="approved" if own else "pending_review",
                    reviewed_by=lesson.created_by_user_id if own else None,
                    reviewed_at=now if own else None,
                )
            )
            added += 1
    return added


def pick(kinds: Sequence[str], *, can_do: bool) -> str | None:
    """Which kind a learner meets next, from what they have already shown.

    Execution first: whether they can do it. Scenario once they can: whether
    they recognise it unlabelled.
    """

    if len(kinds) < 2:
        return kinds[0] if kinds else None
    return "scenario" if can_do else "execution"
