import time
from decimal import Decimal
from uuid import UUID

from nevo.ai_gateway.agent import run_tool_loop
from nevo.ai_gateway.compliance import (
    ZERO_TAG_REWRITE_INSTRUCTION,
    ZeroTagCompliancePolicy,
)
from nevo.ai_gateway.errors import (
    AiGatewayError,
    PromptTemplateNotFoundError,
    ProviderResponseError,
    ProviderUnavailableError,
)
from nevo.ai_gateway.ports import (
    AiCallRepository,
    FallbackGenerator,
    PromptTemplateRepository,
    RequestScheduler,
    TextGenerationProvider,
)
from nevo.ai_gateway.privacy import AiPrivacyGuard
from nevo.ai_gateway.prompts import PromptRenderer
from nevo.ai_gateway.safety import ContentSafetyGuard
from nevo.domain.ai_gateway.entities import (
    AiCallAudit,
    AiGenerationRequest,
    AiGenerationResult,
    ProviderRequest,
    ProviderResponse,
)
from nevo.domain.ai_gateway.vocabulary import (
    SERVICE_PRIORITIES,
    AiCallStatus,
    AiService,
)

ONE_MILLION = Decimal("1000000")


class AiGatewayService:
    def __init__(
        self,
        *,
        prompts: PromptTemplateRepository,
        calls: AiCallRepository,
        provider: TextGenerationProvider,
        fallback: FallbackGenerator,
        scheduler: RequestScheduler,
        compliance: ZeroTagCompliancePolicy,
        renderer: PromptRenderer,
        max_compliance_retries: int,
        input_cost_usd_per_million: Decimal,
        output_cost_usd_per_million: Decimal,
        cache_write_cost_usd_per_million: Decimal,
        cache_read_cost_usd_per_million: Decimal,
        #: Whether the four prices above were chosen deliberately. Defaults
        #: to True because anyone constructing this directly has just stated
        #: them, and a stated price must never be silently replaced by a list
        #: price. Only the wiring, which reads them from settings, knows when
        #: nobody set them - and passes False so the published per-model table
        #: applies instead of one flat pair across every model.
        prices_are_configured: bool = True,
        privacy: AiPrivacyGuard | None = None,
        safety: ContentSafetyGuard | None = None,
    ) -> None:
        self._prompts = prompts
        self._calls = calls
        self._provider = provider
        self._fallback = fallback
        self._scheduler = scheduler
        self._compliance = compliance
        self._renderer = renderer
        self._max_compliance_retries = max_compliance_retries
        self._input_cost = input_cost_usd_per_million
        self._output_cost = output_cost_usd_per_million
        self._cache_write_cost = cache_write_cost_usd_per_million
        self._cache_read_cost = cache_read_cost_usd_per_million
        self._prices_are_configured = prices_are_configured
        self._privacy = privacy or AiPrivacyGuard()
        self._safety = safety or ContentSafetyGuard()

    @property
    def safety_guard(self):
        return self._safety

    async def check_content(
        self,
        text,
        *,
        requester_user_id: UUID,
        student_id: UUID | None = None,
        phase="source",
        lesson_context=None,
        individual: bool = False,
    ):
        context = await self._calls.resolve_context(
            requester_user_id=requester_user_id, student_id=student_id
        )
        safe = self._privacy.sanitize_text(
            text,
            pseudonym=self._privacy.pseudonym(student_id or requester_user_id),
            sensitive_terms=context.sensitive_terms,
        )
        await self._safety.check(
            safe,
            phase=phase,
            context=context,
            lesson_context=lesson_context,
            **({"individual": True} if individual else {}),
        )
        return context

    @property
    def configured(self) -> bool:
        """Whether a real provider can be reached.

        False means every request will answer from the rule-based fallback,
        which reads as a poor model rather than as missing configuration.
        """
        return bool(getattr(self._provider, "configured", False))

    async def generate(
        self,
        request: AiGenerationRequest,
    ) -> AiGenerationResult:
        context = await self._calls.resolve_context(
            requester_user_id=request.requester_user_id,
            student_id=request.student_id,
        )
        template = await self._prompts.active(
            name=request.prompt_name,
            service=request.service,
        )
        if template is None:
            raise PromptTemplateNotFoundError
        variables = request.variables
        lesson_characters: dict[str, str] = {}
        #: Zero-Tag terms the uploaded material itself uses. The policy is
        #: about what Nevo says of a person; a business case's "strategic
        #: diagnosis" or a biology lesson's "treatment" is the teacher's text,
        #: and a faithful lesson repeats it. Rejecting it could never succeed:
        #: a Jumia case study on 16 Dec was rewritten three times, 6.6
        #: minutes, then fell back, for one "diagnosis" in its source.
        source_terms: frozenset[str] = frozenset()
        # Only parse-time educational material is reversible, never chat,
        # learner context, export evidence or model-invented identifiers.
        if request.service is AiService.LESSON_GENERATION:
            material_keys = {
                "content_parse.default": frozenset({"source_text", "lesson_title"}),
                "lesson_depth.default": frozenset({"body", "title"}),
                "calculation_parts.default": frozenset({"source_text", "steps_json"}),
                "content_question_repair.default": frozenset({"source_text", "questions"}),
                "content_transfer.default": frozenset({"source_text", "concept_name"}),
                "content_guided_steps_backfill.default": frozenset({"source_text", "questions"}),
                "content_check_help.default": frozenset({"source_text", "questions"}),
                "practice_items.default": frozenset({"source_text"}),
                "practice_check.default": frozenset({"source_text", "items"}),
                "concept_prerequisites.default": frozenset({"new_ideas", "earlier_ideas"}),
                "calculation_support.default": frozenset({"source_text", "steps_json"}),
                "calculation_answer.default": frozenset({"calculations_json"}),
                "calculation_repair.default": frozenset({"source_text", "section_text"}),
                "calculation_check.default": frozenset({"source_text", "steps_json"}),
                "calculation_question_check.default": frozenset({"source_text", "section_text"}),
            }.get(request.prompt_name, frozenset())
            source_terms = self._compliance.inspect(
                "\n".join(str(variables[key]) for key in material_keys if key in variables)
            ).violations
            variables, lesson_characters = self._privacy.mask_lesson_characters(
                variables,
                material_keys=material_keys,
                pseudonym=self._privacy.pseudonym(request.student_id or request.requester_user_id),
                sensitive_terms=context.sensitive_terms,
            )
        safe_variables = self._privacy.sanitize_variables(
            variables,
            requester_user_id=request.requester_user_id,
            student_id=request.student_id,
            sensitive_terms=context.sensitive_terms,
        )
        rendered = self._renderer.render(template, safe_variables)
        priority = SERVICE_PRIORITIES[request.service]
        started = time.perf_counter()
        responses: list[ProviderResponse] = []
        compliance_retries = 0
        error_code: str | None = None
        accepted: ProviderResponse | None = None
        user_content = rendered.user_content

        for attempt in range(self._max_compliance_retries + 1):
            provider_request = ProviderRequest(
                system_instruction=self._privacy.sanitize_text(
                    rendered.system_instruction
                    + (
                        "\n" + request.system_instruction_suffix
                        if request.system_instruction_suffix
                        else ""
                    )
                    + (
                        "\nReturn only a complete valid JSON object, without markdown. "
                        "Escape all backslashes, quotes and control characters in JSON strings, "
                        "including mathematical notation."
                        if request.json_output
                        else ""
                    ),
                    pseudonym=self._privacy.pseudonym(
                        request.student_id or request.requester_user_id
                    ),
                    sensitive_terms=context.sensitive_terms,
                ),
                user_content=self._privacy.sanitize_text(
                    user_content,
                    pseudonym=self._privacy.pseudonym(
                        request.student_id or request.requester_user_id
                    ),
                    sensitive_terms=context.sensitive_terms,
                ),
                max_output_tokens=request.max_output_tokens,
                model=request.model,
                cache_prompt=request.cache_prompt,
                tools=request.tools,
                timeout_seconds=request.timeout_seconds,
                images=request.images,
            )

            async def generate_once(
                provider_request: ProviderRequest = provider_request,
            ) -> ProviderResponse:
                provider = _SafetyReviewedProvider(
                    self._provider,
                    self._safety,
                    context,
                    request.prompt_name,
                    self._privacy,
                    request.lesson_safety_context,
                    low_latency=request.low_latency_safety,
                )
                if provider_request.tools and request.tool_executor is not None:
                    outcome = await run_tool_loop(
                        provider=provider,
                        request=provider_request,
                        execute=request.tool_executor,
                    )
                    return outcome.response_with_text()
                return await provider.generate(provider_request)

            try:
                response = await self._scheduler.execute(
                    priority,
                    generate_once,
                )
            except (ProviderUnavailableError, ProviderResponseError) as error:
                error_code = error.code
                break
            responses.append(response)
            compliance = self._compliance.inspect(response.text)
            if compliance.allowed or compliance.violations <= source_terms:
                accepted = response
                break
            error_code = "zero_tag_rejected"
            if attempt < self._max_compliance_retries:
                compliance_retries += 1
                user_content += ZERO_TAG_REWRITE_INSTRUCTION

        fallback_used = accepted is None
        if accepted is None:
            accepted = self._fallback.generate(
                request,
                user_content=rendered.user_content,
            )
        latency_ms = max(0, round((time.perf_counter() - started) * 1_000))
        input_tokens = sum(item.input_tokens for item in responses)
        output_tokens = sum(item.output_tokens for item in responses)
        thought_tokens = sum(item.thought_tokens for item in responses)
        cache_creation_input_tokens = sum(item.cache_creation_input_tokens for item in responses)
        cache_read_input_tokens = sum(item.cache_read_input_tokens for item in responses)
        estimated_cost = self._estimated_cost(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            thought_tokens=thought_tokens,
            cache_creation_input_tokens=cache_creation_input_tokens,
            cache_read_input_tokens=cache_read_input_tokens,
            model=accepted.model,
        )
        text = accepted.text
        for alias, original in lesson_characters.items():
            text = text.replace(alias, original)
        await self._safety.check(
            self._privacy.sanitize_text(
                text,
                pseudonym=self._privacy.pseudonym(request.student_id or request.requester_user_id),
                sensitive_terms=context.sensitive_terms,
            ),
            phase="final:" + request.prompt_name,
            context=context,
            lesson_context=request.lesson_safety_context,
        )
        call_id = await self._calls.record(
            AiCallAudit(
                context=context,
                template_id=template.id,
                service=request.service,
                priority=priority,
                provider=accepted.provider,
                model=accepted.model,
                status=(AiCallStatus.FALLBACK if fallback_used else AiCallStatus.SUCCEEDED),
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                thought_tokens=thought_tokens,
                latency_ms=latency_ms,
                estimated_cost_usd=estimated_cost,
                compliance_retries=compliance_retries,
                fallback_used=fallback_used,
                error_code=error_code,
                # Already on the safety context and simply never recorded, so
                # "what did one lesson cost" could only be asked of a time
                # window. A bad lesson id is not worth failing a call that has
                # already been paid for, so an unparseable one records as
                # nothing. L2.
                lesson_id=_lesson_uuid(request.lesson_safety_context),
                upload_id=_lesson_uuid(request.lesson_safety_context, field="upload_id"),
                cache_creation_input_tokens=cache_creation_input_tokens,
                cache_read_input_tokens=cache_read_input_tokens,
            )
        )
        return AiGenerationResult(
            text=text,
            provider=accepted.provider,
            model=accepted.model,
            prompt_name=template.name,
            prompt_version=template.version,
            fallback_used=fallback_used,
            compliance_retries=compliance_retries,
            call_id=call_id,
            stop_reason=accepted.stop_reason,
            input_tokens=input_tokens,
            output_tokens=accepted.output_tokens,
        )

    async def close(self) -> None:
        await self._scheduler.close()
        await self._provider.close()

    def _prices(self, model: str | None) -> tuple[Decimal, Decimal, Decimal, Decimal]:
        """The four per-million prices for the model that actually ran.

        One flat pair used to be applied to every model, and it was the
        cheapest one's. Of 2,626 recorded calls, 872 ran on Sonnet and were
        billed at Haiku's rate, so the all-time figure read $9.97 when it was
        about $15.70 - and Lydia has everything about pricing waiting on that
        number. A model nobody has priced falls back to the configured pair,
        which is the old behaviour and is at least explicit about it.
        """
        if self._prices_are_configured:
            return (
                self._input_cost,
                self._output_cost,
                self._cache_write_cost,
                self._cache_read_cost,
            )
        from nevo.ai_gateway.config import AiGatewaySettings

        published = AiGatewaySettings.MODEL_PRICES.get((model or "").strip())
        if published is None:
            # A dated snapshot ("claude-haiku-4-5-20251001") prices as its
            # family, since that is what the provider charges for it.
            for name, prices in AiGatewaySettings.MODEL_PRICES.items():
                if (model or "").strip().startswith(name):
                    published = prices
                    break
        if published is None:
            return (
                self._input_cost,
                self._output_cost,
                self._cache_write_cost,
                self._cache_read_cost,
            )
        return tuple(Decimal(value) for value in published)  # type: ignore[return-value]

    def _estimated_cost(
        self,
        *,
        input_tokens: int,
        output_tokens: int,
        thought_tokens: int,
        cache_creation_input_tokens: int,
        cache_read_input_tokens: int,
        model: str | None = None,
    ) -> Decimal:
        input_cost, output_cost, cache_write_cost, cache_read_cost = self._prices(model)
        return (
            Decimal(input_tokens) * input_cost
            + Decimal(output_tokens + thought_tokens) * output_cost
            + Decimal(cache_creation_input_tokens) * cache_write_cost
            + Decimal(cache_read_input_tokens) * cache_read_cost
        ) / ONE_MILLION


def _lesson_uuid(lesson_safety_context, *, field: str = "lesson_id") -> UUID | None:
    """The lesson id off the safety context, when it is one.

    The context carries it as a string because it is built from request data,
    and a value that does not parse must not cost us the audit row for a call
    the provider has already billed.
    """
    raw = getattr(lesson_safety_context, field, None)
    if not raw:
        return None
    try:
        return UUID(str(raw))
    except (ValueError, AttributeError, TypeError):
        return None


def public_ai_error(error: Exception) -> AiGatewayError:
    if isinstance(error, AiGatewayError):
        return error
    return AiGatewayError()


class _SafetyReviewedProvider:
    def __init__(
        self,
        provider,
        safety,
        context,
        prompt_name,
        privacy,
        lesson_safety_context=None,
        *,
        low_latency: bool = False,
    ):
        self.provider, self.safety, self.context, self.prompt_name, self.privacy = (
            provider,
            safety,
            context,
            prompt_name,
            privacy,
        )
        self.lesson_safety_context = lesson_safety_context
        #: AiGenerationRequest.low_latency_safety: screen the input beside the
        #: model, and leave a plain answer's screen to the final one.
        self.low_latency = low_latency

    async def generate(self, request):
        import asyncio
        import json

        material = request.user_content + "\n" + json.dumps(request.history, default=str)
        material = self.privacy.sanitize_text(
            material,
            pseudonym=self.privacy.pseudonym(
                self.context.student_id or self.context.requester_user_id
            ),
            sensitive_terms=self.context.sensitive_terms,
        )
        screen = self.safety.check(
            material,
            phase="input:" + self.prompt_name,
            context=self.context,
            lesson_context=self.lesson_safety_context,
        )
        if self.low_latency:
            # The model starts while the input is screened; its answer is only
            # used once the screen has passed. A blocked input cancels it.
            writing = asyncio.ensure_future(self.provider.generate(request))
            try:
                await screen
            except BaseException:
                writing.cancel()
                if writing.done() and not writing.cancelled():
                    writing.exception()  # read, so it is not reported as lost
                raise
            response = await writing
            if not response.tool_calls:
                # A plain answer: the gateway's final screen reads exactly this
                # text before anyone sees it, so screening it here too is the
                # same check twice. A tool call is still screened here, since
                # its arguments run before any final screen.
                return response
        else:
            await screen
            response = await self.provider.generate(request)
        output = (
            response.text
            + "\n"
            + json.dumps([call.arguments for call in response.tool_calls], default=str)
        )
        await self.safety.check(
            self.privacy.sanitize_text(
                output,
                pseudonym=self.privacy.pseudonym(
                    self.context.student_id or self.context.requester_user_id
                ),
                sensitive_terms=self.context.sensitive_terms,
            ),
            phase="output:" + self.prompt_name,
            context=self.context,
            lesson_context=self.lesson_safety_context,
        )
        return response
