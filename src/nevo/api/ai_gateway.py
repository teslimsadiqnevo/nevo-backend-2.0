from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field, field_validator

from nevo.ai_gateway.errors import (
    AiGatewayError,
    InvalidAiContextError,
    PromptTemplateNotFoundError,
)
from nevo.ai_gateway.service import AiGatewayService
from nevo.api.auth import PrincipalDependency
from nevo.api.casing import CAMEL_CONFIG
from nevo.api.dependencies import DatabaseSession
from nevo.api.product_common import require_school_actor, require_student_access
from nevo.domain.ai_gateway.entities import (
    AiGenerationRequest,
    AiGenerationResult,
)
from nevo.domain.ai_gateway.vocabulary import AiProviderName, AiService

router = APIRouter(prefix="/api/v1/ai", tags=["ai-gateway"])


class GenerateRequest(BaseModel):
    model_config = CAMEL_CONFIG

    service: AiService
    prompt_name: str = Field(min_length=2, max_length=120)
    variables: dict[str, str] = Field(min_length=1)
    student_id: UUID | None = None
    max_output_tokens: int = Field(default=1_024, ge=64, le=8_192)

    @field_validator("variables")
    @classmethod
    def bound_prompt_input(cls, value: dict[str, str]) -> dict[str, str]:
        if len(value) > 24:
            raise ValueError("At most 24 prompt variables are allowed.")
        for key, item in value.items():
            if not key or len(key) > 120 or len(item) > 100_000:
                raise ValueError("Prompt variables exceed the allowed size.")
        return value


class GenerateResponse(BaseModel):
    model_config = CAMEL_CONFIG

    text: str
    provider: AiProviderName
    model: str
    prompt_name: str
    prompt_version: int
    fallback_used: bool
    compliance_retries: int
    call_id: UUID

    @classmethod
    def from_result(cls, result: AiGenerationResult) -> "GenerateResponse":
        return cls(
            text=result.text,
            provider=result.provider,
            model=result.model,
            prompt_name=result.prompt_name,
            prompt_version=result.prompt_version,
            fallback_used=result.fallback_used,
            compliance_retries=result.compliance_retries,
            call_id=result.call_id,
        )


def get_ai_gateway(request: Request) -> AiGatewayService:
    service = getattr(request.app.state, "ai_gateway", None)
    if not isinstance(service, AiGatewayService):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "service_unavailable",
                "message": "AI generation is temporarily unavailable.",
            },
        )
    return service


AiGatewayDependency = Annotated[
    AiGatewayService,
    Depends(get_ai_gateway),
]


@router.post("/generate", response_model=GenerateResponse)
async def generate(
    payload: GenerateRequest,
    principal: PrincipalDependency,
    gateway: AiGatewayDependency,
    session: DatabaseSession,
) -> GenerateResponse:
    await require_school_actor(
        session,
        principal,
        roles={"teacher", "senco_admin", "other_admin"},
    )
    if payload.student_id is not None:
        await require_student_access(session, principal, payload.student_id)
    try:
        result = await gateway.generate(
            AiGenerationRequest(
                requester_user_id=principal.user_id,
                service=payload.service,
                prompt_name=payload.prompt_name,
                variables=payload.variables,
                student_id=payload.student_id,
                max_output_tokens=payload.max_output_tokens,
            )
        )
    except AiGatewayError as error:
        raise public_ai_error(error, audience="teacher") from error
    return GenerateResponse.from_result(result)


#: Lydia, 26 November 2026: two lines for a child, not three. Three would hand
#: a child a map of where the welfare threshold sits; two tells them only
#: that names are treated specially. Everything that is not a name alone
#: keeps the trusted-adult line - and when in doubt it is the trusted-adult
#: line, which she called load-bearing.
LEARNER_LINES = {
    "names_person": "I can't talk about other people. Ask me again without the name and I'll help.",
    "trusted_adult": (
        "I can't help with this one. Please talk to a trusted adult, like your teacher "
        "or someone at home."
    ),
}


def learner_block_reason(error) -> Literal["names_person", "trusted_adult"]:
    """names_person only when the sole concern is a name; trusted_adult otherwise."""

    categories = set(error.categories or ())
    if error.disposition != "safeguard" and categories == {"privacy_abuse"}:
        return "names_person"
    return "trusted_adult"


def public_ai_error(
    error: AiGatewayError,
    *,
    audience: Literal["learner", "teacher"],
    about: Literal["lesson", "question", "report"] = "lesson",
    individual: bool = False,
    child: bool = False,
) -> HTTPException:
    """Turn a gateway failure into something the caller can show.

    ``about`` says what was being checked, because a teacher refused on Ask
    Nevo was being told "this lesson content did not pass the safety review"
    about a question she had just typed. The app does not show it today, but
    an untrue sentence sitting in a 403 is one somebody eventually reads.
    """
    from nevo.ai_gateway.safety import SafetyBlocked, SafetyUnavailable

    status_code = status.HTTP_400_BAD_REQUEST
    if isinstance(error, PromptTemplateNotFoundError):
        status_code = status.HTTP_404_NOT_FOUND
    elif isinstance(error, InvalidAiContextError):
        status_code = status.HTTP_403_FORBIDDEN
    elif isinstance(error, SafetyBlocked):
        status_code = status.HTTP_403_FORBIDDEN
    elif isinstance(error, SafetyUnavailable):
        status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    message = error.public_message
    if isinstance(error, SafetyBlocked) and audience == "teacher":
        message = (
            "This lesson content did not pass the safety review. "
            "Please review the wording and try again."
            if about == "lesson"
            # S74: a progress report draft is Nevo's own writing, so there is
            # no lesson and nothing for the SENCo to reword.
            else "Nevo's safety check held back the report draft it wrote, so "
            "nothing has been saved. Nothing you did caused it. Try again. If it "
            "happens again, use Share feedback in Settings."
            if about == "report"
            else "The safety review held this question back, so Nevo has not "
            "answered it. Rephrasing it usually helps. If a child's name is in "
            "the question, leaving it out will."
        )
    detail: dict[str, object] = {"code": error.code, "message": message}
    if isinstance(error, SafetyBlocked) and audience == "learner":
        # S2. A child who typed a friend's name was told to talk to a trusted
        # adult, which Lydia ruled wrong on 11 November. Two values only
        # (her ruling of 26 November), never the categories themselves, and
        # the message is her line for that reason.
        reason = learner_block_reason(error)
        detail["reason"] = reason
        detail["message"] = LEARNER_LINES[reason]
        if individual and reason == "trusted_adult":
            # A /me learner has no teacher (nevo.notifications.me_copy).
            from nevo.notifications import me_copy

            detail["message"] = me_copy.ME_TRUSTED_ADULT_LINE
        if error.concern is not None:
            # Lydia, 29 December: the numbers are shown everywhere, because the
            # adult they would talk to may be the problem.
            from nevo.notifications import me_copy

            paragraphs, lines = me_copy.help_for_learner(
                concern=error.concern,
                self_harm="self_harm" in error.categories,
                individual=individual,
                child=child or not individual,
            )
            detail["message"] = "\n\n".join(paragraphs)
            detail["helplines"] = [
                {"name": line.name, "numbers": list(line.numbers)} for line in lines
            ]
    if isinstance(error, SafetyBlocked) and audience == "teacher":
        # Which of Lydia's two lines applies. She has one for a block that
        # names someone and one for everything else, and the 403 carried no
        # way to tell them apart, so the app had to show the general line for
        # every block.
        #
        # Deliberately two values and not the category list: the categories
        # are our own vocabulary, they change as the policy changes, and a
        # teacher is never told which rule fired.
        #
        # Teacher only. A child gets one line whatever the reason, and there
        # is no sense putting the shape of the refusal in a response destined
        # for a child's device.
        detail["reason"] = (
            "names_person" if "privacy_abuse" in (error.categories or ()) else "other"
        )
        if error.event_id is not None:
            detail["safetyEventId"] = str(error.event_id)
            detail["reasonCategory"] = error.categories[0] if error.categories else "unspecified"
            # S133: the held wording is about lesson sections; a held
            # report draft or question keeps its own line.
            if error.disposition == "hold" and about == "lesson":
                detail["message"] = (
                    "This lesson content is held for safety review. "
                    "Other sections have not been changed."
                )
    return HTTPException(status_code=status_code, detail=detail)
