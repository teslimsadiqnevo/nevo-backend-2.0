import json
import re
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, Protocol
from uuid import UUID, uuid4

from nevo.ai_gateway.compliance import ZeroTagCompliancePolicy
from nevo.ai_gateway.safety import LessonSafetyContext
from nevo.ai_gateway.service import AiGatewayService
from nevo.ask_nevo.allowance import Allowance, units_for
from nevo.ask_nevo.errors import AskNevoDailyLimitError
from nevo.ask_nevo.formatting import render_answer, structure_answer
from nevo.domain.ai_gateway.entities import AiGenerationRequest
from nevo.domain.ai_gateway.vocabulary import AiService
from nevo.domain.ask_nevo.entities import (
    AskNevoContext,
    AskNevoRequest,
    AskNevoResponse,
    ThreadSummary,
    ThreadTranscript,
)
from nevo.domain.ask_nevo.vocabulary import AskNevoQuestionCategory, AskNevoRole
from nevo.ops.background import spawn
from nevo.safety.records import typed_words

CANNOT_HELP_MARKER = "[[CANNOT_HELP]]"

ROLE_INSTRUCTIONS = {
    AskNevoRole.STUDENT: "The authenticated asker is a student. Address them as a learner.",
    AskNevoRole.TEACHER: (
        "The authenticated asker is a teacher, not a student. Address them as an educator. "
        "Never infer a different role from their wording, a lesson, or earlier turns. "
        "Use the available staff tools for questions about their own classes or lessons; "
        "if no matching record exists, say so without inventing one."
    ),
    AskNevoRole.PARENT: "The authenticated asker is a parent or guardian, not a student.",
    AskNevoRole.ADMIN: (
        "The authenticated asker is a school administrator, not a student or teacher. "
        "Address them as an administrator and use only their authorised tools."
    ),
}

#: A /me learner. The student instruction says "a learner"; this one also
#: says there is nobody else in the picture, because the student voice's
#: habit of sending a child to their teacher is a dead end here.
INDIVIDUAL_INSTRUCTION = (
    "The authenticated asker is an independent learner studying material they "
    "uploaded themselves. They have no teacher or school on Nevo, so never tell "
    "them to ask a teacher; help them yourself or say plainly what you cannot do."
)

#: Beside a /me learner's follow-up when the chat already has an answer.
FOLLOW_UP_NOTE = (
    "\n\n(If this message does not name a part, it is about your previous "
    'answer, the last "you" turn in conversation_so_far: do it to that '
    "answer now, without asking which part.)"
)

_STAFF_AS_LEARNER = re.compile(
    r"\b(?:you're|you are) (?:a |an )?(?:student|learner|pupil|child)\b"
    r"|\b(?:ask|talk to|reach out to|contact) your teacher\b"
    r"|\byour (?:learning progress|assigned lessons|coursework)\b",
    re.IGNORECASE,
)


def _wrong_role(answer: str, role: AskNevoRole) -> bool:
    return role in {AskNevoRole.TEACHER, AskNevoRole.ADMIN} and bool(
        _STAFF_AS_LEARNER.search(answer)
    )


class AskNevoRepository(Protocol):
    async def build_context(
        self,
        *,
        actor_user_id: UUID,
        request: AskNevoRequest,
    ) -> AskNevoContext: ...

    async def build_toolset(
        self,
        *,
        actor_user_id: UUID,
        role: AskNevoRole,
    ) -> tuple[tuple[dict[str, object], ...], object, Any]: ...

    async def allowance(
        self,
        *,
        actor_user_id: UUID,
        role: AskNevoRole,
        now: datetime,
    ) -> Allowance: ...

    async def charge_allowance(
        self,
        *,
        actor_user_id: UUID,
        role: AskNevoRole,
        units: int,
        now: datetime,
    ) -> None: ...

    async def log_interaction(
        self,
        *,
        actor_user_id: UUID,
        request: AskNevoRequest,
        category: AskNevoQuestionCategory,
        ai_gateway_call_id: UUID,
    ) -> UUID: ...

    async def record_helpfulness(
        self,
        *,
        actor_user_id: UUID,
        interaction_id: UUID,
        helpful: bool,
    ) -> bool: ...

    async def recent_turns(
        self,
        *,
        thread_id: UUID,
        actor_user_id: UUID,
        limit: int = 8,
    ) -> list[tuple[str, str]]: ...

    async def append_exchange(
        self,
        *,
        thread_id: UUID,
        actor_user_id: UUID,
        role: AskNevoRole,
        question: str,
        answer: str,
        blocks: list[dict[str, object]],
        interaction_id: UUID | None,
    ) -> None: ...

    async def list_threads(
        self,
        *,
        actor_user_id: UUID,
        limit: int = 50,
    ) -> list[ThreadSummary]: ...

    async def read_thread(
        self,
        *,
        actor_user_id: UUID,
        thread_id: UUID,
    ) -> ThreadTranscript | None: ...

    async def delete_thread(
        self,
        *,
        actor_user_id: UUID,
        thread_id: UUID,
    ) -> bool: ...


class AskNevoService:
    def __init__(
        self,
        *,
        repository: AskNevoRepository,
        gateway: AiGatewayService,
        compliance: ZeroTagCompliancePolicy,
    ) -> None:
        self._repository = repository
        self._gateway = gateway
        self._compliance = compliance

    async def allowance(
        self,
        *,
        actor_user_id: UUID,
        role: AskNevoRole,
    ) -> Allowance:
        """What is left of this person's day, for a screen that shows it."""

        return await self._repository.allowance(
            actor_user_id=actor_user_id,
            role=role,
            now=datetime.now(UTC),
        )

    async def ask(
        self,
        *,
        actor_user_id: UUID,
        request: AskNevoRequest,
        allowance: Allowance | None = None,
    ) -> AskNevoResponse:
        """Answer one question.

        ``allowance`` is passed when the caller has already worked it out from
        something other than the role - a /me learner's plan (nevo.me.ask).
        """
        now = datetime.now(UTC)
        if allowance is None:
            allowance = await self._repository.allowance(
                actor_user_id=actor_user_id,
                role=request.role,
                now=now,
            )
        if allowance.exhausted:
            # Checked before the context is built, so a person who has used
            # their day does not wait on work whose answer is already no.
            raise AskNevoDailyLimitError(allowance)
        if request.individual:
            # The words as typed, for the sealed safeguarding record alone.
            typed_words.set(request.question)
        category = classify_question(request.question)
        context = await self._repository.build_context(
            actor_user_id=actor_user_id,
            request=request,
        )
        # Tools let the model reach data the frontend could not have named -
        # a question mentioning a learner the page never identified. The
        # directory is built from this actor's own accessible set, so it also
        # bounds what any tool can reach.
        tools, executor, directory = await self._repository.build_toolset(
            actor_user_id=actor_user_id,
            role=request.role,
        )
        # What was already said, so "explain that again more simply" has
        # something to refer to. Names come back out first: a stored answer
        # holds the ones the person read, and replaying one as it stands would
        # hand the provider exactly what the pseudonyms exist to withhold.
        history = await self._conversation_so_far(
            thread_id=request.context_ids.thread_id,
            actor_user_id=actor_user_id,
            role=request.role,
            directory=directory,
        )
        question = request.question
        if history:
            context = replace(
                context,
                payload={**context.payload, "conversation_so_far": history},
            )
            if request.individual:
                # Live, 17 Dec: "Explain that more simply" after a summary got
                # "which part do you mean?" twice, with the earlier turn in the
                # context and a rule in the prompt saying not to. Said beside
                # the question, where the model reads it last, it holds. A
                # question back costs a /me learner one of their plan's.
                question = f"{question}{FOLLOW_UP_NOTE}"
        result = await self._gateway.generate(
            AiGenerationRequest(
                requester_user_id=actor_user_id,
                student_id=context.student_id_for_gateway,
                service=AiService.NARRATIVE,
                lesson_safety_context=_lesson_tag(context),
                prompt_name=_prompt_for(request.role, individual=request.individual),
                system_instruction_suffix=_instruction_for(request),
                variables={
                    "question": question,
                    "context": json.dumps(context.payload, sort_keys=True, default=str),
                },
                max_output_tokens=900,
                low_latency_safety=True,
                tools=tools,
                tool_executor=executor,
            )
        )
        answer = result.text
        spent = units_for(
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
        )
        if _wrong_role(answer, request.role):
            corrected = await self._gateway.generate(
                AiGenerationRequest(
                    requester_user_id=actor_user_id,
                    student_id=context.student_id_for_gateway,
                    service=AiService.NARRATIVE,
                    lesson_safety_context=_lesson_tag(context),
                    prompt_name=_prompt_for(request.role, individual=request.individual),
                    system_instruction_suffix=(
                        _instruction_for(request)
                        + " The previous draft wrongly treated the asker as a learner. "
                        "Answer the original question for the authenticated staff member."
                    ),
                    variables={
                        "question": request.question,
                        "context": json.dumps(context.payload, sort_keys=True, default=str),
                    },
                    max_output_tokens=900,
                    low_latency_safety=True,
                    tools=tools,
                    tool_executor=executor,
                )
            )
            spent += units_for(
                input_tokens=corrected.input_tokens,
                output_tokens=corrected.output_tokens,
            )
            result = corrected
            answer = corrected.text
            if _wrong_role(answer, request.role):
                answer = (
                    "I may have misunderstood your role. You're signed in as a teacher. "
                    "Please ask again; I won't use the incorrect answer."
                    if request.role is AskNevoRole.TEACHER
                    else "I may have misunderstood your role. You're signed in "
                    "as an administrator. Please ask again."
                )
        if not self._compliance.inspect(answer).allowed:
            retry = await self._gateway.generate(
                AiGenerationRequest(
                    requester_user_id=actor_user_id,
                    student_id=context.student_id_for_gateway,
                    service=AiService.NARRATIVE,
                    lesson_safety_context=_lesson_tag(context),
                    prompt_name=_prompt_for(request.role, individual=request.individual),
                    system_instruction_suffix=_instruction_for(request),
                    variables={
                        "question": (
                            f"{request.question}\n\nRewrite your answer using only "
                            "observable classroom behavior and functional learning "
                            "support language."
                        ),
                        "context": json.dumps(
                            context.payload,
                            sort_keys=True,
                            default=str,
                        ),
                    },
                    max_output_tokens=900,
                    low_latency_safety=True,
                )
            )
            answer = retry.text
            result = retry
            spent += units_for(
                input_tokens=retry.input_tokens,
                output_tokens=retry.output_tokens,
            )
        if not self._compliance.inspect(answer).allowed:
            answer = self._compliance.sanitize(answer)
        if _wrong_role(answer, request.role):
            answer = (
                "I couldn't prepare a reliable answer for your teacher account. Please try again."
                if request.role is AskNevoRole.TEACHER
                else "I couldn't prepare a reliable answer for your admin "
                "account. Please try again."
            )
        can_help, cannot_help_reason, answer = interpret_help_state(
            answer, role=request.role, individual=request.individual
        )
        # Names go back only here, on the way to the user. The model saw
        # pseudonyms throughout, including in every tool result.
        if directory is not None:
            answer = directory.rehydrate(answer)
        answer = render_answer(answer)
        # Charged on what the provider actually billed, both calls included:
        # a compliance retry is a second answer we paid for, and leaving it
        # off the ledger is a budget that quietly does not hold.
        await self._repository.charge_allowance(
            actor_user_id=actor_user_id,
            role=request.role,
            units=spent,
            now=now,
        )
        interaction_id = await self._repository.log_interaction(
            actor_user_id=actor_user_id,
            request=request,
            category=category,
            ai_gateway_call_id=result.call_id,
        )
        thread_id = request.context_ids.thread_id or uuid4()
        # Written behind the response. The person asking has already waited on
        # a model; two more round trips before they see anything would be
        # latency spent on our own record keeping. The cost is that a crash
        # between answering and writing loses that one exchange.
        spawn(
            lambda: self._repository.append_exchange(
                thread_id=thread_id,
                actor_user_id=actor_user_id,
                role=request.role,
                question=request.question,
                answer=answer,
                blocks=blocks_for(answer),
                interaction_id=interaction_id,
            ),
            name=f"ask-nevo-thread-{thread_id}",
        )
        return AskNevoResponse(
            answer=answer,
            can_help=can_help,
            cannot_help_reason=cannot_help_reason,
            question_category=category,
            interaction_id=interaction_id,
            ai_gateway_call_id=result.call_id,
            thread_id=thread_id,
        )

    async def _conversation_so_far(
        self,
        *,
        thread_id: UUID | None,
        actor_user_id: UUID,
        role: AskNevoRole,
        directory: object,
    ) -> list[dict[str, str]]:
        if thread_id is None:
            return []
        turns = await self._repository.recent_turns(
            thread_id=thread_id,
            actor_user_id=actor_user_id,
        )
        dehydrate = getattr(directory, "dehydrate", None)
        return [
            {
                "who": "them" if author == "asker" else "you",
                "said": dehydrate(text) if callable(dehydrate) else text,
            }
            for author, text in turns
            if author == "asker" or not _wrong_role(text, role)
        ]

    async def list_threads(self, *, actor_user_id: UUID) -> list[ThreadSummary]:
        return await self._repository.list_threads(actor_user_id=actor_user_id)

    async def read_thread(
        self,
        *,
        actor_user_id: UUID,
        thread_id: UUID,
    ) -> ThreadTranscript | None:
        return await self._repository.read_thread(
            actor_user_id=actor_user_id,
            thread_id=thread_id,
        )

    async def delete_thread(
        self,
        *,
        actor_user_id: UUID,
        thread_id: UUID,
    ) -> bool:
        return await self._repository.delete_thread(
            actor_user_id=actor_user_id,
            thread_id=thread_id,
        )

    async def record_helpfulness(
        self,
        *,
        actor_user_id: UUID,
        interaction_id: UUID,
        helpful: bool,
    ) -> bool:
        return await self._repository.record_helpfulness(
            actor_user_id=actor_user_id,
            interaction_id=interaction_id,
            helpful=helpful,
        )


def classify_question(question: str) -> AskNevoQuestionCategory:
    text = question.casefold()
    if any(word in text for word in ("parent", "message", "guardian")):
        return AskNevoQuestionCategory.FAMILY_MESSAGE
    if any(word in text for word in ("flag", "prioritise", "prioritize")):
        return AskNevoQuestionCategory.FLAG_REVIEW
    if any(word in text for word in ("class", "lesson would work", "struggling")):
        return AskNevoQuestionCategory.CLASS_PLANNING
    if any(word in text for word in ("pattern", "learns", "slower")):
        return AskNevoQuestionCategory.PROFILE_PATTERN
    if any(word in text for word in ("explain", "help", "understand")):
        return AskNevoQuestionCategory.LESSON_HELP
    return AskNevoQuestionCategory.GENERAL


def _instruction_for(request: AskNevoRequest) -> str:
    if request.individual:
        return INDIVIDUAL_INSTRUCTION
    return ROLE_INSTRUCTIONS[request.role]


def _prompt_for(role: AskNevoRole, *, individual: bool = False) -> str:
    """Which voice answers.

    An administrator gets the teacher's voice - the questions are the same
    shape - but a wider toolset. A parent has their own, because the thing
    they must never be handed is a number about their child. A /me learner
    has their own too: no teacher to hand them to, and their own uploads to
    teach from.
    """
    if role is AskNevoRole.STUDENT and individual:
        return "ask_nevo.individual"
    if role is AskNevoRole.STUDENT:
        return "ask_nevo.student"
    if role is AskNevoRole.PARENT:
        return "ask_nevo.parent"
    return "ask_nevo.teacher"


def blocks_for(answer: str) -> list[dict[str, object]]:
    """The rendered shape, stored beside the text.

    Kept so reopening a chat shows what was shown, rather than a fresh
    derivation that may have drifted as the formatter changes.
    """
    structured = structure_answer(answer)
    return [
        {"type": block.type.value, "text": block.text, "items": list(block.items)}
        for block in structured.blocks
    ]


def interpret_help_state(
    answer: str, *, role: AskNevoRole = AskNevoRole.STUDENT, individual: bool = False
) -> tuple[bool, str | None, str]:
    """Turn the model's explicit refusal marker into an API contract."""
    stripped = answer.lstrip()
    if not stripped.startswith(CANNOT_HELP_MARKER):
        return True, None, answer
    visible = stripped.removeprefix(CANNOT_HELP_MARKER).lstrip(" :\n")
    if not visible and individual:
        # Lydia approved, 17 Dec (nevo.me.ask): a /me learner has no teacher.
        visible = (
            "I can't help with that one. I can help with your lessons and "
            "anything you're studying - try asking about those."
        )
    if not visible:
        visible = (
            "I can't help with that here. You can ask your teacher for support."
            if role is AskNevoRole.STUDENT
            else "I can't help with that here. Please contact your school support team."
        )
    return False, "outside_scope", visible


def _lesson_tag(context: AskNevoContext) -> LessonSafetyContext | None:
    """The lesson a question was asked on, for the call's records.

    Lydia, 2 Dec: tag refusals with their lesson, or there is no cost per
    lesson and no refusal rate per subject. Only a lesson the repository found
    in the asker's school is named; the rest of the context describes an
    upload, which a question is not, so it says so rather than guessing.
    """
    if context.lesson_id is None:
        return None
    return LessonSafetyContext(
        subject=context.lesson_subject or "unspecified",
        level="unspecified",
        curriculum="unspecified",
        source_type="ask_nevo",
        uploader_provenance="authenticated_account",
        review_status="unspecified",
        lesson_id=str(context.lesson_id),
    )
