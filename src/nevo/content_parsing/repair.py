"""Find and repair faulty lesson sections (S220's follow-up, 31 Dec 2026).

Runs as a lesson turns ready and again every 12 hours. Two faults:

- calculation_steps: a calculation whose worked steps were refused, so the
  learner reads the sum as plain text;
- raw_text: a section kept as the file's own text because the model's reply
  could not be used.

The rules:

- Only what is missing is added. A section that works is never touched, nor
  one a learner has answered in; raw text, which can become several sections,
  only while nobody has started the lesson.
- On /me a repair is applied, as the safety check approves a learner's own
  lesson (ME-K24). In a school it is a proposal until the teacher approves it.
- Nothing is applied on the writer's word alone. A calculation's question is
  answered again without seeing the steps, then each step without seeing its
  answer, and both must agree: right sums can still answer the wrong
  question. One with no single answer is left as text. Rewritten
  text must keep the source's words and add no figure of its own.
- One try each. A provider being down is not a try, up to MAX_TRIES. After
  that it is left for a person. So is a section a learner got to first: that
  is dismissed with the reason, before any model call.
- Every fault is kept in lesson_repairs with what was there before, so any
  repair can be undone.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.ai_gateway.errors import AiGatewayError
from nevo.ai_gateway.safety import SafetyBlocked
from nevo.content_parsing import standard_form
from nevo.content_parsing.chunks import reading_chunks
from nevo.content_parsing.key_points import content_words
from nevo.db.models.account import User
from nevo.db.models.content import Lesson, LessonKeyPoint, LessonSegment
from nevo.db.models.frontend_support import Concept, LessonAssignment
from nevo.db.models.lesson_repair import LessonRepair
from nevo.db.models.paper_work import PaperWorkEvidence
from nevo.db.models.product import LessonProgress, LessonQuestionAttempt, UploadJob
from nevo.db.models.signal_event import LessonSession
from nevo.domain.ai_gateway.entities import AiGenerationRequest
from nevo.domain.ai_gateway.vocabulary import AiService
from nevo.domain.intelligence.vocabulary import (
    ContentModality,
    ContentParseStatus,
    LessonContentType,
)
from nevo.steps.answers import matches, normalise

logger = logging.getLogger(__name__)

WRITE_PROMPT = "calculation_repair.default"
CHECK_PROMPT = "calculation_check.default"
QUESTION_PROMPT = "calculation_question_check.default"
CALCULATION, RAW_TEXT = "calculation_steps", "raw_text"
#: The kinds this module repairs; missing_parts fills in the others.
FAULTS = (CALCULATION, RAW_TEXT)
RAW_TEXT_REASON = "deterministic_parse_used"
#: The two reasons a calculation is left with once its steps are refused.
NO_STEPS_REASON = "calculation_segment_has_no_interactive_delivery"

#: Repairs tried in one sweep, and at once. The other scheduled jobs wait behind it.
PER_SWEEP = 12
AT_ONCE = 3
SWEEP_BUDGET = timedelta(minutes=8)
MAX_TRIES = 3
#: A claimed repair whose worker went away is free again after this.
CLAIM = timedelta(minutes=30)
#: A sweep leaves a new lesson to the run that follows its own upload.
SETTLING = timedelta(minutes=30)
#: What one lesson's extras may take after its repair.
EXTRAS_SECONDS = 3 * 60

MIN_RAW_WORDS = 20
MAX_RAW_CHARACTERS = 12_000
MAX_NEW_SECTIONS = 8
CONTEXT_CHARACTERS = 8_000
#: Shares of content words: the source's kept, and the rewrite's from it.
KEPT_WORDS = 0.8
GROUNDED_WORDS = 0.7

#: The same cause in this many lessons in a week needs a fix, not repairs.
RECURRING_LESSONS = 3
RECURRING_WINDOW = timedelta(days=7)

COLUMNS = (
    "title",
    "body",
    "available_modalities",
    "comprehension_checkpoints",
    "text_variant",
    "visual_variant",
    "audio_variant",
    "interactive_variant",
    "calculation_variant",
    "depth_variants",
    "needs_review",
    "review_reasons",
    "estimated_minutes",
)
_FIGURE = re.compile(r"\d+(?:\.\d+)?")

Alert = Callable[[str, list[str]], Awaitable[None]]


class CannotRepair(Exception):
    """The try is spent; ``str`` is the note kept on the record."""


class RepairConflict(Exception):
    """The lesson moved on; ``str`` is the reason and the 409's code."""


@dataclass(frozen=True, slots=True)
class Swept:
    found: int = 0
    repaired: int = 0
    proposed: int = 0
    failed: int = 0
    waiting: int = 0
    dismissed: int = 0

    def __str__(self) -> str:
        return (
            f"found {self.found}, repaired {self.repaired}, proposed {self.proposed}, "
            f"failed {self.failed}, waiting {self.waiting}, left alone {self.dismissed}"
        )


# --- finding -----------------------------------------------------------------


def _is_faulty_calculation() -> Any:
    return (LessonSegment.content_type == LessonContentType.CALCULATION) & (
        func.coalesce(func.jsonb_typeof(LessonSegment.calculation_variant), "null") != "object"
    )


def _is_raw_text() -> Any:
    return LessonSegment.review_reasons.contains([RAW_TEXT_REASON])


def cause_of(kind: str, reasons: Sequence[str]) -> str:
    if kind == RAW_TEXT:
        return RAW_TEXT_REASON
    named = [reason for reason in reasons if reason.startswith("calculation_")]
    return next((reason for reason in named if reason != NO_STEPS_REASON), NO_STEPS_REASON)[:80]


async def find_faults(
    session: AsyncSession, *, lesson_id: UUID | None = None, now: datetime
) -> int:
    """Record every fault not recorded before; how many were new."""

    query = (
        select(
            LessonSegment.id,
            LessonSegment.lesson_id,
            LessonSegment.content_type,
            LessonSegment.review_reasons,
        )
        .join(Lesson, Lesson.id == LessonSegment.lesson_id)
        .join(User, User.id == Lesson.created_by_user_id)
        .where(
            or_(_is_faulty_calculation(), _is_raw_text()),
            ~LessonSegment.review_reasons.contains(["safety_hold"]),
            Lesson.status.in_(
                (ContentParseStatus.COMPLETED, ContentParseStatus.COMPLETED_WITH_REVIEW)
            ),
            User.synthetic.is_(False),
        )
    )
    if lesson_id is not None:
        query = query.where(Lesson.id == lesson_id)
    else:
        query = query.where(Lesson.created_at <= now - SETTLING)
    rows = [
        {
            "lesson_id": row.lesson_id,
            "segment_id": row.id,
            "kind": kind,
            "cause": cause_of(kind, row.review_reasons or []),
        }
        for row in await session.execute(query)
        for kind in (RAW_TEXT if RAW_TEXT_REASON in (row.review_reasons or []) else CALCULATION,)
    ]
    if not rows:
        return 0
    added = await session.scalars(
        insert(LessonRepair)
        .values(rows)
        .on_conflict_do_nothing(constraint="uq_lesson_repairs_segment_kind")
        .returning(LessonRepair.id)
    )
    return len(added.all())


async def blocked_by(
    session: AsyncSession, kind: str, segment_ids: Sequence[UUID], lesson: Lesson
) -> str | None:
    """Why a learner's work or a class's lesson means the section must stay."""

    for model in (LessonQuestionAttempt, PaperWorkEvidence):
        if await session.scalar(select(model.id).where(model.segment_id.in_(segment_ids)).limit(1)):
            return "section_has_learner_work"
    if kind != RAW_TEXT:
        return None
    for started in (LessonSession, LessonProgress):
        if await session.scalar(select(started.id).where(started.lesson_id == lesson.id).limit(1)):
            return "lesson_started"
    # The same rule as a teacher's own structure change (S152).
    if lesson.school_id is not None and await session.scalar(
        select(LessonAssignment.id)
        .where(LessonAssignment.lesson_id == lesson.id, LessonAssignment.status != "cancelled")
        .limit(1)
    ):
        return "lesson_structure_in_use"
    return None


# --- writing -----------------------------------------------------------------


async def _ask(
    gateway: Any,
    lesson: Any,
    segment: Any,
    actor_id: UUID,
    prompt: str,
    variables: dict[str, str],
    *,
    tokens: int = 4096,
    seconds: float = 90,
    model: str | None = None,
) -> dict[str, Any]:
    from nevo.content_parsing.service import _json_payload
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
            max_output_tokens=tokens,
            timeout_seconds=seconds,
            json_output=True,
            model=model,
        )
    )
    if result.fallback_used:
        raise TimeoutError("no real model response")
    try:
        payload = _json_payload(result.text)
    except (ValueError, TypeError) as error:
        raise CannotRepair("unusable_reply") from error
    if not isinstance(payload, dict):
        raise CannotRepair("unusable_reply")
    return payload


def _number(value: object) -> Decimal | None:
    form = standard_form.read(value)
    if form is not None:
        return form.front.scaleb(form.power)
    try:
        return Decimal(str(value).replace(",", "").replace("\u2212", "-").strip())
    except InvalidOperation:
        return None


def agrees(said: object, step: dict[str, Any]) -> bool:
    """Whether the second working-out reached the step's own answer."""

    if said is None or isinstance(said, bool):
        return said is not None and said == step.get("answer")
    ours, theirs = _number(step.get("answer")), _number(said)
    if ours is not None and theirs is not None:
        # Room for a last figure rounded differently, not for a slip.
        return abs(ours - theirs) <= abs(ours) * Decimal("0.005")
    forms = [str(form) for form in [step.get("answer"), *(step.get("accepted") or [])]]
    for option in step.get("options") or []:
        if normalise(str(option.get("value"))) == normalise(str(step.get("answer"))):
            forms.append(str(option.get("label")))
    return matches(str(said), forms)


async def unanswered(
    gateway: Any,
    lesson: Any,
    segment: Any,
    actor_id: UUID,
    variant: dict[str, Any],
    question: str,
    source: str,
) -> str | None:
    """Why the steps do not answer their question, or None when they do.

    The question is answered without the steps, which would suggest what it
    asks. Where it ends in a choice, the last step may hold the answer.
    """

    said = await _ask(
        gateway,
        lesson,
        segment,
        actor_id,
        QUESTION_PROMPT,
        {"section_text": question, "source_text": source},
        tokens=2048,
    )
    answer = said.get("answer")
    if said.get("clear") is not True or answer is None:
        return "no_single_answer"
    last = variant["steps"][-1]
    if agrees(answer, {"answer": variant["answer"]}) or (
        last.get("options") and agrees(answer, last)
    ):
        return None
    return "not_what_was_asked"


async def sound(
    gateway: Any, lesson: Any, segment: Any, actor_id: UUID, variant: dict[str, Any], source: str
) -> bool:
    """Work the steps out again without their answers; every one must agree."""

    steps = variant["steps"]
    shown = [
        {
            "stepId": step["stepId"],
            "prompt": step["prompt"],
            "unit": step.get("unit"),
            "options": step.get("options") or None,
        }
        for step in steps
    ]
    payload = await _ask(
        gateway,
        lesson,
        segment,
        actor_id,
        CHECK_PROMPT,
        {"source_text": source, "steps_json": json.dumps(shown, ensure_ascii=False)},
        tokens=2048,
    )
    rows = payload.get("steps")
    said = {
        str(row.get("stepId")): row
        for row in (rows if isinstance(rows, list) else [])
        if isinstance(row, dict)
    }
    return all(
        (row := said.get(str(step["stepId"]))) is not None
        and not row.get("problem")
        and agrees(row.get("answer"), step)
        for step in steps
    )


def _deliverable(variant: dict[str, Any]) -> bool:
    """Whether the player's own contract accepts it."""

    from pydantic import TypeAdapter

    from nevo.api.lesson_contracts import CalculationVariant

    try:
        TypeAdapter(CalculationVariant).validate_python(variant)
    except ValueError:
        return False
    return True


def ends_at_answer(variant: dict[str, Any]) -> bool:
    """Whether the last figure typed is the problem's answer.

    Steps that carry on past it teach a different sum from the one asked. An
    answer that is not a plain number (standard form, a choice) says nothing.
    """

    if standard_form.read(variant.get("answer")) is not None:
        return True
    answer = _number(variant.get("answer"))
    typed = [
        number
        for step in variant["steps"]
        if not step.get("options") and (number := _number(step.get("answer"))) is not None
    ]
    return answer is None or not typed or typed[-1] == answer


async def write_calculation(
    gateway: Any, lesson: Any, segment: Any, nearby: str, actor_id: UUID
) -> list[dict[str, Any]]:
    from nevo.content_parsing.service import _validated_calculation_variant

    section = f"{segment.title or ''}\n{segment.body}".strip()
    if not _FIGURE.search(f"{section}\n{nearby}"):
        raise CannotRepair("no_numbers_in_lesson")
    payload = await _ask(
        gateway,
        lesson,
        segment,
        actor_id,
        WRITE_PROMPT,
        {"section_text": section, "source_text": nearby},
    )
    written = payload.get("calculation_variant")
    if not isinstance(written, dict):
        raise CannotRepair("no_calculation_in_lesson")
    variant, refused = _validated_calculation_variant(written)
    if variant is None:
        raise CannotRepair(refused or "unusable_reply")
    if not ends_at_answer(variant):
        raise CannotRepair("steps_pass_the_answer")
    wrong = await unanswered(gateway, lesson, segment, actor_id, variant, section, nearby)
    if wrong:
        raise CannotRepair(wrong)
    if not await sound(gateway, lesson, segment, actor_id, variant, f"{section}\n\n{nearby}"):
        raise CannotRepair("steps_did_not_agree")
    if not _deliverable(variant):
        raise CannotRepair("unusable_reply")
    after = snapshot(segment)
    after.update(
        calculation_variant=variant,
        available_modalities=[ContentModality.INTERACTIVE.value],
        review_reasons=[
            reason
            for reason in segment.review_reasons or []
            if not reason.startswith("calculation_")
        ],
    )
    stored: list[dict[str, Any]] = json.loads(json.dumps([after], default=str))
    return stored


def faithful(source: str, bodies: Sequence[str]) -> str | None:
    """Why the rewrite is not the source said again, or None when it is."""

    wrote = "\n".join(bodies)
    old, new = content_words(source), content_words(wrote)
    if not old or not new:
        return "text_not_kept"
    have, came = set(new), set(old)
    if sum(word in have for word in old) / len(old) < KEPT_WORDS:
        return "text_not_kept"
    if sum(word in came for word in new) / len(new) < GROUNDED_WORDS:
        return "text_made_up"
    if set(_FIGURE.findall(wrote)) - set(_FIGURE.findall(source)):
        return "figures_made_up"
    return None


async def write_sections(
    parser: Any, lesson: Any, segment: Any, actor_id: UUID
) -> list[dict[str, Any]]:
    """The section's raw text written as sections, as an upload writes them."""

    from nevo.content_parsing import service as parsing
    from nevo.content_parsing.calculation_answer import add_missing_answers
    from nevo.content_parsing.delivery import validated_delivery
    from nevo.lesson_review.service import _lesson_safety_context

    if len(segment.body.split()) < MIN_RAW_WORDS:
        raise CannotRepair("too_little_text")
    if len(segment.body) > MAX_RAW_CHARACTERS:
        raise CannotRepair("too_much_text")
    gateway = parser._ai_gateway
    payload = await _ask(
        gateway,
        lesson,
        segment,
        actor_id,
        parsing.PROMPT_NAME,
        {
            "lesson_title": lesson.title,
            "source_type": lesson.source_type.value,
            "chunk_number": "1",
            "chunk_count": "1",
            "source_text": segment.body,
        },
        tokens=parsing.PARSE_OUTPUT_TOKENS,
        seconds=parsing.PARSE_TIMEOUT_SECONDS,
        model=parsing._parse_model(),
    )
    context = _lesson_safety_context(lesson, segment, review_status="generation_pending_review")
    try:
        parsing._mark_source_authorship(payload, segment.body)
        parsing._drop_unusable_questions(payload)
        await add_missing_answers(
            payload,
            gateway=gateway,
            requester_user_id=actor_id,
            lesson_safety_context=context,
        )
        found = [
            item
            for item in parsing._segments_from_payload_list(payload, sequence_offset=0)
            if not parsing._is_wrapup(item.title)
        ]
    except (ValueError, TypeError, KeyError) as error:
        raise CannotRepair("unusable_reply") from error
    if not 1 <= len(found) <= MAX_NEW_SECTIONS:
        raise CannotRepair("unusable_reply")
    unfaithful = faithful(segment.body, [item.body for item in found])
    if unfaithful:
        raise CannotRepair(unfaithful)
    sections = []
    for item in found:
        variant = item.calculation_variant
        if variant is not None and not (
            ends_at_answer(variant)
            and not await unanswered(
                gateway,
                lesson,
                segment,
                actor_id,
                variant,
                f"{item.title or ''}\n{item.body}".strip(),
                segment.body,
            )
            and await sound(gateway, lesson, segment, actor_id, variant, segment.body)
        ):
            variant = None
        # Asked for once the repair is applied, as an upload asks (``media``).
        media = [
            kind.value
            for kind in (ContentModality.AUDIO, ContentModality.VISUAL)
            if (kind == ContentModality.AUDIO and item.audio_variant)
            or (kind == ContentModality.VISUAL and kind in item.available_modalities)
        ]
        item = replace(
            item,
            calculation_variant=variant,
            audio_variant=None,
            visual_variant=None,
            available_modalities=tuple(
                kind
                for kind in item.available_modalities
                if kind not in {ContentModality.AUDIO, ContentModality.VISUAL}
            ),
        )
        try:
            item = validated_delivery(parsing._normalize_segment(item))
        except (ValueError, TypeError, KeyError) as error:
            raise CannotRepair("unusable_reply") from error
        item = await parser._generate_segment_depth(
            item, [], requested_by_user_id=actor_id, lesson_safety_context=context
        )
        sections.append(
            {
                **{name: getattr(item, name) for name in COLUMNS},
                "media": media,
                "content_type": item.content_type.value,
                "available_modalities": [kind.value for kind in item.available_modalities],
                "comprehension_checkpoints": list(item.comprehension_checkpoints),
                "review_reasons": list(item.review_reasons),
            }
        )
    stored: list[dict[str, Any]] = json.loads(json.dumps(sections, default=str))
    return stored


# --- applying and undoing ----------------------------------------------------


def snapshot(segment: Any) -> dict[str, Any]:
    """The section's own columns, as JSON."""

    kept: dict[str, Any] = json.loads(
        json.dumps(
            {
                **{name: getattr(segment, name) for name in COLUMNS},
                "content_type": segment.content_type.value,
                "concept_id": str(segment.concept_id) if segment.concept_id else None,
            },
            default=str,
        )
    )
    return kept


def _write_steps(segment: LessonSegment, columns: dict[str, Any]) -> None:
    """The columns a calculation's repair owns; the rest may have moved on."""

    for name in ("calculation_variant", "available_modalities", "review_reasons"):
        setattr(segment, name, columns.get(name))


def _write_columns(segment: LessonSegment, columns: dict[str, Any]) -> None:
    for name in COLUMNS:
        setattr(segment, name, columns.get(name))
    segment.content_type = LessonContentType(columns["content_type"])
    segment.reading_chunks = reading_chunks(segment.segment_key, segment.body)


async def _bind_concepts(session: AsyncSession, lesson: Lesson, segment: LessonSegment) -> None:
    """Each check and the section itself named to a concept, as an upload does."""

    from nevo.api.lesson_contracts import checkpoint_payloads
    from nevo.content_parsing.repositories import _own_lesson_scope

    async def concept(name: str) -> UUID:
        found = await session.scalar(
            select(Concept.id)
            .where(
                Concept.school_id == lesson.school_id,
                _own_lesson_scope(lesson.school_id, lesson.id),
                Concept.name == name,
                Concept.subject == lesson.subject,
            )
            .limit(1)
        )
        if found is not None:
            return found
        made = Concept(
            id=uuid4(),
            school_id=lesson.school_id,
            lesson_id=lesson.id,
            name=name,
            subject=lesson.subject,
            source="lesson_parser",
            curriculum_position=0,
        )
        session.add(made)
        await session.flush()
        return made.id

    own = (segment.title or lesson.title).strip()
    checks: list[dict[str, Any]] = []
    for index, check in enumerate(segment.comprehension_checkpoints or [], start=1):
        concept_id = await concept(str(check.get("conceptName") or own).strip())
        checks.extend(
            checkpoint_payloads(
                [
                    {
                        **check,
                        # Ids are unique in a lesson, and this part was numbered alone.
                        "id": f"{segment.segment_key}-check-{index}",
                        "conceptId": str(concept_id),
                    }
                ],
                segment_key=f"{segment.segment_key}-{index}",
                concept_id=concept_id,
            )
        )
    segment.comprehension_checkpoints = checks
    segment.concept_id = UUID(str(checks[0]["conceptId"])) if checks else await concept(own)


async def _redo_key_points(session: AsyncSession, segments: Sequence[LessonSegment]) -> None:
    from nevo.content_parsing.repositories import _add_key_points

    await session.execute(
        delete(LessonKeyPoint).where(
            LessonKeyPoint.segment_id.in_([segment.id for segment in segments])
        )
    )
    for segment in segments:
        _add_key_points(session, segment)


async def _sections(session: AsyncSession, lesson_id: UUID) -> list[LessonSegment]:
    return list(
        await session.scalars(
            select(LessonSegment)
            .where(LessonSegment.lesson_id == lesson_id)
            .order_by(LessonSegment.sequence_order)
            .with_for_update()
        )
    )


async def _recount(session: AsyncSession, lesson: Lesson, sections: list[LessonSegment]) -> None:
    from nevo.api.segment_edits import _renumber

    await _renumber(session, lesson.id, sections)
    lesson.segment_count = len(sections)
    lesson.review_segment_count = sum(1 for item in sections if item.needs_review)


def with_parts(structure: Any, key: str, title: str | None, added: list[str]) -> Any:
    """An upload's structure naming ``added`` wherever it names ``key``.

    Confirming an upload rebuilds the lesson from this structure, and drops a
    section it does not name.
    """

    if isinstance(structure, dict):
        changed = {name: with_parts(value, key, title, added) for name, value in structure.items()}
        if changed.get("segmentKey") == key and "title" in changed:
            changed["title"] = title
        return changed
    if isinstance(structure, list):
        if key in structure:
            at = structure.index(key) + 1
            return [*structure[:at], *added, *structure[at:]]
        return [with_parts(value, key, title, added) for value in structure]
    return structure


def without_parts(structure: Any, removed: set[str]) -> Any:
    if isinstance(structure, dict):
        return {name: without_parts(value, removed) for name, value in structure.items()}
    if isinstance(structure, list):
        return [
            without_parts(value, removed)
            for value in structure
            if not (isinstance(value, str) and value in removed)
        ]
    return structure


async def _uploads(session: AsyncSession, lesson_id: UUID) -> list[UploadJob]:
    return list(
        await session.scalars(
            select(UploadJob)
            .where(UploadJob.structure["lessonId"].astext == str(lesson_id))
            .with_for_update()
        )
    )


async def _lapse(
    session: AsyncSession, repair: LessonRepair, lesson: Lesson, ids: list[UUID]
) -> None:
    """In a school, what a teacher signed off before the change needs a fresh look."""

    if lesson.school_id is None:
        return
    from nevo.api.lesson_review import _invalidate_signoffs
    from nevo.api.segment_edits import _lapse_review

    if repair.kind == RAW_TEXT:
        await _lapse_review(session, lesson.id, *ids)
    else:
        await _invalidate_signoffs(session, lesson.id, "calculation_parts")


async def _held(session: AsyncSession, repair: LessonRepair) -> tuple[Lesson, LessonSegment]:
    segment = await session.get(LessonSegment, repair.segment_id)
    lesson = await session.get(Lesson, segment.lesson_id, with_for_update=True) if segment else None
    if segment is None or lesson is None:
        raise RepairConflict("section_changed")
    await session.refresh(segment, with_for_update=True)
    return lesson, segment


async def apply(session: AsyncSession, repair: LessonRepair, *, now: datetime) -> None:
    """Put the written sections in place. The caller commits."""

    from nevo.content_parsing.deferred_media import ask_for_media
    from nevo.me.own_versions import approve_own_versions

    lesson, segment = await _held(session, repair)
    current, written_from = snapshot(segment), repair.before or {}
    if not repair.after or any(
        current[name] != written_from.get(name)
        for name in ("title", "body", "calculation_variant", "comprehension_checkpoints")
    ):
        raise RepairConflict("section_changed")
    blocked = await blocked_by(session, repair.kind, [segment.id], lesson)
    if blocked:
        raise RepairConflict(blocked)
    # As it is now, so an undo gives back what a teacher approved since.
    repair.before = current
    first, *more = repair.after
    changed = [segment]
    if repair.kind == CALCULATION:
        _write_steps(segment, first)
    else:
        _write_columns(segment, first)
    if repair.kind == RAW_TEXT:
        sections = await _sections(session, lesson.id)
        last = max(item.sequence_order for item in sections)
        for number, columns in enumerate(more, start=1):
            new = LessonSegment(
                id=uuid4(),
                lesson_id=lesson.id,
                parse_run_id=segment.parse_run_id,
                segment_key=f"{segment.segment_key[:90]}-repair-{number}-{uuid4().hex[:6]}",
                module_id=segment.module_id,
                sequence_order=last + number,
            )
            _write_columns(new, columns)
            session.add(new)
            changed.append(new)
        for item in changed:
            await _bind_concepts(session, lesson, item)
        await session.flush()
        await _redo_key_points(session, changed)
        at = next(i for i, item in enumerate(sections) if item.id == segment.id)
        await _recount(session, lesson, [*sections[: at + 1], *changed[1:], *sections[at + 1 :]])
        for item, columns in zip(changed, repair.after, strict=True):
            asked = columns.get("media")
            wanted = {str(kind) for kind in asked} if isinstance(asked, list) else set()
            await ask_for_media(session, item, wanted, lesson.created_by_user_id)
        for upload in await _uploads(session, lesson.id):
            upload.structure = with_parts(
                upload.structure,
                segment.segment_key,
                segment.title,
                [item.segment_key for item in changed[1:]],
            )
    if lesson.school_id is None:
        approve_own_versions(changed, lesson.created_by_user_id, now)
    await _lapse(session, repair, lesson, [item.id for item in changed])
    repair.added_segment_ids = [str(item.id) for item in changed[1:]]
    repair.status, repair.note, repair.finished_at = "repaired", None, now


async def undo(session: AsyncSession, repair: LessonRepair, *, now: datetime) -> None:
    """Put back what was there. Refused once a learner has worked on it."""

    if repair.status != "repaired" or repair.before is None:
        raise RepairConflict("repair_not_applied")
    lesson, segment = await _held(session, repair)
    added = [UUID(item) for item in repair.added_segment_ids]
    if repair.after and segment.body != repair.after[0]["body"]:
        raise RepairConflict("section_changed")
    blocked = await blocked_by(session, repair.kind, [segment.id, *added], lesson)
    if blocked:
        raise RepairConflict(blocked)
    if repair.kind == CALCULATION:
        _write_steps(segment, repair.before)
    else:
        _write_columns(segment, repair.before)
        concept_id = repair.before.get("concept_id")
        segment.concept_id = UUID(str(concept_id)) if concept_id else None
        keys = set(
            await session.scalars(
                select(LessonSegment.segment_key).where(LessonSegment.id.in_(added))
            )
        )
        await session.execute(delete(LessonSegment).where(LessonSegment.id.in_(added)))
        await session.flush()
        for upload in await _uploads(session, lesson.id):
            upload.structure = with_parts(
                without_parts(upload.structure, keys), segment.segment_key, segment.title, []
            )
        await _redo_key_points(session, [segment])
        await _recount(session, lesson, await _sections(session, lesson.id))
    await _lapse(session, repair, lesson, [segment.id])
    repair.status, repair.added_segment_ids, repair.decided_at = "undone", [], now


# --- the worker --------------------------------------------------------------


async def _claim(
    sessions: async_sessionmaker[AsyncSession], lesson_id: UUID | None, limit: int, now: datetime
) -> list[UUID]:
    async with sessions.begin() as session:
        await session.execute(
            update(LessonRepair)
            .where(LessonRepair.status == "working", LessonRepair.started_at < now - CLAIM)
            .values(status="waiting")
        )
        query = (
            select(LessonRepair)
            .where(
                LessonRepair.status == "waiting",
                LessonRepair.kind.in_(FAULTS),
                # Once a sweep: an outage is not tried again until the next.
                or_(LessonRepair.started_at.is_(None), LessonRepair.started_at < now),
            )
            # Ones that met an outage go behind ones never looked at.
            .order_by(LessonRepair.started_at.asc().nulls_first(), LessonRepair.found_at.desc())
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        if lesson_id is not None:
            query = query.where(LessonRepair.lesson_id == lesson_id)
        rows = list(await session.scalars(query))
        for row in rows:
            row.status, row.started_at = "working", now
        return [row.id for row in rows]


async def _settle(
    sessions: async_sessionmaker[AsyncSession], repair_id: UUID, status: str, note: str | None
) -> str:
    async with sessions.begin() as session:
        row = await session.get(LessonRepair, repair_id, with_for_update=True)
        if row is not None:
            row.status, row.note = status, note
            if status != "waiting":
                row.finished_at = datetime.now(UTC)
    return status


async def repair_one(
    sessions: async_sessionmaker[AsyncSession], parser: Any, repair_id: UUID
) -> str:
    """Try one claimed repair; the status it ends with."""

    async with sessions() as session:
        repair = await session.get(LessonRepair, repair_id)
        segment = await session.get(LessonSegment, repair.segment_id) if repair else None
        lesson = await session.get(Lesson, segment.lesson_id) if segment else None
        if repair is None or segment is None or lesson is None:
            return "failed"
        kind, own = repair.kind, lesson.school_id is None
        faulty = (
            RAW_TEXT_REASON in (segment.review_reasons or [])
            if kind == RAW_TEXT
            else segment.calculation_variant is None
        )
        blocked = await blocked_by(session, kind, [segment.id], lesson)
        nearby = "\n\n".join(
            f"{item.title or ''}\n{item.body}".strip()
            for item in await session.scalars(
                select(LessonSegment)
                .where(
                    LessonSegment.lesson_id == lesson.id,
                    LessonSegment.id != segment.id,
                    LessonSegment.sequence_order.between(
                        segment.sequence_order - 3, segment.sequence_order + 1
                    ),
                )
                .order_by(LessonSegment.sequence_order)
            )
        )[-CONTEXT_CHARACTERS:]
    if not faulty:
        return await _settle(sessions, repair_id, "dismissed", "already_repaired")
    if blocked:
        return await _settle(sessions, repair_id, "dismissed", blocked)
    before = snapshot(segment)
    actor_id = lesson.created_by_user_id
    try:
        after = (
            await write_sections(parser, lesson, segment, actor_id)
            if kind == RAW_TEXT
            else await write_calculation(parser._ai_gateway, lesson, segment, nearby, actor_id)
        )
        async with sessions.begin() as session:
            repair = await session.get(LessonRepair, repair_id, with_for_update=True)
            if repair is None:
                return "failed"
            repair.before, repair.after = before, after
            if own:
                await apply(session, repair, now=datetime.now(UTC))
            else:
                repair.status, repair.note = "proposed", None
                repair.finished_at = datetime.now(UTC)
            return repair.status
    except CannotRepair as error:
        return await _settle(sessions, repair_id, "failed", str(error)[:80])
    except RepairConflict as error:
        return await _settle(sessions, repair_id, "dismissed", str(error)[:80])
    except SafetyBlocked:
        return await _settle(sessions, repair_id, "failed", "held_by_safety_check")
    except (AiGatewayError, TimeoutError):
        async with sessions.begin() as session:
            repair = await session.get(LessonRepair, repair_id, with_for_update=True)
            if repair is None:
                return "failed"
            repair.tries += 1
            spent = repair.tries >= MAX_TRIES
            repair.status, repair.note = "failed" if spent else "waiting", "ai_unavailable"
            return repair.status
    except Exception:
        logger.exception("Lesson repair failed repair=%s", repair_id)
        return await _settle(sessions, repair_id, "failed", "unexpected_error")


async def _extras(
    sessions: async_sessionmaker[AsyncSession],
    gateway: Any,
    lesson_id: UUID,
    actor_id: UUID,
    kinds: set[str],
) -> None:
    """What the new steps and sections carry, each adding only what is missing.

    Checks and Practice only for a lesson whose text was rewritten, which
    nobody has started: an old lesson does not gain them for one calculation.
    """

    from nevo.content_parsing.calculation_support import add_calculation_support
    from nevo.content_parsing.check_help import add_check_help
    from nevo.content_parsing.practice import add_practice

    writers: list[Callable[..., Awaitable[Any]]] = [add_calculation_support]
    if RAW_TEXT in kinds:
        writers += [add_check_help, add_practice]
    try:
        async with asyncio.timeout(EXTRAS_SECONDS):
            for write in writers:
                await write(sessions, gateway, lesson_id, actor_id)
    except Exception:
        logger.warning("Extras after repair not added lesson=%s", lesson_id, exc_info=True)


async def sweep(
    sessions: async_sessionmaker[AsyncSession],
    parser: Any,
    *,
    lesson_id: UUID | None = None,
    extras: bool = True,
    alert: Alert | None = None,
) -> Swept:
    """Find, repair and record: one lesson's faults, or the next few anywhere.

    ``extras`` is false for a new upload, whose own extras come next.
    """

    now = datetime.now(UTC)
    async with sessions.begin() as session:
        found = await find_faults(session, lesson_id=lesson_id, now=now)
    limit = asyncio.Semaphore(AT_ONCE)
    deadline = now + SWEEP_BUDGET

    async def one(repair_id: UUID) -> str:
        async with limit:
            if datetime.now(UTC) > deadline:
                return await _settle(sessions, repair_id, "waiting", None)
            return await repair_one(sessions, parser, repair_id)

    # Sections of one lesson take the lesson's lock in turn when applied. One
    # left alone costs nothing, so it does not use up a place in the sweep.
    ended: list[tuple[UUID, str]] = []
    while (left := PER_SWEEP - sum(status != "dismissed" for _, status in ended)) > 0:
        claimed = await _claim(sessions, lesson_id, left, now)
        if not claimed:
            break
        ended += zip(claimed, await asyncio.gather(*map(one, claimed)), strict=True)
    statuses = [status for _, status in ended]
    repaired = [repair_id for repair_id, status in ended if status == "repaired"]
    if repaired and extras:
        async with sessions() as session:
            kinds: dict[tuple[UUID, UUID], set[str]] = {}
            for key, owner, kind in await session.execute(
                select(Lesson.id, Lesson.created_by_user_id, LessonRepair.kind)
                .join(LessonRepair, LessonRepair.lesson_id == Lesson.id)
                .where(LessonRepair.id.in_(repaired))
            ):
                kinds.setdefault((key, owner), set()).add(kind)
        await asyncio.gather(
            *(
                _extras(sessions, parser._ai_gateway, key, owner, found_kinds)
                for (key, owner), found_kinds in kinds.items()
            )
        )
    if alert is not None:
        await tell_of_recurring(sessions, alert, now=now)
    result = Swept(
        found=found,
        **{
            name: statuses.count(name)
            for name in ("repaired", "proposed", "failed", "waiting", "dismissed")
        },
    )
    logger.info("Lesson repair lesson=%s %s", lesson_id, result)
    return result


async def tell_of_recurring(
    sessions: async_sessionmaker[AsyncSession], alert: Alert, *, now: datetime
) -> int:
    """Tell support of a cause new in several lessons: repairs can hide a bug."""

    async with sessions.begin() as session:
        fresh = (
            LessonRepair.kind.in_(FAULTS),
            LessonRepair.told_at.is_(None),
            LessonRepair.found_at >= now - RECURRING_WINDOW,
        )
        recent = (*fresh, Lesson.created_at >= now - RECURRING_WINDOW)
        lessons = func.count(func.distinct(LessonRepair.lesson_id))
        causes = (
            await session.execute(
                select(LessonRepair.cause, lessons, func.count(LessonRepair.id))
                .join(Lesson, Lesson.id == LessonRepair.lesson_id)
                .where(*recent)
                .group_by(LessonRepair.cause)
                .having(lessons >= RECURRING_LESSONS)
            )
        ).all()
        for cause, _, _ in causes:
            await session.execute(
                update(LessonRepair).where(*fresh, LessonRepair.cause == cause).values(told_at=now)
            )
    for cause, lesson_count, sections in causes:
        await alert(
            f"The same lesson fault keeps coming back: {cause}",
            [
                f"{sections} sections in {lesson_count} lessons made in the last 7 days.",
                "The repair worker is handling what it can, but the cause needs fixing.",
                "The ops page Lesson repairs lists them.",
            ],
        )
    return len(causes)
