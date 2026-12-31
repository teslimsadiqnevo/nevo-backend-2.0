"""Seed a named synthetic learner into an exact state, in one step.

Harness spec section 2. Same input, same state: every row a scenario writes
has an id derived from the scenario's name, and every time is relative to the
moment of seeding, so "fourteen days without an answer" is fourteen days
before whenever it is seeded. Seeding a name again replaces what it wrote.

It writes state directly rather than living through it. Mastery in
particular is written as level rows (nevo.mastery.read reads those, not the
checks behind them), so a learner at `working` on application takes one row,
not weeks of approved checks.

The one thing it does not write directly is a prepared lesson. A lesson with
blocks goes through the parser's own store(), the path a real upload takes,
so the mechanism chosen for each block is the engine's decision and lands in
the decision trace the way a real one would.

Section 5, enforced here as well as in the database:
- every account it writes is synthetic, on a reserved address;
- it refuses to touch any account that is not synthetic;
- it makes no Paystack call, sends no mail and names no real guardian.
"""

from __future__ import annotations

import secrets
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Literal
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import delete, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.compliance.documents import LEARNER_TERMS
from nevo.consent.guardian import digest
from nevo.db.models.account import ConsentRecord, User
from nevo.db.models.auth import AuthLoginAttempt
from nevo.db.models.consent import GuardianInvitation
from nevo.db.models.content import ContentParseRun, Lesson, LessonSegment
from nevo.db.models.decision_trace import DecisionTrace
from nevo.db.models.frontend_support import Concept
from nevo.db.models.mastery import StudentConceptLevelMastery, StudentConceptMastery
from nevo.db.models.me import MeCheckPrediction, MePurchase
from nevo.db.models.product import LessonProgress, LessonQuestionAttempt, UploadJob
from nevo.db.models.signal_event import LessonSession
from nevo.domain.accounts.vocabulary import (
    AuthMethod,
    ConsentMethod,
    ConsentStatus,
    ConsentType,
    UserRole,
    UserStatus,
)
from nevo.domain.consent.vocabulary import ConsentConfirmationSource, ParentContactMethod
from nevo.domain.content_parsing.entities import (
    ContentParseRequest,
    ParsedLesson,
    ParsedLessonSegment,
)
from nevo.domain.intelligence.vocabulary import (
    ContentModality,
    LessonContentType,
    LessonSourceType,
)
from nevo.intelligence.learning_runtime import MASTERY_THRESHOLD, ONBOARDING_MODULES
from nevo.intelligence.progression import LEVEL_INDEPENDENT_PASSES
from nevo.mastery.engine import BORDERLINE_READING_THRESHOLD
from nevo.me import tiers
from nevo.me.references import REFERENCE_PREFIX
from nevo.me.safety import AUDIENCE_KEY, INDIVIDUAL
from nevo.synthetic import NotSynthetic, is_reserved_address

#: Seeded addresses. RFC 2606 reserves .example, so nothing sent here can
#: arrive, and unlike .test the API's email validation accepts it, so a
#: seeded learner can sign in to the real app (harness spec section 7).
DOMAIN = "seed.nevo.example"

Sessions = async_sessionmaker[AsyncSession]
#: The auth token service's protect_identifier.
Protect = Callable[[str], str]

Level = Literal["knowledge", "application", "analysis"]
LevelState = Literal["reached", "working", "not"]
Reading = Literal["at", "support", "none"]
Mechanism = Literal["explanation", "co_construction"]
Refusal = Literal["hard", "flagged", "generated"]

PRICES = {tier.key: (tier.total_naira or 0) * 100 for tier in tiers.TIERS}

#: A worked calculation, raw, as the model would return it. The parser's own
#: validator turns it into the stored co-construction (_co_construction).
RAW_CALCULATION = {
    "fullEquation": "I = (20000 x 5 x 3) / 100",
    "expression": "20000 x 5 x 3 / 100",
    "answer": "3000",
    "completionStatement": "The interest is 3000.",
    "steps": [
        {
            "stepId": "step-1",
            "prompt": "Multiply 20000 by 5 by 3.",
            "hint": "Multiply the three numbers together.",
            "answer": "300000",
            "expectedInput": "numeric",
            "confirmationText": "That is 300000.",
            "visualUpdate": "Show the product.",
            "equationState": "I = 300000 / 100",
        },
        {
            "stepId": "step-2",
            "prompt": "Divide by 100.",
            "hint": "Move the decimal point two places.",
            "answer": "3000",
            "expectedInput": "numeric",
            "confirmationText": "The interest is 3000.",
            "visualUpdate": "Show the answer.",
            "equationState": "I = 3000",
        },
    ],
}


def _co_construction() -> dict[str, object]:
    from nevo.content_parsing.service import _validated_calculation_variant

    variant, refused = _validated_calculation_variant(dict(RAW_CALCULATION))
    if variant is None:
        raise ValueError(f"the seeded calculation no longer validates: {refused}")
    return variant


@dataclass(frozen=True)
class Purchase:
    tier: Literal["monthly_12", "monthly_25"]
    status: Literal["success", "pending", "abandoned", "failed"] = "success"
    #: Days from now (negative is the past) the paid month began and ends.
    starts: float = -1
    ends: float = 29
    reminder_sent: bool = False
    lapse_notice_sent: bool = False
    #: The second of two payments for one intention (Lydia, 28 Nov): both
    #: months kept, the learner told.
    double_paid: bool = False
    #: Minutes since the checkout began, for pending, abandoned and failed.
    age_minutes: int = 5


@dataclass(frozen=True)
class Block:
    """One block of steps in a lesson the engine prepares."""

    title: str
    mechanism: Mechanism = "explanation"
    #: Titles of blocks whose concept must be mastered first.
    needs: tuple[str, ...] = ()
    #: One knowledge-level check at the end of the block, answer "a".
    check: bool = False


@dataclass(frozen=True)
class OwnLesson:
    key: str
    title: str
    subject: str | None = None
    #: The parser's status, for a lesson written without blocks: completed,
    #: completed_with_review, processing, pending, failed.
    status: str = "completed"
    #: Blocks given: the lesson is prepared through the parser, for real.
    blocks: tuple[Block, ...] = ()
    progress: Literal["in_progress", "completed"] | None = None
    #: For a lesson in progress, the block (from 1) the learner is at. Left
    #: out, an open lesson sits at its second block.
    at_block: int | None = None
    #: A safety outcome on the learner's own upload (ruling A).
    refusal: Refusal | None = None


@dataclass(frozen=True)
class Prediction:
    lesson: str
    predicted: Level
    #: The levels answered since predicting: [(level, correct)].
    answers: tuple[tuple[Level, bool], ...] = ()


@dataclass(frozen=True)
class LearnerState:
    """Every axis of harness spec section 3 that the server holds."""

    name: str
    adult: bool = True
    verified: bool = True
    onboarded: bool = True
    consent: Literal["outstanding", "dormant", "granted"] | None = None
    guardian_named: bool = True
    locked_out: bool = False
    purchases: tuple[Purchase, ...] = ()
    #: Uploads counted against the current allowance window.
    uploads_used: int = 0
    lessons: tuple[OwnLesson, ...] = ()
    #: concept name -> {level: state}; a level left out is absent.
    mastery: dict[str, dict[Level, LevelState]] = field(default_factory=dict)
    #: concept name -> reading state.
    reading: dict[str, Reading] = field(default_factory=dict)
    #: Block titles whose concept the learner has mastered (concept level).
    mastered: tuple[str, ...] = ()
    #: Which own lesson the mastery concepts belong to (the first, if None).
    mastery_lesson: str | None = None
    predictions: tuple[Prediction, ...] = ()


@dataclass(frozen=True)
class Seeded:
    name: str
    user_id: UUID
    email: str
    password: str
    guardian: str | None
    lessons: dict[str, UUID]
    #: The guardian's link token, on every scenario that names a guardian,
    #: whatever the guardian has done with it (Lydia, 2 Dec).
    guardian_token: str | None = None


def email_for(name: str) -> str:
    return f"{name}@{DOMAIN}"


def guardian_for(name: str) -> str:
    return f"guardian.{name}@{DOMAIN}"


def guardian_token(name: str) -> str:
    """The seeded guardian's link token, so the link can be opened by hand.

    Derived from the name rather than random so a scenario can be walked
    through (open /guardian/<token>, consent) and a test can drive it. It
    only ever opens a synthetic learner's request.
    """

    return _id(name, "guardian-token").hex + _id(name, "t2").hex


def _id(name: str, key: str) -> UUID:
    return uuid5(NAMESPACE_URL, f"nevo-harness:{name}:{key}")


def _born(adult: bool, today: date) -> date:
    years = 25 if adult else 15
    return today.replace(year=today.year - years, day=min(today.day, 28))


async def clear(
    session: AsyncSession, name: str, protect_identifier: Protect | None = None
) -> None:
    """Remove what seeding this name wrote. Refuses a real account."""

    user = await session.scalar(select(User).where(User.email == email_for(name)))
    if user is None:
        return
    if not user.synthetic:
        raise NotSynthetic(email_for(name))
    lessons = select(Lesson.id).where(Lesson.created_by_user_id == user.id)
    concepts = select(Concept.id).where(Concept.lesson_id.in_(lessons))
    statements = [
        delete(DecisionTrace).where(DecisionTrace.learner_id == user.id),
        delete(UploadJob).where(UploadJob.requested_by_id == user.id),
        delete(MeCheckPrediction).where(MeCheckPrediction.learner_id == user.id),
        delete(LessonQuestionAttempt).where(LessonQuestionAttempt.student_id == user.id),
        delete(LessonProgress).where(LessonProgress.student_id == user.id),
        delete(LessonSession).where(LessonSession.student_id == user.id),
        delete(StudentConceptLevelMastery).where(StudentConceptLevelMastery.student_id == user.id),
        delete(StudentConceptMastery).where(StudentConceptMastery.student_id == user.id),
        delete(LessonSegment).where(LessonSegment.lesson_id.in_(lessons)),
        delete(Concept).where(Concept.id.in_(concepts)),
        delete(ContentParseRun).where(ContentParseRun.lesson_id.in_(lessons)),
        delete(Lesson).where(Lesson.created_by_user_id == user.id),
        delete(MePurchase).where(MePurchase.learner_id == user.id),
        delete(GuardianInvitation).where(GuardianInvitation.student_id == user.id),
        delete(ConsentRecord).where(ConsentRecord.subject_user_id == user.id),
    ]
    if protect_identifier is not None:
        statements.append(
            delete(AuthLoginAttempt).where(
                AuthLoginAttempt.identity_digest == protect_identifier(f"email:{user.email}")
            )
        )
    for statement in statements:
        await session.execute(statement)
    await _sweep(session, user.id)
    await session.execute(delete(User).where(User.id == user.id))
    session.expunge(user)


#: Every column that points at users without cascading. A seeded learner who
#: was signed in and taught picks up rows in many of them (sessions, signals,
#: scheduling, gateway calls), all of them this synthetic learner's own.
_REFERENCES = text(
    """
    SELECT c.conrelid::regclass::text, a.attname
    FROM pg_constraint c
    JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1]
    WHERE c.confrelid = 'users'::regclass AND c.contype = 'f'
      AND c.confdeltype IN ('a', 'r')
    """
)


async def _sweep(session: AsyncSession, user_id: UUID) -> None:
    """Delete the synthetic learner's rows everywhere, in passes.

    A row can be held by another row of the same learner (an attempt by its
    sitting), so a refused delete waits for the next pass. Only rows whose
    column names this learner are touched.
    """

    from sqlalchemy.exc import IntegrityError

    references = (await session.execute(_REFERENCES)).all()
    for _ in range(8):
        held = False
        for table, column in references:
            try:
                async with session.begin_nested():
                    await session.execute(
                        text(f'DELETE FROM {table} WHERE "{column}" = :user'), {"user": user_id}
                    )
            except IntegrityError:
                held = True
        if not held:
            return
    raise RuntimeError(f"could not clear seeded learner {user_id}")


async def seed(
    sessions: Sessions,
    state: LearnerState,
    *,
    hash_password: Callable[[str], str],
    protect_identifier: Protect | None = None,
    now: datetime | None = None,
    password: str | None = None,
) -> Seeded:
    """Seed ``state`` as a fresh synthetic learner and commit it.

    ``hash_password`` is the app's credential hasher, so the learner can sign
    in. ``protect_identifier`` is the auth token service's: needed to seed a
    lockout, and to clear one left by an earlier seeding.
    """

    now = now or datetime.now(UTC)
    name = state.name
    password = password or secrets.token_urlsafe(12)
    email = email_for(name)
    assert is_reserved_address(email)
    guardian = guardian_for(name) if not state.adult and state.guardian_named else None
    lesson_ids = {item.key: _id(name, f"lesson:{item.key}") for item in state.lessons}

    async with sessions.begin() as session:
        await clear(session, name, protect_identifier)
        user = await _account(session, state, now, email, hash_password(password), guardian)
        if state.locked_out:
            _lockout(session, state, now, email, protect_identifier)
        _purchases(session, state, user.id, now)
        _uploads(session, state, user.id, now)
        for item in state.lessons:
            session.add(
                Lesson(
                    id=lesson_ids[item.key],
                    created_by_user_id=user.id,
                    school_id=None,
                    title=item.title,
                    subject=item.subject,
                    source_type="pdf",
                    source_reference={AUDIENCE_KEY: INDIVIDUAL},
                    status="pending" if item.blocks else item.status,
                    created_at=now - timedelta(days=2),
                )
            )

    for item in state.lessons:
        if item.blocks:
            await _prepare(sessions, user.id, lesson_ids[item.key], item)

    async with sessions.begin() as session:
        for item in state.lessons:
            await _lesson_state(session, name, user.id, lesson_ids[item.key], item, now)
        if state.mastered:
            await _concept_mastery(session, user.id, lesson_ids.values(), state.mastered)
        if state.mastery or state.reading:
            await _levels_and_reading(session, state, user.id, lesson_ids, now)
        await _predictions(session, state, user.id, lesson_ids, now)

    return Seeded(
        name=name,
        user_id=user.id,
        email=email,
        password=password,
        guardian=guardian,
        lessons=lesson_ids,
        guardian_token=guardian_token(name) if guardian and state.consent else None,
    )


async def _account(
    session: AsyncSession,
    state: LearnerState,
    now: datetime,
    email: str,
    password_hash: str,
    guardian: str | None,
) -> User:
    name = state.name
    user = User(
        id=_id(name, "user"),
        school_id=None,
        account_type="individual",
        role=UserRole.STUDENT,
        auth_method=AuthMethod.EMAIL_PASSWORD,
        status=UserStatus.ACTIVE,
        synthetic=True,
        first_name="Seeded",
        last_name=name.replace("-", " ").title()[:100],
        email=email,
        password_hash=password_hash,
        email_confirmed_at=now - timedelta(days=30) if state.verified else None,
        date_of_birth=_born(state.adult, now.date()),
        terms_accepted_at=now - timedelta(days=30),
        terms_version=LEARNER_TERMS.version(),
        baseline_profile=(
            {"completed_modules": list(ONBOARDING_MODULES)} if state.onboarded else {}
        ),
    )
    session.add(user)
    await session.flush()
    # The fourteen-day clock runs from the first nomination, or from sign-up
    # when nobody was named.
    dormant = state.consent == "dormant"
    user.created_at = now - timedelta(days=30 if dormant else 2)

    if state.adult or not state.consent:
        return user
    invited = now - timedelta(days=15 if dormant else 2)
    if guardian:
        session.add(
            GuardianInvitation(
                id=_id(name, "guardian"),
                student_id=user.id,
                contact=guardian,
                contact_method=ParentContactMethod.EMAIL,
                token_digest=digest(guardian_token(name)),
                created_at=invited,
                last_sent_at=invited,
                send_count=1,
                consented_at=now - timedelta(days=1) if state.consent == "granted" else None,
                guardian_name="Seeded Guardian" if state.consent == "granted" else None,
            )
        )
    if state.consent == "granted":
        for kind in (ConsentType.DATA_PROCESSING, ConsentType.CROSS_BORDER_TRANSFER):
            session.add(
                ConsentRecord(
                    id=_id(name, f"consent:{kind.value}"),
                    subject_user_id=user.id,
                    consent_type=kind,
                    status=ConsentStatus.CONFIRMED,
                    confirmation_source=ConsentConfirmationSource.GUARDIAN,
                    confirmed_via=ConsentMethod.DIGITAL,
                    confirmed_at=now - timedelta(days=1),
                    parent_name_on_form="Seeded Guardian",
                )
            )
    return user


def _lockout(
    session: AsyncSession,
    state: LearnerState,
    now: datetime,
    email: str,
    protect_identifier: Protect | None,
) -> None:
    """Three wrong attempts in the last minute, so the three-minute pause is on.

    The rule is in nevo.auth.repositories: three in a row pause the account
    for three minutes from the third.
    """

    if protect_identifier is None:
        raise ValueError("seeding a lockout needs protect_identifier")
    identity = protect_identifier(f"email:{email}")
    for seconds in (30, 20, 10):
        session.add(
            AuthLoginAttempt(
                identity_digest=identity,
                ip_digest=protect_identifier(f"ip:seed-{state.name}"),
                succeeded=False,
                occurred_at=now - timedelta(seconds=seconds),
            )
        )


def _purchases(session: AsyncSession, state: LearnerState, learner_id: UUID, now: datetime) -> None:
    previous: MePurchase | None = None
    for index, item in enumerate(state.purchases):
        paid = item.status == "success"
        if paid:
            began = now + timedelta(days=item.starts)
        else:
            began = now - timedelta(minutes=item.age_minutes)
        purchase = MePurchase(
            id=_id(state.name, f"purchase:{index}"),
            learner_id=learner_id,
            tier_key=item.tier,
            amount_minor=PRICES[item.tier],
            currency="NGN",
            reference=f"{REFERENCE_PREFIX}seed-{state.name[:40]}-{index}",
            status=item.status,
            created_at=began,
            paid_at=began if paid else None,
            period_start=began if paid else None,
            period_end=now + timedelta(days=item.ends) if paid else None,
            failure_reason="Declined (seeded)" if item.status == "failed" else None,
            reminder_sent_at=now - timedelta(hours=1) if item.reminder_sent else None,
            lapse_notice_sent_at=now - timedelta(hours=1) if item.lapse_notice_sent else None,
            checkout_url=(
                f"https://checkout.paystack.com/seed-{state.name[:40]}-{index}"
                if item.status in {"abandoned", "pending"}
                else None
            ),
        )
        if item.double_paid and previous is not None:
            purchase.replaces_reference = previous.reference
            purchase.double_paid_at = began
        session.add(purchase)
        previous = purchase


def _uploads(session: AsyncSession, state: LearnerState, learner_id: UUID, now: datetime) -> None:
    """Uploads in the current window, oldest first, a minute apart."""

    from nevo.me.usage import month_window

    for index in range(state.uploads_used):
        session.add(
            UploadJob(
                id=_id(state.name, f"upload:{index}"),
                school_id=None,
                requested_by_id=learner_id,
                scope="individual",
                filename=f"seeded-{index + 1}.pdf",
                status="completed",
                stage="completed",
                # In this month even when it began minutes ago: the free
                # allowance counts from the first of the month in Lagos.
                created_at=max(
                    now - timedelta(minutes=state.uploads_used - index), month_window(now)[0]
                ),
            )
        )


def _check(position: int, block: Block) -> tuple[dict[str, object], ...]:
    return (
        {
            "id": f"block-{position}-check",
            "prompt": f"Which is true of {block.title.lower()}?",
            "answerType": "single_choice",
            "options": [
                {"value": "a", "label": "What the lesson said"},
                {"value": "b", "label": "Something it did not say"},
            ],
            "answerKey": "a",
            "masteryLevel": "knowledge",
        },
    )


async def _prepare(sessions: Sessions, learner_id: UUID, lesson_id: UUID, item: OwnLesson) -> None:
    """Prepare a lesson through the parser's store(), as an upload would."""

    from nevo.content_parsing.repositories import SqlAlchemyContentParsingRepository

    segments = tuple(
        ParsedLessonSegment(
            segment_key=f"block-{position}",
            content_type=(
                LessonContentType.CALCULATION
                if block.mechanism == "co_construction"
                else LessonContentType.EXPLANATORY_TEXT
            ),
            sequence_order=position,
            title=block.title,
            body=f"{block.title}: seeded lesson text.",
            available_modalities=(
                (ContentModality.INTERACTIVE, ContentModality.TEXT)
                if block.mechanism == "co_construction"
                else (ContentModality.TEXT, ContentModality.AUDIO)
            ),
            text_variant={"body": f"{block.title}: seeded lesson text."},
            calculation_variant=(
                _co_construction() if block.mechanism == "co_construction" else None
            ),
            comprehension_checkpoints=_check(position, block) if block.check else (),
        )
        for position, block in enumerate(item.blocks, start=1)
    )
    metadata: dict[str, object] = {AUDIENCE_KEY: INDIVIDUAL}
    if item.subject:
        metadata["subject"] = item.subject
    await SqlAlchemyContentParsingRepository(sessions).store(
        request=ContentParseRequest(
            title=item.title,
            source_type=LessonSourceType.TEXT,
            source_text="seeded",
            source_metadata=metadata,
        ),
        parsed=ParsedLesson(
            title=item.title,
            segments=segments,
            confirmation_summary="Seeded.",
            review_notes=(),
        ),
        requested_by_user_id=learner_id,
        existing_lesson_id=lesson_id,
    )
    needs = {block.title: block.needs for block in item.blocks if block.needs}
    if not needs:
        return
    async with sessions.begin() as session:
        concepts = {
            concept.name: concept
            for concept in await session.scalars(
                select(Concept).where(Concept.lesson_id == lesson_id)
            )
        }
        for title, required in needs.items():
            await session.execute(
                update(Concept)
                .where(Concept.id == concepts[title].id)
                .values(prerequisite_ids=[str(concepts[other].id) for other in required])
            )


async def _lesson_state(
    session: AsyncSession,
    name: str,
    learner_id: UUID,
    lesson_id: UUID,
    item: OwnLesson,
    now: datetime,
) -> None:
    if item.progress:
        done = item.progress == "completed"
        session.add(
            LessonProgress(
                id=_id(name, f"progress:{item.key}"),
                student_id=learner_id,
                lesson_id=lesson_id,
                status=item.progress,
                segment_position=0 if done else (item.at_block or 2) - 1,
                started_at=now - timedelta(days=1),
                completed_at=now - timedelta(hours=2) if done else None,
            )
        )
    if item.refusal:
        code = {
            "hard": "lesson_text_refused_hard",
            "flagged": "lesson_text_flagged_released",
            "generated": "generated_content_withheld",
        }[item.refusal]
        note: dict[str, object] = {
            "code": code,
            "chunkNumber": 1,
            "pageNumbers": [2],
            "reasonCategory": "self_harm" if item.refusal == "hard" else "violence",
        }
        if item.refusal == "hard":
            from nevo.notifications.me_copy import hard_refusal_message

            note["message"] = hard_refusal_message(category="self_harm", page=2)
        run = await session.scalar(
            select(ContentParseRun)
            .where(ContentParseRun.lesson_id == lesson_id)
            .order_by(ContentParseRun.created_at.desc())
            .limit(1)
        )
        if run is None:
            run = ContentParseRun(
                id=_id(name, f"run:{item.key}"),
                lesson_id=lesson_id,
                requested_by_user_id=learner_id,
                source_type="pdf",
                source_metadata={AUDIENCE_KEY: INDIVIDUAL},
                status="completed_with_review",
                chunk_count=1,
                gemini_call_count=0,
                calculation_segment_count=0,
                tts_call_count=0,
                review_notes=[],
            )
            session.add(run)
        run.review_notes = [*(run.review_notes or []), note]


async def _concept_mastery(
    session: AsyncSession,
    learner_id: UUID,
    lesson_ids: Iterable[UUID],
    titles: tuple[str, ...],
) -> None:
    concepts = await session.scalars(
        select(Concept).where(Concept.lesson_id.in_(list(lesson_ids)), Concept.name.in_(titles))
    )
    for concept in concepts:
        session.add(
            StudentConceptMastery(
                student_id=learner_id,
                concept_id=concept.id,
                mastery_probability_concept=0.9,
                mastery_probability_reading=0.9,
                practice_count=5,
            )
        )


async def _levels_and_reading(
    session: AsyncSession,
    state: LearnerState,
    learner_id: UUID,
    lesson_ids: dict[str, UUID],
    now: datetime,
) -> None:
    if not lesson_ids:
        raise ValueError(f"{state.name}: mastery needs an own lesson for its concepts")
    home = lesson_ids[state.mastery_lesson or state.lessons[0].key]
    sitting = None
    for concept_name in dict.fromkeys([*state.mastery, *state.reading]):
        concept = Concept(
            id=_id(state.name, f"concept:{concept_name}"), name=concept_name, lesson_id=home
        )
        session.add(concept)
        await session.flush()
        for level, level_state in state.mastery.get(concept_name, {}).items():
            session.add(_level_row(learner_id, concept.id, level, level_state, now))
        reading = state.reading.get(concept_name)
        if reading is None:
            continue
        session.add(
            StudentConceptMastery(
                student_id=learner_id,
                concept_id=concept.id,
                mastery_probability_concept=0.5,
                mastery_probability_reading=(
                    max(0.0, BORDERLINE_READING_THRESHOLD - 0.2)
                    if reading == "support"
                    else min(1.0, BORDERLINE_READING_THRESHOLD + 0.2)
                ),
                practice_count=2,
            )
        )
        if reading == "none":
            # "none": every item on it asked for very little reading.
            if sitting is None:
                sitting = LessonSession(
                    id=_id(state.name, "reading-sitting"),
                    student_id=learner_id,
                    started_at=now - timedelta(days=1),
                )
                session.add(sitting)
                await session.flush()
            session.add(
                LessonQuestionAttempt(
                    student_id=learner_id,
                    lesson_id=home,
                    session_id=sitting.id,
                    question_id=f"seed-reading-{concept_name}"[:160],
                    source="checkpoint",
                    attempt_number=1,
                    question_snapshot={
                        "conceptId": str(concept.id),
                        "textDensity": 0.1,
                        "prompt": "seeded",
                    },
                    answer="seeded",
                    correct=True,
                    submitted_at=now - timedelta(days=1),
                )
            )


async def _predictions(
    session: AsyncSession,
    state: LearnerState,
    learner_id: UUID,
    lesson_ids: dict[str, UUID],
    now: datetime,
) -> None:
    for index, item in enumerate(state.predictions):
        lesson_id = lesson_ids[item.lesson]
        predicted_at = now - timedelta(hours=3, minutes=index)
        session.add(
            MeCheckPrediction(
                id=_id(state.name, f"prediction:{index}"),
                learner_id=learner_id,
                lesson_id=lesson_id,
                predicted_level=item.predicted,
                predicted_at=predicted_at,
            )
        )
        if not item.answers:
            continue
        sitting = LessonSession(
            id=_id(state.name, f"sitting:{index}"), student_id=learner_id, started_at=predicted_at
        )
        session.add(sitting)
        await session.flush()
        for number, (level, correct) in enumerate(item.answers, start=1):
            session.add(
                LessonQuestionAttempt(
                    student_id=learner_id,
                    lesson_id=lesson_id,
                    session_id=sitting.id,
                    question_id=f"seed-{index}-{number}",
                    source="checkpoint",
                    attempt_number=number,
                    question_snapshot={"masteryLevel": level, "prompt": "seeded"},
                    answer="seeded",
                    correct=correct,
                    submitted_at=predicted_at + timedelta(minutes=number),
                )
            )


def _level_row(
    student_id: UUID, concept_id: UUID, level: Level, state: LevelState, now: datetime
) -> StudentConceptLevelMastery:
    """One level row that nevo.mastery.read.level_state reads as ``state``."""

    passes = {"reached": LEVEL_INDEPENDENT_PASSES, "working": 1, "not": 0}[state]
    probability = {"reached": max(MASTERY_THRESHOLD, 0.85), "working": 0.45, "not": 0.15}[state]
    return StudentConceptLevelMastery(
        student_id=student_id,
        concept_id=concept_id,
        mastery_level=level,
        mastery_probability=probability,
        practice_count=passes + 1,
        independent_pass_count=passes,
        supported_pass_count=0,
        strengthened_at=now - timedelta(days=3) if state == "reached" else None,
        last_updated=now,
    )
