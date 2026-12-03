from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.access import accessible_students
from nevo.domain.ai_gateway.entities import (
    AiCallAudit,
    AiRequestContext,
    PromptTemplate,
)
from nevo.ai_gateway.errors import InvalidAiContextError
from nevo.ai_gateway.privacy import AiPrivacyGuard
from nevo.db.models.account import School, User
from nevo.db.models.ai_gateway import AiGatewayCall, AiPromptTemplate
from nevo.db.models.consent import ParentLink
from nevo.domain.accounts.vocabulary import UserRole, UserStatus
from nevo.domain.ai_gateway.vocabulary import AiService


class SqlAlchemyPromptTemplateRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def active(
        self,
        *,
        name: str,
        service: AiService,
    ) -> PromptTemplate | None:
        async with self._sessions() as session:
            record = await session.scalar(
                select(AiPromptTemplate).where(
                    AiPromptTemplate.name == name,
                    AiPromptTemplate.service == service,
                    AiPromptTemplate.active.is_(True),
                )
            )
        if record is None:
            return None
        return PromptTemplate(
            id=record.id,
            service=record.service,
            name=record.name,
            version=record.version,
            system_template=record.system_template,
            user_template=record.user_template,
            required_variables=frozenset(record.required_variables),
        )


class SqlAlchemyAiCallRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def resolve_context(
        self,
        *,
        requester_user_id: UUID,
        student_id: UUID | None,
    ) -> AiRequestContext:
        async with self._sessions() as session:
            requester = await session.scalar(
                select(User).where(
                    User.id == requester_user_id,
                    User.status != UserStatus.DEACTIVATED,
                )
            )
            if requester is None:
                raise InvalidAiContextError
            resolved_student_id = student_id
            if student_id is not None:
                student = await session.scalar(
                    select(User.id).where(
                        User.id == student_id,
                        User.school_id == requester.school_id,
                        User.role == UserRole.STUDENT,
                        User.status != UserStatus.DEACTIVATED,
                    )
                )
                if student is None:
                    raise InvalidAiContextError
            sensitive_terms = await self._sensitive_terms(
                session,
                requester=requester,
                student_id=resolved_student_id,
            )
        return AiRequestContext(
            requester_user_id=requester.id,
            school_id=requester.school_id,
            student_id=resolved_student_id,
            sensitive_terms=tuple(sorted(sensitive_terms)),
        )

    @staticmethod
    async def _sensitive_terms(
        session: AsyncSession,
        *,
        requester: User,
        student_id: UUID | None,
    ) -> set[tuple[str, str]]:
        """Names the guard should strike out of free prose.

        Every learner this actor can see, plus the requester and the student
        in question. It has to be the accessible set, not just the named
        student: a question can mention a learner the caller never identified
        in the request, and that name would otherwise reach the provider in
        the clear.

        Bounded by class for a teacher rather than covering the school, so it
        stays a handful of rows on each call.
        """
        terms: set[tuple[str, str]] = set()
        if requester.school_id is not None:
            school_name = await session.scalar(
                select(School.name).where(School.id == requester.school_id)
            )
            if school_name:
                terms.add((school_name, "the school"))

        for learner in await accessible_students(session, requester):
            _add_person(terms, learner.id, learner.first_name, learner.last_name, learner.email)

        subject_ids = [requester.id]
        if student_id is not None:
            subject_ids.append(student_id)
        people = await session.execute(
            select(User.id, User.first_name, User.last_name, User.email).where(
                User.id.in_(subject_ids)
            )
        )
        for person_id, first_name, last_name, email in people:
            _add_person(terms, person_id, first_name, last_name, email)

        if student_id is not None:
            parents = await session.execute(
                select(
                    ParentLink.parent_name,
                    ParentLink.parent_contact,
                ).where(ParentLink.student_id == student_id)
            )
            for parent_name, parent_contact in parents:
                for value in (parent_name, parent_contact):
                    if value:
                        terms.add((value, "their parent"))
        return terms

    async def record(self, audit: AiCallAudit) -> UUID:
        call_id = uuid4()
        async with self._sessions.begin() as session:
            session.add(
                AiGatewayCall(
                    id=call_id,
                    school_id=audit.context.school_id,
                    requester_user_id=audit.context.requester_user_id,
                    student_id=audit.context.student_id,
                    prompt_template_id=audit.template_id,
                    lesson_id=audit.lesson_id,
                    upload_id=audit.upload_id,
                    service=audit.service,
                    priority=int(audit.priority),
                    provider=audit.provider,
                    model=audit.model,
                    status=audit.status,
                    input_tokens=audit.input_tokens,
                    output_tokens=audit.output_tokens,
                    thought_tokens=audit.thought_tokens,
                    cache_creation_input_tokens=audit.cache_creation_input_tokens,
                    cache_read_input_tokens=audit.cache_read_input_tokens,
                    latency_ms=audit.latency_ms,
                    estimated_cost_usd=audit.estimated_cost_usd,
                    compliance_retries=audit.compliance_retries,
                    fallback_used=audit.fallback_used,
                    error_code=audit.error_code,
                )
            )
        return call_id


def _add_person(
    terms: set[tuple[str, str]],
    person_id: UUID,
    first_name: str | None,
    last_name: str | None,
    email: str | None,
) -> None:
    """Every way of naming one person maps to that person's own pseudonym."""
    pseudonym = AiPrivacyGuard.pseudonym(person_id)
    for value in (first_name, last_name, email):
        if value:
            terms.add((value, pseudonym))
    full_name = " ".join(part for part in (first_name, last_name) if part)
    if full_name:
        terms.add((full_name, pseudonym))
