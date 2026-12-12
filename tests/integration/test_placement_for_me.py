"""Placement from what a learner already knows (Lydia's checklist, 1).

/me has no probe bank, so every new concept started at 0.15 however much
the learner had shown. A /me learner's prior now comes from their own
mastery in the subject; school pupils keep the probe's.
"""

import asyncio

import pytest
from sqlalchemy import select

from nevo.probe.selection import starting_difficulty
from tests.integration.test_me_identity import URL, me  # noqa: F401
from tests.integration.test_me_lesson_player import _seed_lesson, _signed_in

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]


def _strong_in_biology(sessions, email, count, probability):
    from nevo.db.models.account import User
    from nevo.db.models.frontend_support import Concept
    from nevo.db.models.mastery import StudentConceptMastery

    lessons = [_seed_lesson(sessions, email)[0] for _ in range(count)]

    async def go():
        async with sessions.begin() as session:
            user = await session.scalar(select(User).where(User.email == email))
            for lesson_id in lessons:
                concept = await session.scalar(
                    select(Concept).where(Concept.lesson_id == lesson_id)
                )
                concept.subject = "Biology"
                session.add(
                    StudentConceptMastery(
                        student_id=user.id,
                        concept_id=concept.id,
                        mastery_probability_concept=probability,
                        mastery_probability_reading=0.5,
                    )
                )
            return user.id

    return asyncio.run(go())


def _placement(sessions, email, subject):
    from nevo.db.models.account import User
    from nevo.intelligence.learning_runtime import own_evidence_placement

    async def go():
        async with sessions() as session:
            user = await session.scalar(select(User).where(User.email == email))
            return await own_evidence_placement(session, user, subject)

    return asyncio.run(go())


def test_a_strong_me_learner_starts_a_new_concept_higher_but_capped(me):  # noqa: F811
    client, mailer, sessions = me
    email, _ = _signed_in(client, mailer)
    _strong_in_biology(sessions, email, 4, 0.9)
    assert _placement(sessions, email, "biology") == 0.6


def test_a_middling_record_gives_its_own_average(me):  # noqa: F811
    client, mailer, sessions = me
    email, _ = _signed_in(client, mailer)
    _strong_in_biology(sessions, email, 3, 0.4)
    assert _placement(sessions, email, "biology") == 0.4


def test_too_little_history_keeps_the_default(me):  # noqa: F811
    client, mailer, sessions = me
    email, _ = _signed_in(client, mailer)
    _strong_in_biology(sessions, email, 2, 0.9)
    assert _placement(sessions, email, "biology") is None


def test_another_subject_is_not_counted(me):  # noqa: F811
    client, mailer, sessions = me
    email, _ = _signed_in(client, mailer)
    _strong_in_biology(sessions, email, 4, 0.9)
    assert _placement(sessions, email, "chemistry") is None


def test_probe_items_start_at_a_difficulty_set_by_level():
    assert starting_difficulty("knowledge") < starting_difficulty("application")
    assert starting_difficulty("application") < starting_difficulty("analysis")
    assert starting_difficulty(None) == 0.5
