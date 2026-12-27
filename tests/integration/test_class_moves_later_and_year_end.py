"""S135 a move on a later day, and S145 the whole-school year-end run."""

import asyncio
import uuid
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from tests.integration.test_me_identity import URL

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]


def _school(sessions):
    from nevo.db.models.account import Class, School, StudentClassEnrollment, User

    async def run():
        async with sessions.begin() as session:
            school = School(
                name="Moves",
                school_code=uuid.uuid4().hex[:10].upper(),
                school_url_slug=f"moves-{uuid.uuid4().hex[:8]}",
            )
            session.add(school)
            await session.flush()
            admin = User(
                school_id=school.id,
                role="other_admin",
                status="active",
                auth_method="email_password",
                first_name="Ada",
                email=f"a-{uuid.uuid4().hex[:6]}@nevolearning-tests.com",
            )
            session.add(admin)
            classes = {}
            for name, year, section, term in (
                ("JSS 1A", "JSS 1", "A", "2026/2027"),
                ("SS 3A", "SS 3", "A", "2026/2027"),
                ("Sunflower", None, None, "2026/2027"),
                ("JSS 2A", "JSS 2", "A", "2027/2028"),
            ):
                item = Class(
                    school_id=school.id,
                    name=name,
                    normalised_name=name.casefold(),
                    year_group=year,
                    section=section,
                    academic_session=term,
                )
                session.add(item)
                classes[name] = item
            await session.flush()
            kids = {}
            for name, class_name in (
                ("Ayo", "JSS 1A"),
                ("Bisi", "JSS 1A"),
                ("Chidi", "SS 3A"),
            ):
                kid = User(
                    school_id=school.id,
                    role="student",
                    status="active",
                    auth_method="pin",
                    first_name=name,
                    login_identifier=f"NV-{uuid.uuid4().hex[:6]}",
                )
                session.add(kid)
                await session.flush()
                session.add(
                    StudentClassEnrollment(student_id=kid.id, class_id=classes[class_name].id)
                )
                kids[name] = kid.id
            return school.id, admin.id, {k: v.id for k, v in classes.items()}, kids

    return asyncio.run(run())


def _class_of(sessions, student_id):
    from nevo.db.models.account import StudentClassEnrollment

    async def run():
        async with sessions() as session:
            return await session.scalar(
                select(StudentClassEnrollment.class_id).where(
                    StudentClassEnrollment.student_id == student_id
                )
            )

    return asyncio.run(run())


def test_a_move_on_a_later_day_waits_then_happens(me, monkeypatch):
    from nevo.student_roster import class_moves

    _, _, sessions = me
    school_id, admin_id, classes, kids = _school(sessions)
    tomorrow = class_moves.school_today() + timedelta(days=1)

    async def schedule():
        async with sessions.begin() as session:
            await class_moves.schedule_move(
                session,
                school_id=school_id,
                student_id=kids["Ayo"],
                to_class_id=classes["Sunflower"],
                effective_on=tomorrow,
                actor_user_id=admin_id,
            )
        async with sessions() as session:
            return await class_moves.scheduled_move_for(session, kids["Ayo"])

    waiting = asyncio.run(schedule())
    assert waiting["toClassName"] == "Sunflower" and waiting["effectiveOn"] == tomorrow
    assert asyncio.run(class_moves.apply_due_moves(sessions)) == "applied 0 scheduled class moves"
    assert _class_of(sessions, kids["Ayo"]) == classes["JSS 1A"]

    monkeypatch.setattr(class_moves, "school_today", lambda: tomorrow)
    assert asyncio.run(class_moves.apply_due_moves(sessions)) == "applied 1 scheduled class moves"
    assert _class_of(sessions, kids["Ayo"]) == classes["Sunflower"]

    async def after():
        async with sessions() as session:
            return await class_moves.scheduled_move_for(session, kids["Ayo"])

    assert asyncio.run(after()) is None


def test_the_year_end_plan_commit_and_undo(me, monkeypatch):
    from nevo.db.models.account import User
    from nevo.student_roster import class_moves

    _, _, sessions = me
    school_id, admin_id, classes, kids = _school(sessions)
    monkeypatch.setattr(class_moves, "school_today", lambda: datetime(2027, 6, 1).date())

    async def plan():
        async with sessions() as session:
            return await class_moves.year_end_plan(session, school_id)

    current, upcoming, rows = asyncio.run(plan())
    assert (current, upcoming) == ("2026/2027", "2027/2028")
    by_name = {row.from_class_name: row for row in rows}
    assert by_name["JSS 1A"].proposal == "move"
    assert by_name["JSS 1A"].to_class_id == classes["JSS 2A"]
    assert by_name["JSS 1A"].pupils == 2
    assert by_name["SS 3A"].proposal == "finishing"
    assert by_name["Sunflower"].reason == "unknown_year_group"

    async def commit():
        async with sessions.begin() as session:
            run = await class_moves.commit_year_end(
                session,
                school_id=school_id,
                actor_user_id=admin_id,
                rows=[
                    (classes["JSS 1A"], classes["JSS 2A"], False),
                    (classes["SS 3A"], None, True),
                ],
                held_back={kids["Bisi"]},
            )
            return run.id

    run_id = asyncio.run(commit())
    # S173: a second press is refused while this one stands.
    with pytest.raises(class_moves.YearEndConflict) as refused:
        asyncio.run(commit())
    assert refused.value.code == "year_end_already_run"
    assert _class_of(sessions, kids["Ayo"]) == classes["JSS 2A"]
    assert _class_of(sessions, kids["Bisi"]) == classes["JSS 1A"]
    assert _class_of(sessions, kids["Chidi"]) is None

    async def undo():
        from nevo.db.models.class_moves import YearEndRun

        async with sessions.begin() as session:
            run = await session.get(YearEndRun, run_id)
            result = await class_moves.undo_year_end(session, run, actor_user_id=admin_id)
        async with sessions() as session:
            chidi = await session.get(User, kids["Chidi"])
            kept = await session.get(YearEndRun, run_id)
            # S175: still there after a reload.
            assert (kept.undone_count, kept.skipped_count) == (2, 0)
            return result, chidi.status.value, chidi.deactivated_at

    (undone, skipped), status, deactivated = asyncio.run(undo())
    assert (undone, skipped) == (2, 0)
    assert status == "active" and deactivated is None
    assert _class_of(sessions, kids["Ayo"]) == classes["JSS 1A"]
    assert _class_of(sessions, kids["Chidi"]) == classes["SS 3A"]
    assert asyncio.run(commit()) != run_id  # undone, so it can be run again


def test_year_steps_read_the_ways_schools_write_them():
    from nevo.student_roster.class_moves import next_step, year_step

    assert year_step("JSS 1") == ("jss", 1)
    assert year_step("Basic 8") == ("jss", 2)
    assert year_step("Pry 6") == ("primary", 6)
    assert year_step("SSS3") == ("ss", 3)
    assert year_step("Sunflower") is None
    assert next_step(("primary", 6)) == ("jss", 1)
    assert next_step(("jss", 3)) == ("ss", 1)
    assert next_step(("ss", 3)) is None
