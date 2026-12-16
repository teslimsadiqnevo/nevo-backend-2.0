from dataclasses import replace
from decimal import Decimal
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from nevo.ai_gateway.compliance import ZeroTagCompliancePolicy
from nevo.ai_gateway.errors import (
    PromptTemplateNotFoundError,
    PromptVariablesError,
    ProviderUnavailableError,
)
from nevo.ai_gateway.fallback import RuleBasedFallbackGenerator
from nevo.ai_gateway.prompts import PromptRenderer
from nevo.ai_gateway.service import AiGatewayService
from nevo.domain.ai_gateway.entities import (
    AiGenerationRequest,
    AiRequestContext,
    PromptTemplate,
    ProviderResponse,
)
from nevo.domain.ai_gateway.vocabulary import (
    AiCallStatus,
    AiPriority,
    AiProviderName,
    AiService,
)

from .fakes import (
    ImmediateScheduler,
    MemoryCallRepository,
    MemoryPromptRepository,
    SequenceProvider,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("lesson_material", [True, False])
async def test_only_lesson_material_names_are_restored_after_provider_call(lesson_material):
    class EchoProvider(SequenceProvider):
        async def generate(self, request):
            self.requests.append(request)
            return provider_response(request.user_content)

    provider = EchoProvider([])
    service, calls, _ = service_with(provider)
    service._prompts.template = replace(
        template(),
        service=AiService.LESSON_GENERATION if lesson_material else AiService.NARRATIVE,
        name="content_parse.default" if lesson_material else "ask_nevo.student",
        user_template="{source_text}",
        required_variables=frozenset({"source_text"}),
    )
    calls.resolve_context = AsyncMock(
        return_value=replace(calls.context, sensitive_terms=(("Ada", "Learner-AAA"),))
    )
    result = await service.generate(
        replace(
            request(),
            service=service._prompts.template.service,
            prompt_name=service._prompts.template.name,
            variables={"source_text": "Ada saves 20,000 naira; ada@example.com"},
        )
    )
    assert "Ada" not in provider.requests[0].user_content
    assert "ada@example.com" not in provider.requests[0].user_content
    assert ("Ada saves 20,000 naira" in result.text) is lesson_material
    assert "ada@example.com" not in result.text


def template() -> PromptTemplate:
    return PromptTemplate(
        id=uuid4(),
        service=AiService.ADAPTATION,
        name="adaptation.default",
        version=3,
        system_template="Use only the teacher source.",
        user_template="{source_text}\nRequest: {instruction}",
        required_variables=frozenset({"source_text", "instruction"}),
    )


def request() -> AiGenerationRequest:
    return AiGenerationRequest(
        requester_user_id=uuid4(),
        student_id=uuid4(),
        service=AiService.ADAPTATION,
        prompt_name="adaptation.default",
        variables={
            "source_text": "Plants use light to make food.",
            "instruction": "Use shorter sentences.",
        },
    )


def provider_response(
    text: str,
    *,
    input_tokens: int = 10,
    output_tokens: int = 5,
    thought_tokens: int = 0,
    cache_creation_input_tokens: int = 0,
    cache_read_input_tokens: int = 0,
) -> ProviderResponse:
    return ProviderResponse(
        text=text,
        provider=AiProviderName.CLAUDE,
        model="claude-haiku-4-5",
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        thought_tokens=thought_tokens,
        cache_creation_input_tokens=cache_creation_input_tokens,
        cache_read_input_tokens=cache_read_input_tokens,
    )


def service_with(
    provider: SequenceProvider,
    *,
    include_template: bool = True,
    max_retries: int = 2,
) -> tuple[AiGatewayService, MemoryCallRepository, ImmediateScheduler]:
    calls = MemoryCallRepository(
        AiRequestContext(
            requester_user_id=uuid4(),
            school_id=uuid4(),
            student_id=None,
        )
    )
    scheduler = ImmediateScheduler()
    compliance = ZeroTagCompliancePolicy()
    service = AiGatewayService(
        prompts=MemoryPromptRepository(template() if include_template else None),
        calls=calls,
        provider=provider,
        fallback=RuleBasedFallbackGenerator(compliance),
        scheduler=scheduler,
        compliance=compliance,
        renderer=PromptRenderer(),
        safety=type("AllowSafety", (), {"check": AsyncMock()})(),
        max_compliance_retries=max_retries,
        input_cost_usd_per_million=Decimal("1"),
        output_cost_usd_per_million=Decimal("2"),
        cache_write_cost_usd_per_million=Decimal("1.25"),
        cache_read_cost_usd_per_million=Decimal("0.10"),
    )
    return service, calls, scheduler


async def test_safe_response_is_returned_and_fully_audited() -> None:
    provider = SequenceProvider(
        [provider_response("Plants make food using light.", thought_tokens=2)]
    )
    service, calls, scheduler = service_with(provider)

    result = await service.generate(request())

    assert result.text == "Plants make food using light."
    assert result.fallback_used is False
    assert scheduler.priorities == [AiPriority.ADAPTATION]
    audit = calls.audits[0]
    assert audit.status is AiCallStatus.SUCCEEDED
    assert audit.context.student_id is not None
    assert audit.estimated_cost_usd == Decimal("0.000024")


async def test_prompt_cache_usage_is_included_in_cost_audit() -> None:
    provider = SequenceProvider(
        [
            provider_response(
                "Plants make food using light.",
                input_tokens=10,
                output_tokens=5,
                cache_creation_input_tokens=100,
                cache_read_input_tokens=900,
            )
        ]
    )
    service, calls, _ = service_with(provider)

    await service.generate(request())

    audit = calls.audits[0]
    assert audit.estimated_cost_usd == Decimal("0.000235")


async def test_zero_tag_violation_is_regenerated_and_usage_is_aggregated() -> None:
    provider = SequenceProvider(
        [
            provider_response("This diagnosis changes the lesson."),
            provider_response(
                "Use one instruction at a time.",
                input_tokens=20,
                output_tokens=7,
            ),
        ]
    )
    service, calls, _ = service_with(provider)

    result = await service.generate(request())

    assert result.text == "Use one instruction at a time."
    assert result.compliance_retries == 1
    assert "Zero-Tag policy" in provider.requests[1].user_content
    audit = calls.audits[0]
    assert audit.input_tokens == 30
    assert audit.output_tokens == 12
    assert audit.compliance_retries == 1


async def test_provider_outage_returns_source_preserving_fallback() -> None:
    provider = SequenceProvider([ProviderUnavailableError()])
    service, calls, _ = service_with(provider)

    result = await service.generate(request())

    assert result.text == "Plants use light to make food."
    assert result.provider is AiProviderName.RULE_BASED
    assert result.fallback_used is True
    audit = calls.audits[0]
    assert audit.status is AiCallStatus.FALLBACK
    assert audit.error_code == "provider_unavailable"


async def test_repeated_noncompliant_responses_fall_back_without_labels() -> None:
    provider = SequenceProvider(
        [
            provider_response("A diagnosis."),
            provider_response("Another diagnosis."),
        ]
    )
    service, calls, _ = service_with(provider, max_retries=1)

    result = await service.generate(request())

    assert result.fallback_used is True
    assert "diagnosis" not in result.text.casefold()
    assert calls.audits[0].error_code == "zero_tag_rejected"


async def test_missing_template_is_rejected_before_provider_call() -> None:
    provider = SequenceProvider([])
    service, _, _ = service_with(provider, include_template=False)

    with pytest.raises(PromptTemplateNotFoundError):
        await service.generate(request())

    assert provider.requests == []


async def test_missing_required_variable_is_rejected() -> None:
    provider = SequenceProvider([])
    service, _, _ = service_with(provider)
    invalid = request()
    invalid = AiGenerationRequest(
        requester_user_id=invalid.requester_user_id,
        service=invalid.service,
        prompt_name=invalid.prompt_name,
        variables={"source_text": "Source"},
    )

    with pytest.raises(PromptVariablesError):
        await service.generate(invalid)


def _lesson_parse(service: AiGatewayService, source: str) -> AiGenerationRequest:
    service._prompts.template = replace(
        template(),
        service=AiService.LESSON_GENERATION,
        name="content_parse.default",
        user_template="{source_text}",
        required_variables=frozenset({"source_text"}),
    )
    return replace(
        request(),
        service=AiService.LESSON_GENERATION,
        prompt_name="content_parse.default",
        variables={"source_text": source},
    )


async def test_a_lesson_may_repeat_a_word_its_own_material_uses() -> None:
    # 16 Dec: a business case's "strategic diagnosis" was rewritten three
    # times and fell back, because the lesson faithfully repeated it.
    provider = SequenceProvider([provider_response("Step 1: the strategic diagnosis of Jumia.")])
    service, _, _ = service_with(provider)

    result = await service.generate(
        _lesson_parse(service, "A strategic diagnosis of Jumia's market position.")
    )

    assert result.fallback_used is False and result.compliance_retries == 0
    assert "diagnosis" in result.text
    assert len(provider.requests) == 1


async def test_a_label_the_material_does_not_use_is_still_rejected() -> None:
    provider = SequenceProvider(
        [
            provider_response("The learner's diagnosis means they need treatment."),
            provider_response("Jumia's strategic diagnosis, step by step."),
        ]
    )
    service, _, _ = service_with(provider)

    result = await service.generate(
        _lesson_parse(service, "A strategic diagnosis of Jumia's market position.")
    )

    # "treatment" is not in the material, so the first answer is refused.
    assert result.compliance_retries == 1
    assert result.text == "Jumia's strategic diagnosis, step by step."


async def test_outside_lesson_material_the_policy_is_unchanged() -> None:
    provider = SequenceProvider(
        [provider_response("A diagnosis."), provider_response("Another diagnosis.")]
    )
    service, _, _ = service_with(provider, max_retries=1)

    result = await service.generate(
        replace(request(), variables={"source_text": "A diagnosis.", "instruction": "x"})
    )

    assert result.fallback_used is True
