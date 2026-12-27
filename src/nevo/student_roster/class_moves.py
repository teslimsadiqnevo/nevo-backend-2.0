"""Class moves on a later day (S135) and the whole-school year-end run (S145).

Every move here is the ordinary move: the child's enrolment replaced and one
``student_enrollment_history`` row written. A dated move waits as a
``ScheduledClassMove`` until its day, and the year-end run keeps each pupil's
from and to so Undo can put them back.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.db.models.account import Class, School, StudentClassEnrollment, User
from nevo.db.models.class_moves import ScheduledClassMove, YearEndRun
from nevo.db.models.product import EnrollmentHistory
from nevo.domain.accounts.classes import school_academic_session
from nevo.domain.accounts.vocabulary import UserStatus

LAGOS = ZoneInfo("Africa/Lagos")
YEAR_END_UNDO_WINDOW = timedelta(days=7)


def school_today() -> date:
    """Today where the schools are. A move dated today happens now."""

    return datetime.now(LAGOS).date()


async def move_in_session(
    session: AsyncSession,
    student_id: UUID,
    to_class_id: UUID | None,
    *,
    actor_user_id: UUID | None,
    action: str = "moved",
    details: dict[str, object] | None = None,
) -> UUID | None:
    """Replace the child's enrolment, with its history row. Returns the old class.

    ``to_class_id`` None leaves the child in no class (finishing school).
    """

    old_class_id = await session.scalar(
        select(StudentClassEnrollment.class_id)
        .where(StudentClassEnrollment.student_id == student_id)
        .limit(1)
    )
    await session.execute(
        delete(StudentClassEnrollment).where(StudentClassEnrollment.student_id == student_id)
    )
    if to_class_id is not None:
        session.add(StudentClassEnrollment(student_id=student_id, class_id=to_class_id))
    session.add(
        EnrollmentHistory(
            student_id=student_id,
            from_class_id=old_class_id,
            to_class_id=to_class_id,
            action=action,
            actor_user_id=actor_user_id,
            details=details or {},
        )
    )
    return old_class_id


# --- S135: a move on a later day -------------------------------------------


async def schedule_move(
    session: AsyncSession,
    *,
    school_id: UUID,
    student_id: UUID,
    to_class_id: UUID,
    effective_on: date,
    actor_user_id: UUID,
) -> ScheduledClassMove:
    """Record a move for a later day, replacing any move already waiting."""

    await cancel_scheduled(session, student_id)
    row = ScheduledClassMove(
        school_id=school_id,
        student_id=student_id,
        to_class_id=to_class_id,
        effective_on=effective_on,
        created_by_user_id=actor_user_id,
    )
    session.add(row)
    await session.flush()
    return row


async def cancel_scheduled(session: AsyncSession, student_id: UUID) -> bool:
    waiting = list(
        await session.scalars(
            select(ScheduledClassMove).where(
                ScheduledClassMove.student_id == student_id,
                ScheduledClassMove.status == "scheduled",
            )
        )
    )
    for row in waiting:
        row.status = "cancelled"
        row.cancelled_at = datetime.now(UTC)
    return bool(waiting)


async def scheduled_move_for(session: AsyncSession, student_id: UUID) -> dict[str, Any] | None:
    """The move waiting for this child, as the student record shows it."""

    row = await session.execute(
        select(ScheduledClassMove, Class.name)
        .join(Class, Class.id == ScheduledClassMove.to_class_id)
        .where(
            ScheduledClassMove.student_id == student_id,
            ScheduledClassMove.status == "scheduled",
        )
        .order_by(ScheduledClassMove.created_at.desc())
        .limit(1)
    )
    found = row.first()
    if found is None:
        return None
    move, class_name = found
    return {
        "id": move.id,
        "toClassId": move.to_class_id,
        "toClassName": class_name,
        "effectiveOn": move.effective_on,
        "scheduledAt": move.created_at,
    }


async def apply_due_moves(sessions: async_sessionmaker[AsyncSession]) -> str:
    """The hourly job: every move whose day has come, as an ordinary move."""

    today = school_today()
    applied = 0
    async with sessions.begin() as session:
        due = list(
            await session.scalars(
                select(ScheduledClassMove)
                .where(
                    ScheduledClassMove.status == "scheduled",
                    ScheduledClassMove.effective_on <= today,
                )
                .with_for_update(skip_locked=True)
            )
        )
        for move in due:
            student = await session.get(User, move.student_id)
            if student is None or student.status is not UserStatus.ACTIVE:
                # A child removed meanwhile is not moved; the record says so.
                move.status = "cancelled"
                move.cancelled_at = datetime.now(UTC)
                continue
            await move_in_session(
                session,
                move.student_id,
                move.to_class_id,
                actor_user_id=move.created_by_user_id,
                details={"scheduledMoveId": str(move.id), "effectiveOn": str(move.effective_on)},
            )
            move.status = "applied"
            move.applied_at = datetime.now(UTC)
            applied += 1
    return f"applied {applied} scheduled class moves"


# --- S145: the whole-school year-end run -------------------------------------

YEAR = re.compile(r"(\d+)")


def year_step(year_group: str | None) -> tuple[str, int] | None:
    """(stage, year) for the year groups Nigerian schools write, or None.

    Primary/P/Pry/Basic 1-6 are primary; JSS/JS 1-3 (and Basic 7-9) junior
    secondary; SS/SSS 1-3 senior secondary.
    """

    value = re.sub(r"[^a-z0-9]", "", (year_group or "").casefold())
    match = YEAR.search(value)
    if match is None:
        return None
    number = int(match.group(1))
    if value.startswith("basic"):
        if 1 <= number <= 6:
            return ("primary", number)
        if 7 <= number <= 9:
            return ("jss", number - 6)
        return None
    if value.startswith(("jss", "js", "juniorsecondary")):
        return ("jss", number) if 1 <= number <= 3 else None
    if value.startswith(("sss", "ss", "seniorsecondary")):
        return ("ss", number) if 1 <= number <= 3 else None
    if value.startswith(("primary", "pry", "p")):
        return ("primary", number) if 1 <= number <= 6 else None
    return None


def next_step(step: tuple[str, int]) -> tuple[str, int] | None:
    """The year after; None means finishing school (SS 3)."""

    stage, year = step
    if stage == "primary":
        return ("primary", year + 1) if year < 6 else ("jss", 1)
    if stage == "jss":
        return ("jss", year + 1) if year < 3 else ("ss", 1)
    return ("ss", year + 1) if year < 3 else None


def next_session(current: str) -> str | None:
    match = re.fullmatch(r"(\d{4})/(\d{4})", current.strip())
    if match is None:
        return None
    start = int(match.group(1)) + 1
    return f"{start}/{start + 1}"


@dataclass
class PlanRow:
    from_class_id: UUID
    from_class_name: str
    year_group: str | None
    pupils: int
    #: move, finishing or needs_decision.
    proposal: str
    to_class_id: UUID | None = None
    to_class_name: str | None = None
    #: Why a row needs a decision: unknown_year_group, no_next_class or
    #: several_next_classes.
    reason: str | None = None
    candidates: list[dict[str, object]] = field(default_factory=list)


async def year_end_plan(session: AsyncSession, school_id: UUID) -> tuple[str, str, list[PlanRow]]:
    """What the server proposes: each class this year, and where it goes.

    The admin changes any row before committing; nothing moves here.
    """

    school = await session.get(School, school_id)
    current = school_academic_session(school.academic_config if school else None, school_today())
    upcoming = next_session(current) or current
    classes = list(
        await session.scalars(
            select(Class).where(Class.school_id == school_id, Class.archived_at.is_(None))
        )
    )
    this_year = [item for item in classes if item.academic_session == current]
    next_year = [item for item in classes if item.academic_session == upcoming]
    if not next_year:
        # A school that keeps one set of classes year to year: same session.
        next_year = this_year
    counts: dict[UUID, int] = {}
    for class_id in await session.scalars(
        select(StudentClassEnrollment.class_id)
        .join(User, User.id == StudentClassEnrollment.student_id)
        .where(
            StudentClassEnrollment.class_id.in_([item.id for item in this_year]),
            User.status == UserStatus.ACTIVE,
        )
    ):
        counts[class_id] = counts.get(class_id, 0) + 1
    rows: list[PlanRow] = []
    for item in sorted(this_year, key=lambda c: (year_step(c.year_group) or ("z", 0), c.name)):
        row = PlanRow(
            from_class_id=item.id,
            from_class_name=item.name,
            year_group=item.year_group,
            pupils=counts.get(item.id, 0),
            proposal="needs_decision",
        )
        rows.append(row)
        step = year_step(item.year_group)
        if step is None:
            row.reason = "unknown_year_group"
            continue
        target = next_step(step)
        if target is None:
            row.proposal = "finishing"
            continue
        matches = [
            other
            for other in next_year
            if other.id != item.id and year_step(other.year_group) == target
        ]
        same_section = [other for other in matches if other.section == item.section]
        chosen = same_section if len(same_section) == 1 else matches
        if len(chosen) == 1:
            row.proposal = "move"
            row.to_class_id, row.to_class_name = chosen[0].id, chosen[0].name
        else:
            row.reason = "several_next_classes" if chosen else "no_next_class"
            row.candidates = [{"classId": other.id, "className": other.name} for other in chosen]
    return current, upcoming, rows


class YearEndConflict(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(code)
        self.code = code
        self.message = message


async def commit_year_end(
    session: AsyncSession,
    *,
    school_id: UUID,
    actor_user_id: UUID,
    rows: list[tuple[UUID, UUID | None, bool]],
    held_back: set[UUID],
) -> YearEndRun:
    """One commit: each (from class, to class, finishing) row moved at once.

    Pupils in ``held_back`` stay where they are. Finishing pupils leave their
    class and their account is deactivated, exactly as removing them would.
    """

    # Held until the commit, so two administrators pressing at once are one run.
    school = await session.scalar(select(School).where(School.id == school_id).with_for_update())
    current = school_academic_session(school.academic_config if school else None, school_today())
    standing = await session.scalar(
        select(YearEndRun.id).where(
            YearEndRun.school_id == school_id,
            YearEndRun.academic_session == current,
            YearEndRun.undone_at.is_(None),
        )
    )
    if standing is not None:
        raise YearEndConflict(
            "year_end_already_run",
            f"The year-end move for {current} has already been made. Undo it to make another.",
        )
    school_classes = set(
        await session.scalars(select(Class.id).where(Class.school_id == school_id))
    )
    from_ids = [from_id for from_id, _, _ in rows]
    if len(set(from_ids)) != len(from_ids):
        raise YearEndConflict("class_listed_twice", "A class is in the list twice.")
    for from_id, to_id, finishing in rows:
        if from_id not in school_classes or (to_id is not None and to_id not in school_classes):
            raise YearEndConflict("class_not_found", "A class in the list isn't this school's.")
        if (to_id is None) == (not finishing):
            raise YearEndConflict(
                "choose_a_class_or_finishing",
                "Each class needs a class to move to, or finishing school.",
            )
    now = datetime.now(UTC)
    run = YearEndRun(
        school_id=school_id,
        committed_by_user_id=actor_user_id,
        committed_at=now,
        undo_until=now + YEAR_END_UNDO_WINDOW,
        academic_session=current,
        moves=[],
    )
    session.add(run)
    await session.flush()
    moves: list[dict[str, object]] = []
    for from_id, to_id, finishing in rows:
        pupils = list(
            await session.scalars(
                select(User)
                .join(StudentClassEnrollment, StudentClassEnrollment.student_id == User.id)
                .where(StudentClassEnrollment.class_id == from_id, User.status == UserStatus.ACTIVE)
            )
        )
        for pupil in pupils:
            if pupil.id in held_back:
                continue
            await move_in_session(
                session,
                pupil.id,
                to_id,
                actor_user_id=actor_user_id,
                action="finished" if finishing else "moved",
                details={"yearEndRunId": str(run.id)},
            )
            if finishing:
                pupil.status = UserStatus.DEACTIVATED
                pupil.deactivated_at = now
            moves.append(
                {
                    "studentId": str(pupil.id),
                    "fromClassId": str(from_id),
                    "toClassId": str(to_id) if to_id else None,
                    "finishing": finishing,
                }
            )
    run.moves = moves
    return run


async def undo_year_end(
    session: AsyncSession, run: YearEndRun, *, actor_user_id: UUID
) -> tuple[int, int]:
    """Put every pupil back where the run found them. Returns (undone, skipped).

    A pupil moved again since the run, or removed by hand, is left as they are.
    """

    now = datetime.now(UTC)
    if run.undone_at is not None:
        raise YearEndConflict("already_undone", "This year-end move has already been undone.")
    if now > run.undo_until:
        raise YearEndConflict(
            "undo_window_passed", "Undo was open for 7 days, and that has passed."
        )
    undone = skipped = 0
    for move in run.moves:
        student_id = UUID(str(move["studentId"]))
        to_id = UUID(str(move["toClassId"])) if move.get("toClassId") else None
        pupil = await session.get(User, student_id)
        current = await session.scalar(
            select(StudentClassEnrollment.class_id)
            .where(StudentClassEnrollment.student_id == student_id)
            .limit(1)
        )
        finishing = bool(move.get("finishing"))
        still_there = (
            pupil is not None
            and current == to_id
            and (pupil.status is UserStatus.DEACTIVATED if finishing else True)
        )
        if not still_there or pupil is None:
            skipped += 1
            continue
        await move_in_session(
            session,
            student_id,
            UUID(str(move["fromClassId"])),
            actor_user_id=actor_user_id,
            action="moved",
            details={"yearEndRunUndone": str(run.id)},
        )
        if finishing:
            pupil.status = UserStatus.ACTIVE
            pupil.deactivated_at = None
        undone += 1
    run.undone_at = now
    run.undone_count, run.skipped_count = undone, skipped
    return undone, skipped
