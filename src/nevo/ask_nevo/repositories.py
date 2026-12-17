from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.ask_nevo.allowance import Allowance, next_reset, school_day
from nevo.ask_nevo.directory import PseudonymDirectory
from nevo.ask_nevo.tools import ToolContext, execute_tool, schemas_for
from nevo.db.models.account import Class, User
from nevo.db.models.ask_nevo import (
    AskNevoDailyUsage,
    AskNevoInteraction,
    AskNevoMessage,
    AskNevoThread,
)
from nevo.db.models.attention_flag import AttentionFlag, Escalation
from nevo.db.models.content import Lesson, LessonSegment
from nevo.db.models.learner_profile import LearnerProfile
from nevo.db.models.signal_event import LessonSession
from nevo.db.models.teacher_assignment import TeacherClassAssignment
from nevo.domain.ask_nevo.entities import (
    AskNevoContext,
    AskNevoRequest,
    ThreadMessage,
    ThreadSummary,
    ThreadTranscript,
)
from nevo.domain.ask_nevo.vocabulary import (
    AskNevoMessageAuthor,
    AskNevoQuestionCategory,
    AskNevoRole,
)
from nevo.intelligence.learner_scope import is_individual


def _teacher_thread_expired(thread: AskNevoThread, *, now: datetime | None = None) -> bool:
    if thread.role != AskNevoRole.TEACHER:
        return False
    created = thread.created_at
    if created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    return created <= (now or datetime.now(UTC)) - timedelta(days=90)


class SqlAlchemyAskNevoRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def build_context(
        self,
        *,
        actor_user_id: UUID,
        request: AskNevoRequest,
    ) -> AskNevoContext:
        async with self._sessions() as session:
            actor = await session.get(User, actor_user_id)
            payload: dict[str, object] = {
                "role": request.role.value,
                "current_page": request.current_page,
                "context_ids": _context_ids_payload(request),
                "actor": _user_payload(actor),
            }
            student_id = request.context_ids.student_id
            if student_id is not None:
                student = await session.get(User, student_id)
                profile = await session.scalar(
                    select(LearnerProfile).where(LearnerProfile.learner_id == student_id)
                )
                flags = (
                    await session.scalars(
                        select(AttentionFlag)
                        .where(AttentionFlag.student_id == student_id)
                        .order_by(AttentionFlag.generated_at.desc())
                        .limit(5)
                    )
                ).all()
                sessions = (
                    await session.scalars(
                        select(LessonSession)
                        .where(LessonSession.student_id == student_id)
                        .order_by(LessonSession.started_at.desc())
                        .limit(5)
                    )
                ).all()
                escalations = (
                    await session.scalars(
                        select(Escalation)
                        .where(Escalation.student_id == student_id)
                        .order_by(Escalation.generated_at.desc())
                        .limit(3)
                    )
                ).all()
                payload["student"] = _user_payload(student)
                payload["learner_profile"] = _profile_payload(profile)
                payload["recent_flags"] = [
                    {
                        "flag_type": flag.flag_type.value,
                        "description": flag.description,
                        "generated_at": flag.generated_at,
                    }
                    for flag in flags
                ]
                payload["recent_sessions"] = [
                    {
                        "id": str(item.id),
                        "lesson_id": str(item.lesson_id),
                        "started_at": item.started_at,
                        "completion_status": item.completion_status.value,
                        "break_count": item.break_count,
                    }
                    for item in sessions
                ]
                payload["recent_escalations"] = [
                    {
                        "teacher_id": str(item.teacher_id),
                        "teacher_note": item.teacher_note,
                        "generated_at": item.generated_at,
                    }
                    for item in escalations
                ]
            if request.context_ids.class_id is not None:
                school_class = await session.get(Class, request.context_ids.class_id)
                assignments = (
                    await session.scalars(
                        select(TeacherClassAssignment).where(
                            TeacherClassAssignment.class_id == request.context_ids.class_id,
                            TeacherClassAssignment.removed_at.is_(None),
                        )
                    )
                ).all()
                payload["class"] = {
                    "id": str(school_class.id) if school_class else None,
                    "name": school_class.name if school_class else None,
                    "teacher_ids": [str(item.teacher_id) for item in assignments],
                }
            lesson = None
            if actor is not None and is_individual(actor):
                payload.update(await _own_learning_payload(session, actor))
            if (
                request.context_ids.lesson_id is not None
                and actor is not None
                and (is_individual(actor))
            ):
                # A /me learner's own upload, and only that: a school-less
                # lesson matches a school-less actor on school alone, which
                # would be anybody's.
                found = await session.get(Lesson, request.context_ids.lesson_id)
                if (
                    found is not None
                    and found.school_id is None
                    and found.created_by_user_id == actor.id
                ):
                    lesson = found
                    payload["lesson"] = await _own_lesson_payload(
                        session, found, request.context_ids.segment_id
                    )
            elif request.context_ids.lesson_id is not None:
                payload["lesson"] = {
                    "id": str(request.context_ids.lesson_id),
                    "segment_id": request.context_ids.segment_id,
                    "note": "Lesson body is supplied by frontend/parser when available.",
                }
                found = await session.get(Lesson, request.context_ids.lesson_id)
                if found is not None and actor is not None and found.school_id == actor.school_id:
                    lesson = found
            return AskNevoContext(
                payload=payload,
                student_id_for_gateway=student_id,
                lesson_id=lesson.id if lesson else None,
                lesson_subject=lesson.subject if lesson else None,
            )

    async def allowance(
        self,
        *,
        actor_user_id: UUID,
        role: AskNevoRole,
        now: datetime,
    ) -> Allowance:
        """What is left of this person's day."""

        day = school_day(now)
        async with self._sessions() as session:
            row = await session.scalar(
                select(AskNevoDailyUsage).where(
                    AskNevoDailyUsage.actor_user_id == actor_user_id,
                    AskNevoDailyUsage.usage_date == day,
                )
            )
        return Allowance(
            role=role,
            day=day,
            spent_units=row.units_spent if row else 0,
            exchanges=row.exchanges if row else 0,
            resets_at=next_reset(now),
        )

    async def charge_allowance(
        self,
        *,
        actor_user_id: UUID,
        role: AskNevoRole,
        units: int,
        now: datetime,
    ) -> None:
        """Charge what the answer actually cost.

        After the answer rather than before it: an estimate charged up front
        is wrong in both directions, and a person who was refused an answer
        they never received would have paid for it.
        """

        day = school_day(now)
        async with self._sessions.begin() as session:
            await session.execute(
                insert(AskNevoDailyUsage)
                .values(
                    actor_user_id=actor_user_id,
                    usage_date=day,
                    role=role,
                    units_spent=units,
                    exchanges=1,
                )
                .on_conflict_do_update(
                    index_elements=["actor_user_id", "usage_date"],
                    set_={
                        "units_spent": AskNevoDailyUsage.units_spent + units,
                        "exchanges": AskNevoDailyUsage.exchanges + 1,
                    },
                )
            )

    async def log_interaction(
        self,
        *,
        actor_user_id: UUID,
        request: AskNevoRequest,
        category: AskNevoQuestionCategory,
        ai_gateway_call_id: UUID,
    ) -> UUID:
        interaction_id = uuid4()
        async with self._sessions.begin() as session:
            session.add(
                AskNevoInteraction(
                    id=interaction_id,
                    actor_user_id=actor_user_id,
                    role=request.role,
                    current_page=request.current_page,
                    context_ids=_context_ids_payload(request),
                    question_category=category,
                    ai_gateway_call_id=ai_gateway_call_id,
                )
            )
        return interaction_id

    async def recent_turns(
        self,
        *,
        thread_id: UUID,
        actor_user_id: UUID,
        limit: int = 8,
    ) -> list[tuple[str, str]]:
        """The last few turns of a conversation, oldest first.

        Bounded because a long chat would otherwise grow the prompt without
        limit, and the turns that matter to a follow-up are the recent ones.
        Returns ``(author, text)`` pairs.
        """
        async with self._sessions() as session:
            thread = await session.get(AskNevoThread, thread_id)
            if (
                thread is None
                or thread.actor_user_id != actor_user_id
                or thread.deleted_at is not None
                or _teacher_thread_expired(thread)
            ):
                return []
            messages = list(
                await session.scalars(
                    select(AskNevoMessage)
                    .where(AskNevoMessage.thread_id == thread_id)
                    .order_by(AskNevoMessage.sequence.desc())
                    .limit(limit)
                )
            )
        return [(item.author.value, item.body) for item in reversed(messages)]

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
    ) -> None:
        """Write one question and its answer into a conversation.

        Called after the answer has gone out, never before: the person asking
        has already waited on a model, and two more round trips before they
        see anything would be latency spent on our own record keeping.
        """
        async with self._sessions.begin() as session:
            actor = await session.get(User, actor_user_id)
            if actor is None:
                return
            thread = await session.get(AskNevoThread, thread_id)
            now = datetime.now(UTC)
            if thread is None:
                thread = AskNevoThread(
                    id=thread_id,
                    actor_user_id=actor_user_id,
                    school_id=actor.school_id,
                    role=role,
                    title=_thread_title(question),
                    message_count=0,
                    last_message_at=now,
                )
                session.add(thread)
                await session.flush()
            elif (
                thread.actor_user_id != actor_user_id
                or thread.deleted_at is not None
                or _teacher_thread_expired(thread, now=now)
            ):
                # A thread id the asker does not own, or one they deleted.
                # Neither is a conversation to append to.
                return
            start = thread.message_count
            session.add(
                AskNevoMessage(
                    thread_id=thread.id,
                    author=AskNevoMessageAuthor.ASKER,
                    sequence=start + 1,
                    body=question,
                    blocks=[],
                )
            )
            session.add(
                AskNevoMessage(
                    thread_id=thread.id,
                    interaction_id=interaction_id,
                    author=AskNevoMessageAuthor.NEVO,
                    sequence=start + 2,
                    body=answer,
                    blocks=blocks,
                )
            )
            thread.message_count = start + 2
            thread.last_message_at = now

    async def list_threads(
        self,
        *,
        actor_user_id: UUID,
        limit: int = 50,
    ) -> list[ThreadSummary]:
        """This asker's own conversations, most recent first."""
        async with self._sessions() as session:
            rows = list(
                await session.scalars(
                    select(AskNevoThread)
                    .where(
                        AskNevoThread.actor_user_id == actor_user_id,
                        AskNevoThread.deleted_at.is_(None),
                        or_(
                            AskNevoThread.role != AskNevoRole.TEACHER,
                            AskNevoThread.created_at > datetime.now(UTC) - timedelta(days=90),
                        ),
                    )
                    .order_by(AskNevoThread.last_message_at.desc())
                    .limit(max(1, min(limit, 50)))
                )
            )
        return [
            ThreadSummary(
                thread_id=item.id,
                title=item.title,
                role=item.role,
                message_count=item.message_count,
                last_message_at=item.last_message_at,
                created_at=item.created_at,
            )
            for item in rows
        ]

    async def read_thread(
        self,
        *,
        actor_user_id: UUID,
        thread_id: UUID,
    ) -> ThreadTranscript | None:
        """One conversation, in order.

        Scoped to the person who had it. A learner's questions are not a
        staffroom read, so nobody else resolves this - not their teacher, not
        an administrator.
        """
        async with self._sessions() as session:
            thread = await session.get(AskNevoThread, thread_id)
            if (
                thread is None
                or thread.actor_user_id != actor_user_id
                or thread.deleted_at is not None
                or _teacher_thread_expired(thread)
            ):
                return None
            messages = list(
                await session.scalars(
                    select(AskNevoMessage)
                    .where(AskNevoMessage.thread_id == thread_id)
                    .order_by(AskNevoMessage.sequence)
                )
            )
        return ThreadTranscript(
            thread_id=thread.id,
            title=thread.title,
            role=thread.role,
            created_at=thread.created_at,
            messages=tuple(
                ThreadMessage(
                    message_id=item.id,
                    author=item.author,
                    sequence=item.sequence,
                    body=item.body,
                    blocks=tuple(item.blocks or ()),
                    created_at=item.created_at,
                )
                for item in messages
            ),
        )

    async def delete_thread(
        self,
        *,
        actor_user_id: UUID,
        thread_id: UUID,
    ) -> bool:
        """Let the asker throw a conversation away.

        Marked rather than removed here, and swept out for good on retention.
        Nothing reads a marked thread in the meantime.
        """
        async with self._sessions.begin() as session:
            thread = await session.get(AskNevoThread, thread_id)
            if (
                thread is None
                or thread.actor_user_id != actor_user_id
                or thread.deleted_at is not None
            ):
                return False
            thread.deleted_at = datetime.now(UTC)
        return True

    async def record_helpfulness(
        self,
        *,
        actor_user_id: UUID,
        interaction_id: UUID,
        helpful: bool,
    ) -> bool:
        async with self._sessions.begin() as session:
            interaction = await session.get(AskNevoInteraction, interaction_id)
            if interaction is None or interaction.actor_user_id != actor_user_id:
                return False
            await session.execute(
                update(AskNevoInteraction)
                .where(AskNevoInteraction.id == interaction_id)
                .values(response_helpful=helpful)
            )
        return True

    async def build_toolset(
        self,
        *,
        actor_user_id: UUID,
        role: AskNevoRole,
    ) -> tuple[tuple[dict[str, object], ...], object, "PseudonymDirectory | None"]:
        """Tools bound to one asking user.

        The session is opened per tool call rather than held for the whole
        model turn, because a tool loop can take many seconds and holding a
        connection open across it would tie up the pool.
        """
        async with self._sessions() as session:
            actor = await session.get(User, actor_user_id)
            if actor is None:
                return (), None, None
            directory = await PseudonymDirectory.for_actor(session, actor)

        async def execute(name: str, arguments: dict[str, object]) -> dict[str, object]:
            async with self._sessions() as tool_session:
                tool_actor = await tool_session.get(User, actor_user_id)
                if tool_actor is None:
                    return {"error": "not_permitted"}
                return await execute_tool(
                    ToolContext(
                        session=tool_session,
                        actor=tool_actor,
                        directory=directory,
                        role=role,
                    ),
                    name,
                    arguments,
                )

        if is_individual(actor):
            # A /me learner's context is read in up front (_own_learning_payload),
            # so an answer is one model call. Each tool round adds a model call
            # and two safety screens, about three seconds, which an answer
            # meant to arrive in under 4.5 cannot carry.
            return (), None, directory
        return schemas_for(role), execute, directory


def _approved_simpler(segment: LessonSegment) -> str | None:
    from nevo.ask_nevo.tools import _approved_simpler as approved

    return approved(segment)


async def _own_lesson_payload(
    session: AsyncSession, lesson: Lesson, segment_key: str | None
) -> dict[str, object]:
    """The lesson a /me learner is asking about, read in up front.

    Its outline, and the part they were on in full, so the common question -
    about the thing on their screen - needs no tool call before the answer
    starts. A section the safety check held is left out, as the player
    leaves it out.
    """
    segments = [
        item
        for item in await session.scalars(
            select(LessonSegment)
            .where(LessonSegment.lesson_id == lesson.id)
            .order_by(LessonSegment.sequence_order)
            .limit(80)
        )
        if "safety_hold" not in (item.review_reasons or ())
    ]
    current = next((item for item in segments if item.segment_key == segment_key), None)
    opening: list[dict[str, object]] = []
    if current is None:
        # Asked from the lesson as a whole: its opening parts, so "what is
        # this about" and "explain the start" need nothing looked up.
        room = 3_000
        for item in segments:
            if room <= 0:
                break
            opening.append(
                {"segment_id": item.segment_key, "title": item.title, "body": item.body[:room]}
            )
            room -= len(item.body)
    return {
        "id": str(lesson.id),
        "title": lesson.title,
        "subject": lesson.subject,
        "outline": [{"segment_id": item.segment_key, "title": item.title} for item in segments],
        **(
            {
                "current_part": {
                    "segment_id": current.segment_key,
                    "title": current.title,
                    "body": current.body[:2500],
                    # The simpler version the player already shows them, for
                    # "explain it more simply". Approved ones only.
                    **(
                        {"simpler_version": simpler[:1000]}
                        if (simpler := _approved_simpler(current))
                        else {}
                    ),
                }
            }
            if current is not None
            else {"opening_parts": opening}
        ),
    }


async def _own_learning_payload(session: AsyncSession, actor: User) -> dict[str, object]:
    """What a /me learner's tools would have looked up, read in at once.

    Their lessons with progress, how they are getting on, and what is due to
    revise: the same reads the tools make (nevo.ask_nevo.tools), so the
    answer says the same things, without a model round to ask for them.
    """
    from nevo.ask_nevo.tools import (
        _get_my_progress,
        _get_my_revision,
        _list_my_own_lessons,
    )

    ctx = ToolContext(
        session=session,
        actor=actor,
        directory=PseudonymDirectory(()),
        role=AskNevoRole.STUDENT,
    )
    lessons = await _list_my_own_lessons(ctx, {})
    progress = await _get_my_progress(ctx, {})
    revision = await _get_my_revision(ctx, {})
    return {
        "my_lessons": lessons["lessons"],
        "my_progress": progress,
        "to_revise": revision["to_revise"][:8],
    }


def _context_ids_payload(request: AskNevoRequest) -> dict[str, str | None]:
    ids = request.context_ids
    return {
        "studentId": str(ids.student_id) if ids.student_id else None,
        "classId": str(ids.class_id) if ids.class_id else None,
        "lessonId": str(ids.lesson_id) if ids.lesson_id else None,
        "segmentId": ids.segment_id,
        "threadId": str(ids.thread_id) if ids.thread_id else None,
    }


def _user_payload(user: User | None) -> dict[str, object | None]:
    if user is None:
        return {}
    return {
        "id": str(user.id),
        "role": user.role.value,
        "first_name": user.first_name,
        "last_name": user.last_name,
    }


def _profile_payload(profile: LearnerProfile | None) -> dict[str, object | None]:
    if profile is None:
        return {"status": "not_observed_yet"}
    return {
        "working_memory_capacity": profile.working_memory_capacity,
        "attention_span": profile.attention_span,
    }


def _thread_title(question: str) -> str:
    """What a list of past chats shows: the opening question, trimmed."""
    first_line = next((line for line in question.splitlines() if line.strip()), "")
    cleaned = " ".join(first_line.split()).strip()
    if len(cleaned) <= 160:
        return cleaned or "New chat"
    return cleaned[:157].rstrip() + "..."
