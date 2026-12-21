from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any
from uuid import UUID

from nevo.ai_gateway.safety import LessonSafetyContext
from nevo.domain.ai_gateway.vocabulary import (
    AiCallStatus,
    AiPriority,
    AiProviderName,
    AiService,
)


@dataclass(frozen=True, slots=True)
class AiRequestContext:
    requester_user_id: UUID
    school_id: UUID | None
    student_id: UUID | None
    #: (term, replacement) pairs. Each person gets their own stand-in so
    #: the model can tell two learners apart.
    sensitive_terms: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class AiGenerationRequest:
    requester_user_id: UUID
    service: AiService
    prompt_name: str
    variables: dict[str, str]
    student_id: UUID | None = None
    system_instruction_suffix: str = ""
    max_output_tokens: int = 1_024
    #: Seconds to wait for this call. None uses the configured default.
    timeout_seconds: float | None = None
    model: str | None = None
    cache_prompt: bool = True
    json_output: bool = False
    #: Tool schemas offered to the model. When set, the gateway drives a tool
    #: loop instead of a single completion, keeping audit, cost accounting,
    #: rate limiting and the fallback around it.
    tools: tuple[dict[str, Any], ...] = ()
    #: Runs one tool call and returns its payload. Supplied by the caller
    #: because only the caller knows who is asking and what they may see.
    tool_executor: Any = None
    lesson_safety_context: LessonSafetyContext | None = None
    #: For a person waiting on the answer (Ask Nevo). The input screen runs
    #: beside the model instead of before it, and a round's output screen is
    #: skipped when the final screen will read the same text. Nothing
    #: reaches anyone unscreened: a blocked input discards the answer, and
    #: the final screen still reads every word delivered. Measured 17 Dec:
    #: three screens of 1.3-1.9s each in a row made a two-line answer 7-8s.
    low_latency_safety: bool = False
    #: Held for the call only (ADR 0009). The paper-work photo route is the one
    #: caller; the providers refuse an image to a model that keeps requests.
    images: tuple["ProviderImage", ...] = ()


@dataclass(frozen=True, slots=True)
class PromptTemplate:
    id: UUID
    service: AiService
    name: str
    version: int
    system_template: str
    user_template: str
    required_variables: frozenset[str]


@dataclass(frozen=True, slots=True)
class RenderedPrompt:
    template: PromptTemplate
    system_instruction: str
    user_content: str


@dataclass(frozen=True, slots=True)
class ToolCall:
    """A tool the model asked to run, and the id its result must carry back."""

    id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True, slots=True)
class ToolResult:
    id: str
    content: str
    is_error: bool = False


#: The largest image the gateway will send, matching the ceiling the safety
#: guard already enforces. A phone photograph of an exercise book is well
#: inside it, and a request that would be refused by the provider is better
#: refused here, where the caller can say something useful to the child.
MAX_IMAGE_BYTES = 3_500_000

#: What the provider accepts. Narrow on purpose: a camera route is the only
#: caller, and widening this is a decision rather than a convenience.
ALLOWED_IMAGE_MEDIA_TYPES = frozenset({"image/png", "image/jpeg", "image/webp"})

#: Model families Anthropic keeps requests for (30 days), so an image is never
#: sent to one. Anthropic's API and data retention page, read 21 December 2026:
#: prompts and outputs are not kept by default, except on these Covered
#: Models. ADR 0009 rests on that, so a photograph of a child's book only goes
#: to a model outside this list.
RETAINING_MODEL_FAMILIES = ("claude-fable", "claude-mythos")


def model_keeps_requests(model: str) -> bool:
    """Whether Anthropic keeps what is sent to this model."""
    return model.lower().startswith(RETAINING_MODEL_FAMILIES)


@dataclass(frozen=True, slots=True)
class ProviderImage:
    """One image sent with a request, held only for the call.

    Raw bytes rather than a path or a key, because there is nowhere to put a
    paper-work photograph: ADR 0009 says the image is never written to disk,
    never put in the bucket, never reaches a backup, and is not kept on a
    failure either. Passing bytes keeps it that way by construction - there
    is no identifier for anything else to hold on to.

    Never logged and never recorded on the audit row. The audit keeps token
    counts and a cost; it must not become the place a photograph of a child's
    book survives.
    """

    data: bytes
    media_type: str = "image/png"

    def __post_init__(self) -> None:
        if self.media_type not in ALLOWED_IMAGE_MEDIA_TYPES:
            raise ValueError(f"Unsupported image media type: {self.media_type}")
        if not self.data:
            raise ValueError("An image must have bytes")
        if len(self.data) > MAX_IMAGE_BYTES:
            raise ValueError(f"Image is {len(self.data)} bytes, over the {MAX_IMAGE_BYTES} limit")

    def __repr__(self) -> str:
        """Size and type, never the bytes.

        A dataclass repr would put a base64 photograph of a child's exercise
        book into any log line, traceback or error report that formats the
        request. ADR 0009.
        """
        return f"ProviderImage(media_type={self.media_type!r}, bytes={len(self.data)})"


@dataclass(frozen=True, slots=True)
class ProviderRequest:
    system_instruction: str
    user_content: str
    max_output_tokens: int
    model: str | None = None
    cache_prompt: bool = True
    #: Tool schemas the model may call. Empty means a plain text completion,
    #: which is what every existing caller gets.
    tools: tuple[dict[str, Any], ...] = ()
    #: Prior assistant/tool turns, replayed so the model can continue a tool
    #: conversation. The provider owns the wire format; callers pass these
    #: back opaquely.
    history: tuple[dict[str, Any], ...] = ()
    #: Overrides the configured ceiling for this one call. A lesson parse asks
    #: for thousands of tokens and needs minutes; a learner's question needs
    #: an answer now. One global timeout cannot serve both.
    timeout_seconds: float | None = None
    #: Images to read alongside the text.
    #:
    #: The gateway could not send one at all: the safety guard reviewed images
    #: through its own direct call, so anything that needed a model to *read*
    #: a picture had no route. ADR 0009 calls this the substantial part of the
    #: paper-work camera route - a new capability rather than a new route.
    #:
    #: Held for the call and no longer. Nothing here is written to the audit
    #: row or to a log.
    images: tuple[ProviderImage, ...] = ()


@dataclass(frozen=True, slots=True)
class ProviderResponse:
    text: str
    provider: AiProviderName
    model: str
    #: Populated when the model stopped to ask for tools. The caller runs them
    #: and calls again with the results appended to history.
    tool_calls: tuple[ToolCall, ...] = ()
    #: The assistant turn exactly as returned, to be replayed as history.
    raw_content: tuple[dict[str, Any], ...] = ()
    #: Why the model stopped. "max_tokens" means it was cut off mid-answer,
    #: which is the one cause of unparseable output that guessing from the
    #: text cannot reliably tell apart from the model writing something odd.
    stop_reason: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    thought_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0


@dataclass(frozen=True, slots=True)
class AiCallAudit:
    context: AiRequestContext
    template_id: UUID
    service: AiService
    priority: AiPriority
    provider: AiProviderName
    model: str
    status: AiCallStatus
    input_tokens: int
    output_tokens: int
    thought_tokens: int
    latency_ms: int
    estimated_cost_usd: Decimal
    compliance_retries: int
    fallback_used: bool
    error_code: str | None = None
    #: The lesson this call served, where there is one. L2.
    lesson_id: UUID | None = None
    #: The upload a call was preparing, for a first upload's calls, which run
    #: before the lesson is saved. Saving it stamps lesson_id on them.
    upload_id: UUID | None = None
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0


@dataclass(frozen=True, slots=True)
class AiGenerationResult:
    text: str
    provider: AiProviderName
    model: str
    prompt_name: str
    prompt_version: int
    fallback_used: bool
    compliance_retries: int
    call_id: UUID
    #: Why the model stopped, straight from the provider. "max_tokens" says
    #: the answer was cut off; anything else says it finished and the problem
    #: is what it wrote.
    stop_reason: str | None = None
    #: What the request cost to send. Returned so a caller holding a budget
    #: can charge for what was actually used rather than estimating from the
    #: text it got back.
    input_tokens: int = 0
    #: How much it wrote, so a truncated answer can be recognised by the
    #: numbers rather than by counting brackets in the text.
    output_tokens: int = 0


@dataclass(frozen=True, slots=True)
class ComplianceResult:
    allowed: bool
    violations: frozenset[str] = field(default_factory=frozenset)
