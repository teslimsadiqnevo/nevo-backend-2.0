import hashlib
import json
import os
import re
from datetime import datetime
from typing import Annotated, Literal
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    computed_field,
    field_validator,
    model_serializer,
    model_validator,
)
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.ai_gateway.safety import POLICY_VERSION
from nevo.content_parsing.chunks import reading_chunks as reading_chunks
from nevo.content_parsing.numerals import NumeralResponse, numeral_payloads
from nevo.content_parsing.term_places import placed
from nevo.domain.intelligence.vocabulary import LessonContentType, ManipulativeKind

ScalarAnswer = str | int | float | bool


def marking_key_version(question: dict[str, object]) -> str:
    material = {
        "id": str(question.get("id")),
        "answerType": question.get("answerType"),
        "answerKey": question.get("answerKey"),
        "acceptedAnswers": question.get("acceptedAnswers") or [],
    }
    return hashlib.sha256(json.dumps(material, sort_keys=True, default=str).encode()).hexdigest()


class UnclassifiableQuestionError(ValueError):
    """A question cannot be published without a usable renderer and answer."""

    def __init__(self, message, *, question_label=None):
        self.question_label = question_label
        super().__init__(message + (f' Question: "{question_label}".' if question_label else ""))


#: The question types the student app can actually put in front of a child.
#:
#: Narrower than what this module will render, and that gap is a real bug
#: rather than a nicety. Heat Transfer had four checks a teacher read and
#: approved; the class saw one. The other three were valid here, passed
#: review, and were then dropped by the app at delivery with nothing said to
#: anybody - the teacher believed she had approved four questions that no
#: child was ever asked.
#:
#: So "valid" and "deliverable" are now two different tests. This is the
#: second one, and it is deliberately one place: when the app learns to
#: render another type, widening this set is the whole change.
#:
#: Lydia's ruling, 9 November: single choice with two or more options.
APP_DELIVERABLE_ANSWER_TYPES = frozenset({"single_choice"})

#: A choice with one option is not a choice.
MIN_CHOICE_OPTIONS = 2


def app_can_deliver(question: object) -> bool:
    """Whether the student app can ask this question as it stands.

    Takes an already-rendered question, so answerType and options are in the
    shape the app receives rather than whatever the model wrote.
    """
    if not isinstance(question, dict):
        return False
    if question.get("answerType") not in APP_DELIVERABLE_ANSWER_TYPES:
        return False
    options = question.get("options")
    if not isinstance(options, list) or len(options) < MIN_CHOICE_OPTIONS:
        return False
    # An option a child cannot be shown or cannot be marked against is not an
    # option, so a malformed list does not count towards the two.
    usable = [
        option
        for option in options
        if isinstance(option, dict) and option.get("value") is not None and option.get("label")
    ]
    if len(usable) < MIN_CHOICE_OPTIONS:
        return False
    key = question.get("answerKey")
    keys = key if isinstance(key, list) else [key]
    values = {option["value"] for option in usable}
    return bool(keys) and all(item in values for item in keys)


#: Fields a model uses when it writes a label as an object instead of a
#: string, in the order we would rather read them.
_LABEL_TEXT_FIELDS = ("text", "label", "caption", "value", "name", "title")


def label_text(item: object) -> str:
    """The words on a scaffold label, whatever shape the model wrote it in.

    A label is supposed to be a string. When the model returns an object -
    {"id": "label_total", "position": "top", "text": "Total: 120 units ..."} -
    calling str() on it rendered the whole Python dict, and in Speed segment 4
    a child read:

        {'id': 'label_total', 'position': 'top', 'text': 'Total: 120 units
        divided into 2 groups of 60'}

    Applied at the read as well as the write, so the lessons already carrying
    a dict repr show the words rather than the code.
    """
    if isinstance(item, dict):
        for field in _LABEL_TEXT_FIELDS:
            found = item.get(field)
            if isinstance(found, str) and found.strip():
                return " ".join(found.split())
        # An object with nothing readable in it is not a label. Dropped rather
        # than rendered, because a child reading "{}" is worse than a picture
        # with one fewer label on it.
        return ""
    if item is None or isinstance(item, (list, tuple, set, bool)):
        return ""
    text = str(item).strip()
    # A string that is itself a dict repr, which is what got stored while the
    # write side was stringifying objects.
    if text.startswith("{") and text.endswith("}"):
        import ast

        try:
            parsed = ast.literal_eval(text)
        except (ValueError, SyntaxError):
            return ""
        return label_text(parsed) if isinstance(parsed, dict) else ""
    return " ".join(text.split())


def safety_reviewed_visual(value):
    return (
        value
        if isinstance(value, dict) and value.get("safetyPolicyVersion") == POLICY_VERSION
        else None
    )


def is_practice_question(segment):
    content_type = getattr(segment.content_type, "value", segment.content_type)
    return content_type == LessonContentType.PRACTICE_QUESTION.value


def student_modalities(segment):
    available = []
    if segment.body:
        available.append("text")
    if (segment.audio_variant or {}).get("audioUrl"):
        available.append("audio")
    if (
        not is_practice_question(segment)
        and safety_reviewed_visual(segment.visual_variant)
        and segment.visual_variant.get("imageUrl")
    ):
        available.append("visual")
    # An activity is part of the lesson, never Practice (Lydia, 24 Dec):
    # Practice is what a learner can finish on the screen in front of them, and
    # these ask for beakers, paper or a partner. The teacher's own words stay
    # in the section's text, and interactiveVariant is still sent.
    if segment.calculation_variant:
        available.append("interactive")
    declared = [value for value in (segment.available_modalities or []) if value in available]
    ordered = list(dict.fromkeys([*declared, *available]))
    return segment_modalities(segment.content_type, ordered, segment.calculation_variant)


def student_activity(segment):
    from nevo.content_parsing.activity import activity_for_delivery

    return activity_for_delivery(segment.interactive_variant, segment.body)


def mini_step_question_id(segment_id: UUID, step_id: UUID, mini_id: UUID):
    return f"mini-{uuid5(NAMESPACE_URL, f'{segment_id}:{step_id}:{mini_id}').hex}"


def approved_calculation_support(step):
    if not isinstance(step, dict) or step.get("supportReviewStatus") != "approved":
        return False
    try:
        UUID(str(step["supportApprovedBy"]))
        datetime.fromisoformat(str(step["supportApprovedAt"]))
    except (KeyError, TypeError, ValueError):
        return False
    return True


def calculation_for_delivery(value, *, for_teacher=False, segment_id: UUID | None = None):
    if not isinstance(value, dict):
        return value
    result = dict(value)
    steps = []
    for raw in value.get("steps", []):
        step = dict(raw)
        if not for_teacher:
            approved_support = approved_calculation_support(step)
            step.pop("supportApprovedBy", None)
            step.pop("supportApprovedAt", None)
            step.pop("pendingParts", None)
            if step.pop("partsReviewStatus", None) == "pending_review":
                step.pop("parts", None)
            step.pop("supportReviewStatus", None)
            if not approved_support:
                step.pop("conceptExplanation", None)
                step.pop("miniSteps", None)
            elif segment_id is not None:
                step["miniSteps"] = [
                    {
                        **mini,
                        "questionId": mini_step_question_id(
                            segment_id, step.get("stepId"), mini.get("id")
                        ),
                    }
                    for mini in step.get("miniSteps", [])
                ]
        steps.append(step)
    result["steps"] = steps
    return result


def segment_modalities(content_type, available, calculation):
    values = list(available or [])
    if content_type == "calculation":
        if calculation:
            return ["interactive"]
        return ["text", *(["audio"] if "audio" in values else [])]
    return values


def canonical_authorship(value: object) -> object:
    return {"person-authored": "person", "nevo-authored": "nevo"}.get(str(value), value)


Authorship = Annotated[Literal["person", "nevo"], BeforeValidator(canonical_authorship)]


class ReadingChunk(BaseModel):
    """A stable, ordered reading boundary generated from approved lesson text."""

    model_config = ConfigDict(populate_by_name=True)

    id: str
    sequence_order: int = Field(alias="sequenceOrder", ge=1)
    text: str
    start_offset: int = Field(alias="startOffset", ge=0)
    end_offset: int = Field(alias="endOffset", ge=0)


class ReadingGroup(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: str
    chunk_ids: list[str] = Field(alias="chunkIds")
    word_count: int = Field(alias="wordCount", ge=0)
    pause_after: bool = Field(default=False, alias="pauseAfter")


class CheckpointOption(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    value: ScalarAnswer
    label: str
    authored_by: Literal["person", "nevo"] = Field(default="nevo", alias="authoredBy")


class GuidedStepPrompt(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    id: str
    prompt: str
    answer_type: Literal["single_choice", "multiple_choice", "numeric", "boolean", "text"] = Field(
        alias="answerType"
    )
    options: list[CheckpointOption] = Field(default_factory=list)


class PaperWorkOffer(BaseModel):
    """Whether this item may be worked on paper, and what to tell the child.

    Declared, not merely set. An undeclared key is dropped by the response
    model on the way out - which is exactly how includedSegmentIds was
    computed for weeks and never reached the app (T10). The default is the
    safe direction: no offer, rather than offering working that the
    paper-work route would then refuse. T6.
    """

    model_config = ConfigDict(populate_by_name=True)
    allowed: bool = False
    #: The sentence shown to the child, or null when there is no offer.
    instruction: str | None = None
    #: Whether a teacher approved the steps that make this markable.
    requested_by_teacher: bool = Field(default=False, alias="requestedByTeacher")
    #: Why not, when not: check_not_approved, no_steps, steps_not_approved
    #: or steps_unmarkable. Null when it is allowed.
    unavailable_reason: str | None = Field(default=None, alias="unavailableReason")


class GuidedCheckStep(BaseModel):
    """A source-backed panel step; correctness is a comparison, never text inference."""

    model_config = ConfigDict(populate_by_name=True)
    id: str = Field(min_length=1, max_length=160)
    prompt: str = Field(min_length=1)
    answer_type: Literal["single_choice", "multiple_choice", "numeric", "boolean"] = Field(
        alias="answerType"
    )
    options: list[CheckpointOption] = Field(default_factory=list)
    answer_key: ScalarAnswer | list[ScalarAnswer] = Field(alias="answerKey")
    explanation: str | None = None
    reask_prompt: str | None = Field(default=None, alias="reaskPrompt", min_length=1)

    @model_validator(mode="before")
    @classmethod
    def canonical_choice(cls, value):
        return ComprehensionCheckpoint.canonical_choice_type(value)

    @model_validator(mode="after")
    def markable(self):
        keys = self.answer_key if isinstance(self.answer_key, list) else [self.answer_key]
        if not keys or any(key is None or key == "" for key in keys):
            raise ValueError("Guided steps need a held answer")
        if self.answer_type in {"single_choice", "multiple_choice"}:
            values = [option.value for option in self.options]
            if (
                len(values) < 2
                or len(set(map(str, values))) != len(values)
                or any(key not in values for key in keys)
            ):
                raise ValueError("Guided choice keys must match distinct options")
            if self.answer_type == "single_choice" and isinstance(self.answer_key, list):
                raise ValueError("Single choice needs one scalar answer")
            if self.answer_type == "multiple_choice" and not isinstance(self.answer_key, list):
                raise ValueError("Multiple choice needs an answer list")
        elif self.answer_type == "numeric":
            from nevo.content_parsing.answers import _number

            if _number(self.answer_key) is None:
                raise ValueError("Guided numeric step needs a numeric answer")
        elif not isinstance(self.answer_key, bool):
            raise ValueError("Guided boolean step needs true or false")
        return self


class ComprehensionCheckpoint(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    @model_validator(mode="before")
    @classmethod
    def canonical_choice_type(cls, value):
        if not isinstance(value, dict):
            return value
        value = dict(value)
        for field in ("answer_type", "answer_key"):
            canonical = {"answer_type": "answerType", "answer_key": "answerKey"}[field]
            if canonical not in value and field in value:
                value[canonical] = value[field]
        for field, canonical in (
            ("accepted_answers", "acceptedAnswers"),
            ("guided_questions", "guidedQuestions"),
            ("guided_steps", "guidedSteps"),
            ("guided_steps_review_status", "guidedStepsReviewStatus"),
        ):
            if canonical not in value and field in value:
                value[canonical] = value[field]
        if "options" not in value and isinstance(value.get("choices"), list):
            value["options"] = value["choices"]
        for field in ("acceptedAnswers", "guidedQuestions", "guidedSteps", "options"):
            if value.get(field) is None:
                value[field] = []
        key = value.get("answerKey", value.get("answer_key"))
        kind = value.get("answerType", value.get("answer_type"))
        if kind in {
            "selection",
            "choice",
            "select",
            "single_select",
            "multi_select",
            "pick_one",
            "pick_several",
            "pick_many",
            "single_answer",
            "multiple_answers",
        }:
            if value.get("options") and key is not None:
                kind = (
                    "multiple_choice" if isinstance(key, list) and len(key) > 1 else "single_choice"
                )
                value["answerType"] = kind
                if kind == "single_choice" and isinstance(key, list) and len(key) == 1:
                    value["answerKey"] = key[0]
        elif (
            kind
            not in {
                "single_choice",
                "multiple_choice",
                "text",
                "numeric",
                "boolean",
            }
            and value.get("options")
            and key is not None
        ):
            # The held answer shape is authoritative when model output invents
            # a renderer label such as "pick_several".
            value["answerType"] = (
                "multiple_choice" if isinstance(key, list) and len(key) > 1 else "single_choice"
            )
            if isinstance(key, list) and len(key) == 1:
                value["answerKey"] = key[0]
        if kind == "multiple_choice" and (
            isinstance(key, (str, int, float, bool)) or (isinstance(key, list) and len(key) == 1)
        ):
            value["answerType"] = "single_choice"
            value["answerKey"] = key[0] if isinstance(key, list) else key
        return value

    id: str
    mastery_level: Literal["knowledge", "application", "analysis"] | None = Field(
        default=None,
        alias="masteryLevel",
        description="Curriculum level assessed by this check; null means unestablished.",
    )
    mastery_level_authored_by: Literal["person", "nevo"] | None = Field(
        default=None,
        alias="masteryLevelAuthoredBy",
        description=(
            "An inferred level requires teacher review before it contributes "
            "level-specific evidence."
        ),
    )
    transfer_kind: Literal["application_a", "application_b", "comparison", "judgement"] | None = (
        Field(default=None, alias="transferKind")
    )
    transfer_context: str | None = Field(default=None, alias="transferContext")
    source_segment_id: UUID | None = Field(default=None, alias="sourceSegmentId")
    concept_id: UUID | None = Field(default=None, alias="conceptId")
    concept_name: str | None = Field(default=None, alias="conceptName")
    prompt: str
    answer_type: Literal["single_choice", "multiple_choice", "text", "numeric", "boolean"] = Field(
        default="text", alias="answerType"
    )
    options: list[CheckpointOption] = Field(default_factory=list)
    answer_key: ScalarAnswer | list[ScalarAnswer] | None = Field(default=None, alias="answerKey")
    accepted_answers: list[ScalarAnswer | list[ScalarAnswer]] = Field(
        default_factory=list, alias="acceptedAnswers", max_length=30
    )
    explanation: str | None = None
    hint: str | None = None
    guided_questions: list[str] = Field(default_factory=list, alias="guidedQuestions", max_length=5)
    guided_steps: list[GuidedCheckStep] = Field(
        default_factory=list, alias="guidedSteps", max_length=8
    )
    guided_steps_review_status: Literal["pending_review", "approved"] | None = Field(
        default=None, alias="guidedStepsReviewStatus"
    )
    teacher_reviewed: bool = Field(default=False, alias="teacherReviewed")
    #: Whether this item may be worked on paper. Set by the one renderer every
    #: player path goes through, including the offline package - a child
    #: working offline is the one most likely to be working on paper. T6.
    paper_work: PaperWorkOffer = Field(default_factory=PaperWorkOffer, alias="paperWork")

    #: The numbers in the prompt, for numerical support (S47). Derived.
    @computed_field  # type: ignore[prop-decorator]
    @property
    def numerals(self) -> list[NumeralResponse]:
        return numeral_payloads(self.prompt)

    @model_validator(mode="after")
    def unique_guided_steps(self):
        ids = [step.id for step in self.guided_steps]
        if len(ids) != len(set(ids)):
            raise ValueError("Guided step IDs must be unique within a question")
        return self

    text_density: float | None = Field(default=None, alias="textDensity", ge=0, le=1)
    position: str = "after_segment"
    #: How the check is put to the child. Decided here and not on the device:
    #: choosing it client-side would mean keeping a preferred modality against
    #: a child, which the first rule of the engine forbids. "spoken" means the
    #: prompt is read aloud, and ``promptAudioUrl`` carries the recording when
    #: one has been generated.
    format: Literal["text", "spoken"] = "text"
    prompt_audio_url: str | None = Field(default=None, alias="promptAudioUrl")
    authored_by: Literal["person", "nevo"] = Field(default="nevo", alias="authoredBy")


def _require_markable_checkpoint(question: ComprehensionCheckpoint, segment_key: str) -> None:
    """Renderer inference never makes a checkpoint eligible to gate by itself."""
    key = question.answer_key
    label = question.prompt[:160]
    if key is None or (isinstance(key, str) and not key.strip()):
        raise UnclassifiableQuestionError(
            f"Unmarkable question in {segment_key}: missing expected answer",
            question_label=label,
        )
    if question.answer_type in {"single_choice", "multiple_choice"}:
        keys = key if isinstance(key, list) else [key]
        options = [option.value for option in question.options]
        if (
            len(options) < 2
            or len(set(map(str, options))) != len(options)
            or not keys
            or (question.answer_type == "single_choice" and len(keys) != 1)
            or any(answer not in options for answer in keys)
        ):
            raise UnclassifiableQuestionError(
                f"Unmarkable choice question in {segment_key}", question_label=label
            )
    elif question.answer_type == "numeric":
        from nevo.content_parsing.answers import _number

        if _number(key) is None:
            raise UnclassifiableQuestionError("Unmarkable numeric question", question_label=label)
    elif question.answer_type == "boolean" and not isinstance(key, bool):
        raise UnclassifiableQuestionError("Unmarkable boolean question", question_label=label)
    elif question.answer_type == "text" and not isinstance(key, (str, int, float, bool)):
        raise UnclassifiableQuestionError("Unmarkable text question", question_label=label)


class DepthVariantBody(BaseModel):
    """One rewrite of a segment's text."""

    model_config = ConfigDict(populate_by_name=True)

    body: str = ""

    @field_validator("body")
    @classmethod
    def keep_list_paragraphs(cls, value: str) -> str:
        from nevo.content_parsing.chunks import numbered_paragraphs

        return numbered_paragraphs(value)

    review_status: Literal["approved", "pending"] = Field(default="pending", alias="reviewStatus")
    #: The safety policy the rewrite passed. Every reader and the /me
    #: automatic approval (ME-K24) require the current one. This model did
    #: not list it, so the check before saving dropped it from every rewrite:
    #: until 16 Dec no /me version was ever approved, and simplify and expand
    #: answered depth_unavailable on every /me lesson.
    safety_policy_version: str | None = Field(default=None, alias="safetyPolicyVersion")
    source_claims: list[str] = Field(default_factory=list, alias="sourceClaims")
    reviewed_by: UUID | None = Field(default=None, alias="reviewedBy")
    reviewed_by_name: str | None = Field(default=None, alias="reviewedByName")
    reviewed_at: datetime | None = Field(default=None, alias="reviewedAt")
    key_terms: list["KeyTerm"] = Field(default_factory=list, alias="keyTerms")
    equation_callouts: list["EquationCallout"] = Field(
        default_factory=list, alias="equationCallouts"
    )


async def depth_reviewer_names(session: AsyncSession, segments, school_id: UUID):
    """Resolve staff provenance in one school-scoped query, never trust saved names."""
    from sqlalchemy import select

    from nevo.db.models.account import User

    ids = set()
    for segment in segments:
        if not isinstance(segment.depth_variants, dict):
            continue
        for key in ("simplified", "expanded"):
            item = (segment.depth_variants or {}).get(key)
            if isinstance(item, dict) and item.get("reviewedBy"):
                try:
                    ids.add(UUID(str(item["reviewedBy"])))
                except (ValueError, TypeError):
                    continue
    if not ids:
        return {}
    users = await session.scalars(select(User).where(User.id.in_(ids), User.school_id == school_id))
    return {
        str(user.id): " ".join(part for part in (user.first_name, user.last_name) if part)
        for user in users
    }


def text_with_places(value: dict[str, object] | None) -> dict[str, object] | None:
    """The stored text variant with its key terms' places, for a raw payload."""
    terms = (value or {}).get("keyTerms")
    if not value or not isinstance(terms, list):
        return value
    return {**value, "keyTerms": placed(str(value.get("body") or ""), terms)}


def depth_payloads(values, text_variant, *, for_student=False, reviewer_names=None):
    """Source annotations survive a rewrite; pending backfills stay staff-only."""
    if not isinstance(values, dict):
        return None
    result = {"model": values.get("model")}
    source = TextVariant.model_validate(
        text_variant if isinstance(text_variant, dict) else {}
    ).model_dump(by_alias=True, mode="json")
    for key in ("simplified", "expanded"):
        item = values.get(key)
        if not isinstance(item, dict) or not item.get("body"):
            continue
        if for_student and (
            not depth_approved(item) or not depth_retains_key_terms(item, text_variant)
        ):
            continue
        body = DepthVariantBody.model_validate({"body": item["body"]}).body
        result[key] = {
            **item,
            "body": body,
            "reviewedByName": None
            if for_student
            else (reviewer_names or {}).get(str(item.get("reviewedBy"))),
            "keyTerms": placed(body, source.get("keyTerms") or []),
            "equationCallouts": source.get("equationCallouts") or [],
        }
    return result


def depth_retains_key_terms(value, text_variant):
    from nevo.content_parsing.depth import missing_key_terms

    if not isinstance(value, dict):
        return False
    terms = [
        str(item["term"])
        for item in (text_variant or {}).get("keyTerms", [])
        if isinstance(item, dict) and item.get("term")
    ]
    return not missing_key_terms(str(value.get("body") or ""), terms)


def depth_approved(value):
    return (
        isinstance(value, dict)
        and value.get("reviewStatus") == "approved"
        and bool(value.get("reviewedBy") and value.get("reviewedAt"))
        and value.get("safetyPolicyVersion") == POLICY_VERSION
    )


class DepthVariants(BaseModel):
    """The simpler and the longer version of a segment, written at parse time.

    Keyed by the adaptation engine's own action names, so a client that has a
    plan saying ``action: "simplify"`` reads ``depthVariants.simplified``
    without a lookup table. Either may be absent - the segment was too short
    to be worth rewriting, or the rewrite failed a check against the source.
    Absent means fall back to the segment's ``body``, which is always there.
    """

    model_config = ConfigDict(populate_by_name=True)

    simplified: DepthVariantBody | None = None
    expanded: DepthVariantBody | None = None
    #: Which model wrote them, for the teacher review screen and the audit.
    model: str | None = None


class TextVariant(BaseModel):
    """The text modality of a segment.

    ``body`` is the same string as the segment's own ``body`` - always, and
    enforced at parse time. They were independently settable, which meant the
    teacher's review screen and the student player could have shown different
    words and the approval gate would have been guarding the wrong one. There
    is one text; this is a view onto it for clients that read the variant
    rather than the segment.
    """

    model_config = ConfigDict(populate_by_name=True)

    body: str = Field(
        default="",
        description=(
            "Identical to the segment's body. One text, sent in both places so "
            "a client can read whichever shape suits it."
        ),
    )
    key_points: list[str] = Field(
        default_factory=list,
        alias="keyPoints",
        max_length=6,
        description=(
            "Highlights that sit beside the body, not a shorter retelling of "
            "it. A point that restates the whole body is dropped at parse "
            "time rather than shown twice."
        ),
    )
    key_terms: list["KeyTerm"] = Field(default_factory=list, alias="keyTerms", max_length=12)
    equation_callouts: list["EquationCallout"] = Field(
        default_factory=list,
        alias="equationCallouts",
        max_length=8,
    )
    authored_by: Literal["person", "nevo"] = Field(default="person", alias="authoredBy")
    key_point_authorship: list[Literal["person", "nevo"]] = Field(
        default_factory=list,
        alias="keyPointAuthorship",
    )

    @model_validator(mode="after")
    def place_key_terms(self) -> "TextVariant":
        for term, found in zip(
            self.key_terms, placed(self.body, [t.model_dump() for t in self.key_terms]), strict=True
        ):
            term.places = [TermPlace(**place) for place in found["places"]]
        return self

    @model_validator(mode="before")
    @classmethod
    def inherit_known_provenance(cls, value: object) -> object:
        if not isinstance(value, dict):
            return value
        item = dict(value)
        origin = canonical_authorship(item.get("authoredBy", item.get("authored_by", "person")))
        if origin not in ("person", "nevo"):
            return item
        for key, snake_key in (
            ("keyTerms", "key_terms"),
            ("equationCallouts", "equation_callouts"),
        ):
            actual_key = key if key in item else snake_key
            if isinstance(item.get(actual_key), list):
                item[actual_key] = [
                    {**child, "authoredBy": origin}
                    if isinstance(child, dict)
                    and canonical_authorship(
                        child.get("authoredBy", child.get("authored_by", origin))
                    )
                    not in ("person", "nevo")
                    else child
                    for child in item[actual_key]
                ]
        return item


class TermPlace(BaseModel):
    """One place a key term stands in the body: ``body.slice(start, end)``."""

    start: int = Field(ge=0)
    end: int = Field(ge=1)


class KeyTerm(BaseModel):
    """A term the child can inspect without leaving the segment."""

    term: str = Field(min_length=1, max_length=120)
    definition: str = Field(min_length=1, max_length=500)
    places: list[TermPlace] = Field(
        default_factory=list,
        description=(
            "Every place the term stands in the body beside it, in order, counted as "
            "JavaScript counts: body.slice(start, end). Whole words only, in any case, "
            "plurals included, never overlapping another term. Empty when the body "
            "does not use the word."
        ),
    )
    authored_by: Authorship = Field(default="nevo", alias="authoredBy")


class EquationCallout(BaseModel):
    """An equation kept separate from prose so it can be rendered accessibly.

    It is not guaranteed to be repeated in ``body``. Render this collection as
    its own accessible callout rather than searching the prose for a duplicate.
    """

    equation: str = Field(min_length=1, max_length=500)
    label: str | None = Field(default=None, max_length=160)
    authored_by: Authorship = Field(default="nevo", alias="authoredBy")


class VisualVariant(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    safety_policy_version: str | None = Field(default=None, alias="safetyPolicyVersion")

    type: Literal["ai_generated_image"] = "ai_generated_image"
    #: The image to render. WebP at the resolution it was drawn at, because
    #: these pictures carry small text and shrinking them costs a child the
    #: diagram.
    image_url: str = Field(alias="imageUrl")
    #: A much smaller copy of the same picture, for a card or a list, or to
    #: paint something before the full one arrives on a slow connection.
    #: Absent on images stored before this existed.
    preview_url: str | None = Field(default=None, alias="previewUrl")
    #: The display image's own dimensions, so a client can hold the space
    #: before the bytes land rather than reflowing the lesson around it.
    width: int = 0
    height: int = 0
    #: Bytes of the display image. Zero on anything stored before this
    #: existed, and on a cache hit where nothing was re-encoded.
    byte_size: int = Field(default=0, alias="byteSize")
    storage_path: str = Field(alias="storagePath")
    prompt: str
    provider: str
    reviewed_by: str | None = Field(default=None, alias="reviewedBy")
    review_attempts: int = Field(default=0, alias="reviewAttempts")
    generated_at: str = Field(alias="generatedAt")
    caption: str
    alt_text: str | None = Field(default=None, alias="altText")
    caption_authored_by: Literal["person", "nevo"] = Field(
        default="nevo", alias="captionAuthoredBy"
    )
    quality_validated: bool = Field(default=True, alias="qualityValidated")
    url_expires_in_seconds: int | None = Field(default=None, alias="urlExpiresInSeconds")


class AudioVariant(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    script: str
    audio_url: str = Field(alias="audioUrl")
    storage_path: str | None = Field(default=None, alias="storagePath")
    #: None when nothing measured it. Zero used to be sent for every
    #: narration, which reads as a silent clip rather than an unknown length.
    duration_ms: int | None = Field(default=None, alias="durationMs")
    provider: str
    voice: str | None = None
    format: Literal["mp3"] = "mp3"
    requires_authentication: bool = Field(default=False, alias="requiresAuthentication")
    url_expires_in_seconds: int | None = Field(default=None, alias="urlExpiresInSeconds")
    step_id: str | None = Field(default=None, alias="stepId")
    script_authored_by: Literal["person", "nevo", "record"] = Field(
        default="record", alias="scriptAuthoredBy"
    )


class InteractiveActivityStep(BaseModel):
    id: str = Field(min_length=1, max_length=120)
    instruction: str = Field(min_length=1, max_length=500)


class InteractiveActivityVariant(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    type: Literal["activity"] = "activity"
    title: str = "Try this activity"
    introduction: str | None = Field(
        default=None, description="Source context shown before the actionable steps, not a task."
    )
    safety: str | None = Field(
        default=None, description="Authored safety instructions; show before activity steps."
    )
    materials: list[str] = Field(default_factory=list, max_length=12)
    steps: list[InteractiveActivityStep] = Field(default_factory=list, max_length=12)
    in_progress: str | None = Field(
        default=None,
        alias="inProgress",
        description="Optional source-authored observation while working; omitted when absent.",
    )
    outcome: str | None = Field(
        default=None,
        description="Optional source-authored final observation; omitted when absent.",
    )

    @model_serializer(mode="wrap")
    def omit_absent_observations(self, handler):
        data = handler(self)
        for key in ("inProgress", "in_progress", "outcome", "safety"):
            if data.get(key) is None:
                data.pop(key, None)
        return data

    @model_validator(mode="before")
    @classmethod
    def require_activity_variant(cls, value: object) -> object:
        if isinstance(value, dict) and (
            value.get("type", "activity") != "activity"
            or ("prompt" in value and "steps" not in value)
        ):
            raise ValueError("A stored question must use the legacy question contract.")
        if isinstance(value, dict):
            from nevo.content_parsing.activity import activity_observations

            value = {
                **{
                    k: v
                    for k, v in value.items()
                    if k not in {"inProgress", "in_progress", "outcome"}
                },
                **activity_observations(value),
            }
        return value


class LegacyInteractiveQuestionVariant(BaseModel):
    """Stored question variants remain readable without inventing an activity."""

    model_config = ConfigDict(populate_by_name=True)

    type: str = "practice_problem"
    prompt: str = ""
    expected_interaction: str = Field(default="teacher_review", alias="expectedInteraction")
    options: list[CheckpointOption] = Field(default_factory=list)
    answer_key: ScalarAnswer | list[ScalarAnswer] | None = Field(default=None, alias="answerKey")
    accepted_answers: list[ScalarAnswer | list[ScalarAnswer]] = Field(
        default_factory=list, alias="acceptedAnswers", max_length=30
    )
    instructions: str | None = None

    @model_validator(mode="before")
    @classmethod
    def require_question_variant(cls, value: object) -> object:
        if isinstance(value, dict) and (
            value.get("type") == "activity" or "steps" in value or "prompt" not in value
        ):
            raise ValueError("An activity must use the activity contract.")
        return value


InteractiveVariant = InteractiveActivityVariant | LegacyInteractiveQuestionVariant


class CalculationHighlight(BaseModel):
    target: str = Field(
        description=(
            "Opaque renderer target emitted by the lesson, such as an equation token, "
            "scaffold mark or manipulative piece id. Match it only to an id carried by "
            "the same calculation; an unknown target is ignored rather than guessed."
        )
    )
    role: Literal["active", "source", "result"] = "active"


class CalculationEquationToken(BaseModel):
    """One addressable part of the equation line."""

    model_config = ConfigDict(populate_by_name=True)

    id: str = Field(min_length=1, max_length=160)
    text: str
    hidden_until_accepted: bool = Field(default=False, alias="hiddenUntilAccepted")


class CalculationMiniStep(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: str = Field(min_length=1, max_length=160)
    question_id: str | None = Field(default=None, alias="questionId")
    prompt: str = Field(min_length=1, max_length=500)
    input: Literal["tap", "choice", "number", "text"]
    answer: ScalarAnswer
    options: list[CheckpointOption] = Field(default_factory=list, max_length=8)
    accepted_answers: list[ScalarAnswer] = Field(
        default_factory=list, alias="acceptedAnswers", max_length=12
    )

    @model_validator(mode="after")
    def markable(self):
        if isinstance(self.answer, str) and not self.answer.strip():
            raise ValueError("A mini-step needs an answer")
        if self.input == "choice" and (
            len(self.options) < 2 or self.answer not in [option.value for option in self.options]
        ):
            raise ValueError("A choice mini-step needs options containing its answer")
        if self.input == "choice":
            from nevo.content_parsing.answers import normalise

            wrong = {
                normalise(value)
                for option in self.options
                if option.value != self.answer
                for value in (option.value, option.label)
            }
            if any(normalise(answer) in wrong for answer in self.accepted_answers):
                raise ValueError("Accepted answers cannot include a distractor")
        if self.input == "tap" and (
            isinstance(self.answer, bool) or not str(self.answer).isdigit() or int(self.answer) < 1
        ):
            raise ValueError("A tap mini-step needs a positive whole-number answer")
        return self


#: How one calculation step is set out on screen (S50). Separate from the
#: scaffold, which is a drawing beside the working, not the working itself.
CalculationLayout = Literal["table", "vertical", "equation", "grid", "formula"]
CALCULATION_LAYOUTS: frozenset[str] = frozenset(
    ("table", "vertical", "equation", "grid", "formula")
)
_LETTER = re.compile(r"[A-Za-z]")
_OPERAND = re.compile(r"\d+(?:\.\d+)?")


def step_layout(assembles: str, scaffold_kind: str | None) -> CalculationLayout:
    """The layout for a step nobody named one for.

    In order: an array scaffold is worked on a grid and a place-value one in
    a table; letters on either side of an equals sign make a formula; adding
    or taking away numbers of two or more digits is set out vertically, in
    columns; anything else is an equation on one line.
    """

    if scaffold_kind == "array":
        return "grid"
    if scaffold_kind == "place_value":
        return "table"
    text = assembles.replace("x", "*").replace("X", "*")
    if "=" in assembles and _LETTER.search(text):
        return "formula"
    left = assembles.split("=", 1)[0]
    operands = _OPERAND.findall(left)
    if (
        len(operands) >= 2
        and re.search(r"[+\-\u2212]", left)
        and not re.search(r"[*/\u00d7\u00f7xX]", left)
        and any(len(operand.split(".")[0]) >= 2 for operand in operands)
    ):
        return "vertical"
    return "equation"


class WorkingCell(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    row: int
    column: int


class CalculationWorking(BaseModel):
    """S78: what the table, vertical and grid layouts draw, as data.

    kind matches the step's layout. table: headers, rows and asked (the cell
    the step asks for, by zero-based row and column). vertical: operands
    stacked by place value, operator and askedPlace. grid: rowHeaders,
    columnHeaders, cells and asked. Null on a step without one: draw the
    equation card as before.
    """

    model_config = ConfigDict(populate_by_name=True)

    kind: Literal["table", "vertical", "grid"]
    headers: list[str] = Field(default_factory=list)
    rows: list[list[str]] = Field(default_factory=list)
    operands: list[str] = Field(default_factory=list)
    operator: str | None = None
    asked_place: Literal["thousands", "hundreds", "tens", "ones", "tenths", "hundredths"] | None = (
        Field(default=None, alias="askedPlace")
    )
    row_headers: list[str] = Field(default_factory=list, alias="rowHeaders")
    column_headers: list[str] = Field(default_factory=list, alias="columnHeaders")
    cells: list[list[str]] = Field(default_factory=list)
    asked: WorkingCell | None = None


class CalculationStep(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    step_id: str = Field(alias="stepId")
    step_number: int = Field(alias="stepNumber")
    prompt: str
    expected_input: Literal["selection", "numeric", "text", "drag"] = Field(alias="expectedInput")
    hint: str
    concept_explanation: str | None = Field(default=None, alias="conceptExplanation")
    #: How the step is set out: table, vertical, equation, grid or formula.
    #: Authored when the lesson gave one; otherwise derived by step_layout,
    #: so every delivered step has one. S50.
    layout: CalculationLayout | None = None
    #: S78: the working for table, vertical and grid; null otherwise.
    working: CalculationWorking | None = None
    #: S78: a note beside the line, in a child's words; null when none was given.
    note: str | None = Field(default=None, max_length=160)

    #: The numbers in the prompt, for numerical support (S47). Derived.
    @computed_field  # type: ignore[prop-decorator]
    @property
    def numerals(self) -> list[NumeralResponse]:
        return numeral_payloads(self.prompt)

    mini_steps: list[CalculationMiniStep] = Field(
        default_factory=list, alias="miniSteps", max_length=8
    )
    support_review_status: Literal["pending_review", "approved"] | None = Field(
        default=None, alias="supportReviewStatus"
    )
    parts: list[str] = Field(
        default_factory=list,
        max_length=8,
        description=(
            "Ordered, teacher-approved pieces revealed while this step is asked. "
            "Empty means pace the whole step."
        ),
    )
    #: What this one step is answered with, in the units the step asks for.
    #: The variant's own answer is the whole problem's total; a step inside a
    #: fraction scaffold might want a numerator, so mapping the total onto the
    #: last step would be wrong even when it looks right.
    answer: ScalarAnswer | None = None
    accepted_answers: list[ScalarAnswer] = Field(
        default_factory=list, alias="acceptedAnswers", max_length=30
    )
    #: What a selection or drag step offers. Empty for numeric and text, where
    #: the child types. Same shape as a checkpoint's options, so one renderer
    #: serves both.
    options: list[CheckpointOption] = Field(default_factory=list)
    #: What the answer is counted in - "naira", "years", "%" - when saying so
    #: makes the step answerable. Empty when the prompt already carries it.
    unit: str | None = None
    confirmation_text: str = Field(alias="confirmationText")
    visual_update: str = Field(alias="visualUpdate")
    equation_state: str = Field(
        alias="equationState",
        description=(
            "Compatibility snapshot of the equation after this step is accepted. "
            "Render assembles for the accepted-step update; use equationState only "
            "when an older lesson has no assembles value."
        ),
    )
    narration_audio: AudioVariant | None = Field(default=None, alias="narrationAudio")
    #: Renderer contract for SCRUM-177. These fields say what the child does
    #: and what appears in the equation after that one step; the client never
    #: derives either from the answer.
    input: Literal["tap", "choice", "number"]
    targets: list[ScalarAnswer] = Field(default_factory=list)
    tap_count: int | None = Field(default=None, alias="tapCount", ge=1)
    assembles: str
    required_characters: list[str] = Field(
        default_factory=list,
        alias="requiredCharacters",
        max_length=32,
        description=(
            "The exact non-digit keys the Nevo pad must add for this step, for "
            "example x, plus or minus. Empty means the standard numeric pad is sufficient."
        ),
    )
    equation_tokens: list[CalculationEquationToken] = Field(
        default_factory=list,
        alias="equationTokens",
        description="Addressable equation elements used by highlight targets.",
    )
    result_target_id: str = Field(
        alias="resultTargetId",
        description=(
            "The equation token that holds this step's answer. It is always marked "
            "hiddenUntilAccepted and has a result highlight."
        ),
    )
    #: Applied while this step is being asked. Once the answer is accepted,
    #: render ``assembles`` and move to the next step's highlights. ``target``
    #: is local to this calculation; an unknown one is ignored.
    highlights: list[CalculationHighlight] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def fill_renderer_contract(cls, value: object) -> object:
        if not isinstance(value, dict):
            return value
        item = dict(value)
        expected = str(item.get("expectedInput") or item.get("expected_input") or "")
        if not item.get("acceptedAnswers") and not item.get("accepted_answers"):
            item["acceptedAnswers"] = item.get("accepted") or []
        item.setdefault(
            "input",
            {"selection": "choice", "numeric": "number", "drag": "tap", "text": "choice"}.get(
                expected, "number"
            ),
        )
        options = item.get("options")
        # Legacy expression/hex steps were mislabelled as choices despite
        # carrying no options. They use the typed pad with explicit characters.
        if expected == "text" and not options and item.get("input") == "choice":
            item["input"] = "number"
        item.setdefault(
            "targets",
            [option.get("value") for option in options if isinstance(option, dict)]
            if isinstance(options, list)
            else [],
        )
        item.setdefault("assembles", item.get("equationState") or item.get("equation_state") or "")
        step_id = str(item.get("stepId") or item.get("step_id") or "step")
        answer = item.get("answer")
        if item.get("input") == "choice" and options:
            from nevo.content_parsing.answers import correct_choice_aliases

            item["acceptedAnswers"] = correct_choice_aliases(
                answer, options, item.get("acceptedAnswers") or item.get("accepted_answers") or []
            )
        if "requiredCharacters" not in item and "required_characters" not in item:
            typed = str(answer or "")
            item["requiredCharacters"] = list(
                dict.fromkeys(
                    character
                    for character in typed
                    if not character.isdigit() and not character.isspace()
                )
            )
        if item.get("input") == "number":
            required = item.get("requiredCharacters") or item.get("required_characters") or []
            item["requiredCharacters"] = list(
                dict.fromkeys(
                    [
                        *required,
                        *(
                            char
                            for char in str(answer or "")
                            if not char.isdigit() and not char.isspace()
                        ),
                    ]
                )
            )
        result_target_id = str(
            item.get("resultTargetId") or item.get("result_target_id") or f"{step_id}-result"
        )
        item["resultTargetId"] = result_target_id
        if "equationTokens" not in item and "equation_tokens" not in item:
            item["equationTokens"] = [
                {
                    "id": result_target_id,
                    "text": "" if answer is None else str(answer),
                    "hiddenUntilAccepted": True,
                }
            ]
        if item.get("input") == "tap" and "tapCount" not in item:
            numeric = [
                target
                for target in item.get("targets", [])
                if isinstance(target, int) and not isinstance(target, bool) and target > 0
            ]
            item["tapCount"] = numeric[0] if numeric else None
        if "highlights" not in item:
            item["highlights"] = [
                {"target": str(target), "role": "active"} for target in item.get("targets", [])
            ]
        highlights = list(item.get("highlights") or [])
        if not any(
            isinstance(highlight, dict)
            and highlight.get("target") == result_target_id
            and highlight.get("role") == "result"
            for highlight in highlights
        ):
            highlights.append({"target": result_target_id, "role": "result"})
        item["highlights"] = highlights
        return item

    @model_validator(mode="after")
    def unique_mini_steps(self):
        ids = [mini.id for mini in self.mini_steps]
        if len(ids) != len(set(ids)):
            raise ValueError("Mini-step IDs must be unique within a calculation step")
        return self


class ScaffoldImage(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    image_url: str | None = Field(default=None, alias="imageUrl")
    storage_path: str | None = Field(default=None, alias="storagePath")
    prompt: str | None = None
    caption: str | None = None


class Manipulative(BaseModel):
    """What a learner drags, and what it is made of.

    A step could already declare expectedInput "drag" and carried nothing to
    drag, so drag was refused on generated content - which is why the one
    place modalities layer rather than switch could not happen. The shape is
    deliberately small: a kind the client has a renderer for, how many pieces
    the whole is cut into, and how those pieces are laid out.
    """

    model_config = ConfigDict(populate_by_name=True)

    kind: ManipulativeKind = Field(
        description=(
            "Build-piece vocabulary: fraction_bar, counters, number_line, array or "
            "place_value. The drawing-only scaffold aliases bar and dots are accepted "
            "on input and normalised to fraction_bar and counters."
        )
    )
    #: How many equal pieces the whole is divided into - the denominator of a
    #: fraction bar, the columns of an array, the ticks on a number line.
    parts: int = Field(ge=1, le=100)
    #: How many rows those pieces are arranged in. One for a bar or a line;
    #: an array of twelve as 3x4 is three.
    rows: int = Field(default=1, ge=1, le=20)
    #: What each piece is called when a child reads it aloud, if naming them
    #: helps. Empty when the pieces need no label.
    labels: list[str] = Field(default_factory=list, max_length=100)
    piece_ids: list[str] = Field(
        default_factory=list,
        alias="pieceIds",
        description="Stable ids for the draggable pieces, in renderer order.",
    )

    @model_validator(mode="before")
    @classmethod
    def fill_piece_ids(cls, value: object) -> object:
        if not isinstance(value, dict):
            return value
        item = dict(value)
        item["kind"] = {"bar": "fraction_bar", "dots": "counters"}.get(
            str(item.get("kind")), item.get("kind")
        )
        if "pieceIds" not in item and "piece_ids" not in item:
            try:
                count = int(item.get("parts") or 0) * int(item.get("rows") or 1)
            except (TypeError, ValueError):
                count = 0
            item["pieceIds"] = [f"piece-{index}" for index in range(1, count + 1)]
        return item


class CalculationScaffold(BaseModel):
    """A calculation drawing described as data, never as a generated image."""

    kind: Literal["bar", "number_line", "dots", "array", "place_value"]
    parts: int = Field(
        ge=1,
        le=100,
        description=(
            "Cells or positions in one row. For an array this is the column count; "
            "total cells are parts multiplied by rows."
        ),
    )
    rows: int = Field(
        default=1,
        ge=1,
        le=20,
        description=(
            "Rendered rows. Marks are overlays/values and do not create rows, so their "
            "count may be greater than rows."
        ),
    )
    start: ScalarAnswer | None = Field(
        default=None,
        description=(
            "First value on a number line. Null for other scaffold kinds. Older "
            "number-line lessons default to zero."
        ),
    )
    marks: list[ScalarAnswer] = Field(
        default_factory=list,
        max_length=100,
        description=(
            "Positions or values drawn in renderer order. For place_value, marks are "
            "the piece counts for the columns named by labels."
        ),
    )
    labels: list[str] = Field(
        default_factory=list,
        max_length=100,
        description=(
            "Visible labels in renderer order: label[i] belongs to mark[i] when marks "
            "are present, otherwise to scaffold part i."
        ),
    )
    mark_ids: list[str] = Field(default_factory=list, alias="markIds")
    label_ids: list[str] = Field(default_factory=list, alias="labelIds")
    piece_ids: list[str] = Field(default_factory=list, alias="pieceIds")

    @model_validator(mode="before")
    @classmethod
    def fill_addressable_elements(cls, value: object) -> object:
        if not isinstance(value, dict):
            return value
        item = dict(value)
        marks = item.get("marks") if isinstance(item.get("marks"), list) else []
        raw_labels = item.get("labels") if isinstance(item.get("labels"), list) else []
        # Stored lessons hold labels that were stringified from objects, so
        # the words are recovered here rather than after a backfill.
        labels = [written for written in (label_text(one) for one in raw_labels) if written]
        if labels != raw_labels:
            item["labels"] = labels
        if "markIds" not in item and "mark_ids" not in item:
            item["markIds"] = [f"mark-{index}" for index in range(1, len(marks) + 1)]
        if "labelIds" not in item and "label_ids" not in item:
            item["labelIds"] = [f"label-{index}" for index in range(1, len(labels) + 1)]
        if "pieceIds" not in item and "piece_ids" not in item:
            try:
                count = int(item.get("parts") or 0) * int(item.get("rows") or 1)
            except (TypeError, ValueError):
                count = 0
            item["pieceIds"] = [f"piece-{index}" for index in range(1, count + 1)]
        if item.get("kind") == "number_line" and item.get("start") is None:
            item["start"] = 0
        return item


class CalculationVariant(BaseModel):
    language_support_allowed: Literal[False] = Field(default=False, alias="languageSupportAllowed")
    model_config = ConfigDict(populate_by_name=True)

    type: Literal["co_construction"] = "co_construction"
    #: The concept this calculation is an instance of. Without it the solver
    #: cannot ask for help about the idea a child is stuck on - only about
    #: the sum in front of them. SCRUM-177, ask B25.
    concept_id: UUID | None = Field(default=None, alias="conceptId")
    full_equation: str = Field(
        alias="fullEquation",
        description="The complete solved equation revealed when all co-construction steps finish.",
    )
    expression: str
    #: What the whole problem comes to. Sent rather than left to be inferred
    #: from the last step: this is what a child is marked against, and a
    #: client guessing it would be guessing the mark.
    answer: ScalarAnswer = ""
    steps: list[CalculationStep]
    scaffold: CalculationScaffold | None = None
    #: Present when the steps are meant to be dragged rather than typed. Null
    #: when this calculation is worked through in numbers alone.
    manipulative: Manipulative | None = None
    completion_statement: str = Field(alias="completionStatement")

    @model_validator(mode="after")
    def every_step_has_a_layout(self):
        kind = self.scaffold.kind if self.scaffold is not None else None
        for step in self.steps:
            if step.layout is None:
                step.layout = step_layout(step.assembles or step.equation_state, kind)
        return self

    @model_validator(mode="after")
    def markable_steps(self):
        if not self.steps:
            raise ValueError("A calculation needs markable steps")
        for step in self.steps:
            if step.answer is None or step.answer == "":
                raise UnclassifiableQuestionError(
                    "Unmarkable calculation step", question_label=step.prompt[:160]
                )
            if step.input == "choice" and (
                len(step.options) < 2
                or step.answer not in [option.value for option in step.options]
            ):
                raise UnclassifiableQuestionError(
                    "Unmarkable calculation choice", question_label=step.prompt[:160]
                )
        return self

    @model_validator(mode="before")
    @classmethod
    def fill_renderer_contract(cls, value: object) -> object:
        if not isinstance(value, dict):
            return value
        item = dict(value)
        item.setdefault("expression", item.get("fullEquation") or item.get("full_equation") or "")
        steps = item.get("steps")
        if isinstance(steps, list) and steps and isinstance(steps[0], dict):
            first = steps[0]
            answer = first.get("answer")
            expression = str(item.get("expression") or "")
            if isinstance(answer, str) and len(answer.strip()) >= 4:
                compact_answer = re.sub(r"\s+", "", answer).casefold()
                if compact_answer in re.sub(r"\s+", "", expression).casefold():
                    masked = str(first.get("equationState") or "")
                    item["expression"] = (
                        masked
                        if compact_answer not in re.sub(r"\s+", "", masked).casefold()
                        else ""
                    )
        if "scaffold" not in item and isinstance(item.get("manipulative"), dict):
            source = dict(item["manipulative"])
            source["kind"] = {
                "fraction_bar": "bar",
                "counters": "dots",
            }.get(str(source.get("kind")), source.get("kind"))
            source.setdefault("marks", [])
            item["scaffold"] = source
        scaffold = item.get("scaffold")
        steps = item.get("steps")
        if isinstance(scaffold, dict) and isinstance(steps, list):
            marks = scaffold.get("marks") if isinstance(scaffold.get("marks"), list) else []
            mark_ids = (
                scaffold.get("markIds")
                if isinstance(scaffold.get("markIds"), list)
                else [f"mark-{index}" for index in range(1, len(marks) + 1)]
            )
            for step in steps:
                if not isinstance(step, dict):
                    continue
                answer = step.get("answer")
                highlights = list(step.get("highlights") or [])
                for index, mark in enumerate(marks):
                    if str(mark).strip().casefold() != str(answer).strip().casefold():
                        continue
                    target = str(mark_ids[index])
                    if not any(
                        isinstance(highlight, dict)
                        and highlight.get("target") == target
                        and highlight.get("role") == "result"
                        for highlight in highlights
                    ):
                        highlights.append({"target": target, "role": "result"})
                step["highlights"] = highlights
        return item


def checkpoint_payloads(
    values: list[dict[str, object]],
    *,
    segment_key: str,
    concept_id: UUID | None = None,
    strict: bool = False,
    presentation_seed: str = "lesson",
    question_offset: int = 0,
    include_pending_guidance: bool = False,
    reviewed_question_ids: set[str] | None = None,
    reviewed_level_ids: set[str] | None = None,
) -> list[dict[str, object]]:
    """Normalize older parser output into the documented checkpoint contract."""
    result: list[dict[str, object]] = []
    for index, value in enumerate(values, start=1):
        item = dict(value)
        item = ComprehensionCheckpoint.canonical_choice_type(item)
        if strict:
            if not str(item.get("prompt") or "").strip() or (
                item.get("answerKey") is None and item.get("authoredBy") != "person"
            ):
                raise UnclassifiableQuestionError(
                    f"Unclassifiable question in {segment_key}: prompt and answer required",
                    question_label=str(item.get("prompt") or item.get("id") or f"Question {index}")[
                        :160
                    ],
                )
            kind = item.get("answerType")
            if kind is not None and kind not in {
                "single_choice",
                "multiple_choice",
                "text",
                "numeric",
                "boolean",
            }:
                raise UnclassifiableQuestionError(
                    f"Unsupported question type in {segment_key}: {kind}",
                    question_label=str(item.get("prompt") or item.get("id") or f"Question {index}")[
                        :160
                    ],
                )
        item.setdefault("id", f"{segment_key}-check-{index}")
        item.setdefault("prompt", "Check your understanding of this part.")
        if item.get("answerType") not in {
            "single_choice",
            "multiple_choice",
            "text",
            "numeric",
            "boolean",
        }:
            item["answerType"] = _answer_type(item)
        item["options"] = _options(item.get("options"))
        answer_key = item.get("answerKey")
        if isinstance(answer_key, list):
            item["answerKey"] = [
                answer for answer in answer_key if isinstance(answer, (str, int, float, bool))
            ]
        elif not isinstance(answer_key, (str, int, float, bool, type(None))):
            item["answerKey"] = None
        item.setdefault("answerKey", None)
        if item.get("explanation") is not None:
            item["explanation"] = str(item["explanation"])
        item.setdefault("position", "after_segment")
        if concept_id is not None:
            if item.get("conceptId") is None:
                item["conceptId"] = str(concept_id)
        # mode="json" because this payload is written straight into a JSONB
        # column. A plain dump leaves conceptId as a UUID object, and the
        # insert then fails on every segment that carries a checkpoint - which
        # is why a parse could run to completion and still store nothing.
        try:
            question = ComprehensionCheckpoint.model_validate(item)
        except ValueError as error:
            if strict:
                raise UnclassifiableQuestionError(
                    f"Unclassifiable question in {segment_key}: no supported renderer",
                    question_label=str(item.get("prompt") or item.get("id") or f"Question {index}")[
                        :160
                    ],
                ) from error
            raise
        if strict and question.answer_key is not None:
            _require_markable_checkpoint(question, segment_key)
        from nevo.probe.presentation import ordered_options

        rendered = question.model_dump(by_alias=True, mode="json")
        rendered["teacherReviewed"] = str(rendered["id"]) in (reviewed_question_ids or set())
        # Computed from the question model rather than the rendered dict,
        # because answer keys are stripped out of a student payload further
        # down and the offer must not change depending on who is reading.
        rendered["paperWork"] = paper_work_offer(
            question, teacher_reviewed=rendered["teacherReviewed"]
        )
        if (
            reviewed_level_ids is not None
            and rendered.get("masteryLevel") is not None
            and rendered.get("masteryLevelAuthoredBy") != "person"
            and str(rendered["id"]) not in reviewed_level_ids
        ):
            rendered["masteryLevel"] = None
            rendered["masteryLevelAuthoredBy"] = None
        if (
            not include_pending_guidance
            and rendered.get("guidedStepsReviewStatus") == "pending_review"
        ):
            rendered["guidedSteps"] = []
            rendered.pop("guidedStepsReviewStatus", None)
        rendered["options"] = ordered_options(
            rendered["options"],
            seed=f"{presentation_seed}:{segment_key}",
            answer_key=rendered.get("answerKey"),
            question_index=question_offset + index - 1,
            position_seed=presentation_seed,
        )
        for step in rendered.get("guidedSteps", []):
            step["options"] = ordered_options(
                step.get("options", []),
                seed=f"{presentation_seed}:{segment_key}:{question.id}:{step['id']}",
            )
        result.append(rendered)
    return result


#: What a child is told when an item may be worked on paper. One sentence,
#: fixed here rather than generated, because it is an instruction to a child
#: about what to do and must not vary between two questions on one screen.
PAPER_WORK_INSTRUCTION = "You can work this out on paper, then type each step in below."


def paper_work_offer(question, *, teacher_reviewed: bool) -> dict[str, object]:
    """Whether this item may be done on paper, and what to say about it.

    Derived from exactly the conditions the typed paper-work route enforces -
    the check is approved, it has guided steps, those steps are approved, and
    every one of them can be marked - so the field and the route cannot
    disagree. If this said yes where the route says no, a child would do the
    working and then be refused, which is the one outcome worth engineering
    against.

    No new storage. "requestedByTeacher" is the steps' own approval: a teacher
    reviewing and approving guided steps is the act that sanctions working on
    paper, and there is no separate teacher control to read. If Yinka needs
    "the teacher asked for this one specifically" as distinct from "a teacher
    allowed it", that needs a teacher-facing control and a column, which is a
    different piece of work. T6, 20 November.

    Carried on the offline package as well as the lesson read, because a child
    working offline is the one most likely to be working on paper, and an
    instruction that only appears online would be missing exactly when it
    matters.
    """
    steps = question.guided_steps
    approved_steps = question.guided_steps_review_status == "approved"
    markable = bool(steps) and all(step.answer_key is not None for step in steps)
    allowed = bool(teacher_reviewed and approved_steps and markable)
    if allowed:
        reason = None
    elif not teacher_reviewed:
        reason = "check_not_approved"
    elif not steps:
        reason = "no_steps"
    elif not approved_steps:
        reason = "steps_not_approved"
    else:
        reason = "steps_unmarkable"
    return {
        "allowed": allowed,
        "instruction": PAPER_WORK_INSTRUCTION if allowed else None,
        "requestedByTeacher": bool(approved_steps),
        #: Why not, when not. A closed set, so the screen can stay quiet for
        #: a lesson still in review and say something useful otherwise.
        "unavailableReason": reason,
    }


def student_checkpoint_payloads(
    values: list[dict[str, object]],
    *,
    segment_key: str,
    reviewed_question_ids: set[str],
    presentation_seed: str = "lesson",
    question_offset: int = 0,
    concept_id: UUID | None = None,
    reviewed_level_ids: set[str] | None = None,
) -> list[dict[str, object]]:
    """Never deliver a question before its current teacher sign-off.

    Every question, whoever wrote it and whoever wrote the answer. Lydia's
    ruling of 7 November: a lesson with any unreviewed question in it is not
    assignable at all, and the server refuses the assignment rather than
    delivering the lesson with gaps.

    This was narrowed for a day to questions Nevo wrote, on the reading that
    the 2 November condition was about generated questions. It was not, and
    the narrow version is the wrong half of the fix: holding the questions
    back was right, and what was missing was the lesson refusing to be
    assigned while any of them were outstanding. That gate is in
    _review_result; this stays wide so that a lesson which somehow is
    assigned cannot deliver a question nobody approved.
    """
    return [
        question
        for question in checkpoint_payloads(
            values,
            segment_key=segment_key,
            reviewed_question_ids=reviewed_question_ids,
            presentation_seed=presentation_seed,
            question_offset=question_offset,
            concept_id=concept_id,
            reviewed_level_ids=reviewed_level_ids if reviewed_level_ids is not None else set(),
        )
        if question["teacherReviewed"] and question.get("answerKey") is not None
    ]


HELD_ANSWER_FIELDS = frozenset({"answerKey", "acceptedAnswers", "answer", "explanation"})


def without_held_answers(value: object) -> object:
    """Remove held marking data only at an online student response boundary."""
    if isinstance(value, list):
        return [without_held_answers(item) for item in value]
    if isinstance(value, dict):
        return {
            key: without_held_answers(item)
            for key, item in value.items()
            if key not in HELD_ANSWER_FIELDS
        }
    return value


#: Whether an online student read has its marking data removed.
#:
#: Off, deliberately and temporarily, from 8 November. The strip is right -
#: a child's device has no business holding the answers - but the live
#: student app drops any check that has no answer key, so stripping them
#: meant no child saw any question at all. An empty lesson is a worse
#: failure than an answer key on the device, and the app fix is in flight.
#:
#: Turn it back on with STRIP_STUDENT_ANSWERS=true the day that ships. It
#: is an environment variable rather than a code change so the two can be
#: sequenced without waiting on a release, and it must not stay off: with
#: it off, answerKey, acceptedAnswers and explanation all reach the device.
STRIP_STUDENT_ANSWERS = os.environ.get("STRIP_STUDENT_ANSWERS", "false").strip().lower() in {
    "1",
    "true",
    "yes",
}


def online_student_question(value: dict[str, object]) -> dict[str, object]:
    """One check sent on its own (the step-up), held as a lesson read holds it."""
    if not STRIP_STUDENT_ANSWERS:
        return dict(value)
    return {
        key: without_held_answers(item)
        for key, item in value.items()
        if key not in HELD_ANSWER_FIELDS
    }


def online_student_lesson(value: dict[str, object]) -> dict[str, object]:
    if not STRIP_STUDENT_ANSWERS:
        return dict(value)
    result = dict(value)
    result["assessment"] = without_held_answers(result.get("assessment") or [])
    segments = []
    for raw in result.get("segments") or []:
        segment = dict(raw)
        segment["comprehensionCheckpoints"] = without_held_answers(
            segment.get("comprehensionCheckpoints") or []
        )
        for field in ("calculationVariant", "interactiveVariant"):
            if segment.get(field) is not None:
                segment[field] = without_held_answers(segment[field])
        segments.append(segment)
    result["segments"] = segments
    # Module segments are duplicated by the response model for the module view.
    for module in result.get("modules") or []:
        if isinstance(module, dict) and module.get("segments"):
            module["segments"] = [
                next((row for row in segments if row.get("id") == item.get("id")), item)
                for item in module["segments"]
            ]
    return result


def explanation_reveals_answer(step: dict[str, object]) -> bool:
    """Conservatively detect whether wrong-answer feedback states the key."""
    if not isinstance(step, dict) and hasattr(step, "model_dump"):
        step = step.model_dump(by_alias=True, mode="json")
    explanation = " ".join(str(step.get("explanation") or "").casefold().split())
    if not explanation:
        return False
    candidates = [step.get("answerKey")]
    candidates.extend(
        option.get("label")
        for option in step.get("options", [])
        if isinstance(option, dict)
        and option.get("value")
        in (
            step.get("answerKey")
            if isinstance(step.get("answerKey"), list)
            else [step.get("answerKey")]
        )
    )
    for candidate in candidates:
        if not isinstance(candidate, (str, int, float, bool)):
            continue
        value = " ".join(str(candidate).casefold().split())
        if not value or len(value) < 2:
            continue
        if value.isalnum():
            if re.search(rf"(?<!\w){re.escape(value)}(?!\w)", explanation):
                return True
        elif value in explanation:
            return True
    return False


def _options(value: object) -> list[dict[str, ScalarAnswer]]:
    if not isinstance(value, list):
        return []
    result: list[dict[str, ScalarAnswer]] = []
    for option in value:
        if isinstance(option, (str, int, float, bool)):
            result.append({"value": option, "label": str(option)})
        elif isinstance(option, dict) and isinstance(option.get("value"), (str, int, float, bool)):
            raw = option["value"]
            normalized = {"value": raw, "label": str(option.get("label") or raw)}
            if option.get("authoredBy") in {"person", "nevo"}:
                normalized["authoredBy"] = option["authoredBy"]
            result.append(normalized)
    return result


def _answer_type(item: dict[str, object]) -> str:
    if item.get("options"):
        return "single_choice"
    answer = item.get("answerKey")
    if isinstance(answer, bool):
        return "boolean"
    if isinstance(answer, (int, float)):
        return "numeric"
    return "text"
