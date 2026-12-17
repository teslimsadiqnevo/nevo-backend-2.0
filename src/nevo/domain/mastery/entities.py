from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from nevo.domain.mastery.vocabulary import FailureAttribution


@dataclass(frozen=True, slots=True)
class BaselineMasterySeed:
    concept_probability: float
    reading_probability: float
    source: str


@dataclass(frozen=True, slots=True)
class MasteryState:
    student_id: UUID
    concept_id: UUID
    concept_name: str | None
    mastery_probability_concept: float
    mastery_probability_reading: float
    attention_weights: dict[str, float]
    guess_probability: float
    slip_probability: float
    practice_count: int
    last_response_correct: bool | None
    last_failure_attribution: FailureAttribution
    seeding_source: str = "default"
    transition_probability: float = 0.16
    model_version: str = "bkt_reading_v2"


@dataclass(frozen=True, slots=True)
class MasteryUpdate:
    student_id: UUID
    concept_id: UUID
    response_correct: bool
    item_text_density: float
    related_concept_ids: tuple[UUID, ...] = ()
    response_time_ms: int | None = None
    minimum_response_time_ms: int = 0
    hint_count: int = 0


@dataclass(frozen=True, slots=True)
class MasteryUpdateResult:
    state: MasteryState
    attention_transfer: float
    recommended_modality_shift: bool


@dataclass(frozen=True, slots=True)
class ConceptLevelMastery:
    concept_id: UUID
    level: str
    probability: float
    practice_count: int
    independent_pass_count: int
    supported_pass_count: int
    last_updated: datetime


@dataclass(frozen=True, slots=True)
class ConceptMasteryAggregate:
    concept_id: UUID
    concept_name: str | None
    student_count: int
    mastery_probability_concept: float
    mastery_probability_reading: float
    #: S137: how many of these children the per-child rule (S109) says
    #: reading may be affecting. Counted on the class read only.
    reading_may_affect_count: int = 0
