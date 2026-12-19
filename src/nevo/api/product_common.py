from collections.abc import Iterable
from datetime import UTC, datetime
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.api.request_context import current_request
from nevo.db.models.account import Class, StudentClassEnrollment, User
from nevo.db.models.permission import Admin, AdminScopeAssignment
from nevo.db.models.teacher_assignment import TeacherClassAssignment
from nevo.domain.auth.entities import AuthPrincipal
from nevo.domain.permissions.vocabulary import PermissionScope

#: What an administrator may reach before confirming their address. Reading
#: the console is deliberate - a school owner who registers at night and
#: cannot find the email abandons entirely if the door is shut - and so is the
#: confirmation flow itself, which is the way out of this state.
UNCONFIRMED_WRITE_ALLOWLIST = (
    "/api/v1/admin/email-confirmation",
    "/api/v1/admin/email",
    "/api/v1/auth",
)

ADMIN_ROLES = {"senco_admin", "other_admin"}


async def actor_user(session: AsyncSession, principal: AuthPrincipal) -> User:
    user = await session.get(User, principal.user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Account unavailable")
    _refuse_unconfirmed_write(user)
    return user


def refuse_unconfirmed_write(*, role: str, email_confirmed: bool, email: str | None) -> None:
    """An administrator who has not proved their address writes nothing.

    Here rather than on each handler because the rule covers every write in
    the product - imports, class creation, invitations, consent requests - and
    a rule enforced per handler is a rule the next handler forgets. The
    request's method reaches this function through a context variable, since
    this is a funnel for a principal and a session rather than a request.

    Takes the three facts rather than a User, because the other door into the
    product resolves a PermissionSnapshot and never loads the row. Passing
    the facts keeps one statement of the rule - which roles it covers, which
    paths are exempt, what the refusal says - instead of a copy per door.
    """

    if email_confirmed or role not in ADMIN_ROLES:
        return
    request = current_request()
    if request is None or not request.writes:
        return
    if request.path.startswith(UNCONFIRMED_WRITE_ALLOWLIST):
        return
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail={
            "code": "email_not_confirmed",
            "message": (
                "Confirm your email address before making changes. We sent a "
                f"link to {email}; you can send it again from the banner at "
                "the top of the console."
            ),
            "email": email,
        },
    )


def _refuse_unconfirmed_write(user: User) -> None:
    """The same rule, for the callers that already hold the user row."""

    refuse_unconfirmed_write(
        role=user.role.value,
        email_confirmed=user.email_confirmed_at is not None,
        email=user.email,
    )


async def require_school_actor(
    session: AsyncSession,
    principal: AuthPrincipal,
    *,
    roles: Iterable[str] | None = None,
) -> User:
    user = await actor_user(session, principal)
    if user.school_id is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="School context required")
    allowed = set(roles or ())
    if allowed and user.role.value not in allowed:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Role is not permitted")
    return user


async def require_teacher_console_actor(session: AsyncSession, principal: AuthPrincipal) -> User:
    actor = await require_school_actor(session, principal)
    if actor.role.value == "teacher":
        return actor
    if actor.role.value not in ADMIN_ROLES:
        raise HTTPException(403, detail={"code": "teacher_scope_required"})
    assigned = await session.scalar(
        select(AdminScopeAssignment.id)
        .join(Admin, Admin.id == AdminScopeAssignment.admin_id)
        .where(
            Admin.user_id == actor.id,
            Admin.school_id == actor.school_id,
            AdminScopeAssignment.scope == PermissionScope.TEACHER,
            AdminScopeAssignment.revoked_at.is_(None),
        )
        .limit(1)
    )
    if assigned is None:
        raise HTTPException(403, detail={"code": "teacher_scope_required"})
    return actor


async def can_be_class_teacher(session: AsyncSession, user: User) -> bool:
    if user.role.value == "teacher":
        return True
    if user.role.value not in ADMIN_ROLES or user.status.value != "active":
        return False
    return bool(
        await session.scalar(
            select(AdminScopeAssignment.id)
            .join(Admin, Admin.id == AdminScopeAssignment.admin_id)
            .where(
                Admin.user_id == user.id,
                Admin.school_id == user.school_id,
                AdminScopeAssignment.scope == PermissionScope.TEACHER,
                AdminScopeAssignment.revoked_at.is_(None),
            )
            .limit(1)
        )
    )


async def require_teacher_console_class(session: AsyncSession, actor: User, class_id: UUID) -> None:
    assigned = await session.scalar(
        select(TeacherClassAssignment.id)
        .where(
            TeacherClassAssignment.class_id == class_id,
            TeacherClassAssignment.teacher_id == actor.id,
            TeacherClassAssignment.school_id == actor.school_id,
            TeacherClassAssignment.removed_at.is_(None),
        )
        .limit(1)
    )
    if assigned is None:
        raise HTTPException(404, detail={"code": "class_not_assigned"})


async def require_school_resource(
    session: AsyncSession,
    principal: AuthPrincipal,
    resource_school_id: UUID | None,
) -> User:
    user = await require_school_actor(session, principal)
    if resource_school_id is not None and user.school_id != resource_school_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resource not found")
    return user


async def can_access_student(
    session: AsyncSession,
    actor: User,
    student_id: UUID,
) -> bool:
    if actor.id == student_id:
        return True
    student = await session.get(User, student_id)
    if student is None or student.school_id is None or actor.school_id is None:
        # A /me learner is reachable by nobody but themselves, and an account
        # with no school reaches nobody else. Said outright: two NULL
        # school_ids compare equal in Python, which is how one individual
        # would otherwise have passed the next line for another.
        return False
    if student.school_id != actor.school_id:
        return False
    if actor.role.value in {"senco_admin", "other_admin"}:
        return True
    if actor.role.value != "teacher":
        return False
    from nevo.learning_support.grants import holds_learning_support

    if await holds_learning_support(session, actor):
        return True
    return bool(
        await session.scalar(
            select(TeacherClassAssignment.id)
            .join(
                StudentClassEnrollment,
                StudentClassEnrollment.class_id == TeacherClassAssignment.class_id,
            )
            .where(
                StudentClassEnrollment.student_id == student_id,
                TeacherClassAssignment.teacher_id == actor.id,
                TeacherClassAssignment.removed_at.is_(None),
            )
            .limit(1)
        )
    )


async def require_student_access(
    session: AsyncSession,
    principal: AuthPrincipal,
    student_id: UUID,
) -> User:
    actor = await actor_user(session, principal)
    if not await can_access_student(session, actor, student_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Student not found")
    return actor


async def require_teaching_access(
    session: AsyncSession,
    principal: AuthPrincipal,
    student_id: UUID,
) -> User:
    """Student access, narrowed for the teaching reads (S123, Lydia L131).

    A Learning Support holder reaches every child in the school, but the
    teaching sections of a profile - progress, sittings, recommendations,
    returned work - are for the child's own teachers. A teacher who holds
    Learning Support and does not teach this child is refused here, so the
    boundary holds beyond the screen. Admins and the child's teachers are
    unchanged.
    """

    actor = await require_student_access(session, principal, student_id)
    if actor.role.value != "teacher":
        return actor
    teaches = await session.scalar(
        select(TeacherClassAssignment.id)
        .join(
            StudentClassEnrollment,
            StudentClassEnrollment.class_id == TeacherClassAssignment.class_id,
        )
        .where(
            StudentClassEnrollment.student_id == student_id,
            TeacherClassAssignment.teacher_id == actor.id,
            TeacherClassAssignment.removed_at.is_(None),
        )
        .limit(1)
    )
    if teaches is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "not_teaching_this_child",
                "message": "This part of the profile is for the child's teachers.",
            },
        )
    return actor


async def require_class_access(
    session: AsyncSession,
    principal: AuthPrincipal | User,
    class_id: UUID,
) -> Class:
    actor = (
        principal if isinstance(principal, User) else await require_school_actor(session, principal)
    )
    school_class = await session.get(Class, class_id)
    if school_class is None or school_class.school_id != actor.school_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Class not found")
    if actor.role.value == "teacher":
        assignment = await session.scalar(
            select(TeacherClassAssignment.id).where(
                TeacherClassAssignment.class_id == class_id,
                TeacherClassAssignment.teacher_id == actor.id,
                TeacherClassAssignment.removed_at.is_(None),
            )
        )
        if assignment is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Class not found")
    return school_class


async def require_approved_lessons(
    session: AsyncSession,
    lesson_ids: Iterable[UUID],
) -> None:
    """Refuse to put a lesson in front of children before a teacher clears it.

    SCRUM-37: approval is manual and deliberate, and the teacher stays in
    control of what reaches students. Assignment is the moment that control is
    exercised or lost, and there are two routes to it - one lesson at a time
    and several at once - so the check lives here rather than in either of
    them. A gate on one door is not a gate.

    The current lesson-wide sign-offs are mandatory. Per-section approvals
    remain visible for review, but cannot substitute for the professional
    decision over the complete lesson.
    """

    from sqlalchemy import func

    from nevo.api.lesson_review import outstanding_key_points
    from nevo.db.models.content import Lesson, LessonSegment

    wanted = list(dict.fromkeys(lesson_ids))
    if not wanted:
        return
    section_rows = (
        await session.execute(
            select(Lesson.id, Lesson.title, func.count(LessonSegment.id))
            .join(LessonSegment, LessonSegment.lesson_id == Lesson.id)
            .where(
                Lesson.id.in_(wanted),
                LessonSegment.needs_review.is_(True),
                LessonSegment.approved_at.is_(None),
            )
            .group_by(Lesson.id, Lesson.title)
        )
    ).all()
    unsettled = await outstanding_key_points(session, wanted)
    titles = {lesson_id: title for lesson_id, title, _ in section_rows}
    section_counts = {lesson_id: int(count) for lesson_id, _, count in section_rows}
    from nevo.api.lesson_review import _review_result

    lessons = await session.scalars(select(Lesson).where(Lesson.id.in_(wanted)))
    steps_left: dict[UUID, list[str]] = {}
    for lesson in lessons:
        review = await _review_result(session, lesson)
        if not review.ready_to_assign:
            section_counts[lesson.id] = max(1, section_counts.get(lesson.id, 0))
            steps_left[lesson.id] = list(review.outstanding_review_steps)
        else:
            section_counts.pop(lesson.id, None)
    if unsettled:
        missing = [key for key in unsettled if key not in titles]
        if missing:
            named = await session.execute(
                select(Lesson.id, Lesson.title).where(Lesson.id.in_(missing))
            )
            titles.update({row[0]: row[1] for row in named.all()})
    segments_left = section_counts
    outstanding = sorted(set(segments_left) | set(unsettled), key=lambda key: str(titles.get(key)))
    if not outstanding:
        return
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail={
            "code": "lesson_not_approved",
            # The refusal names what is outstanding, because a teacher who is
            # told only "not ready" has nowhere to go: LR-07.
            "message": "; ".join(
                _outstanding_phrase(
                    str(titles.get(lesson_id) or "This lesson"),
                    segments=segments_left.get(lesson_id, 0),
                    key_points=unsettled.get(lesson_id, 0),
                    steps=steps_left.get(lesson_id, []),
                )
                for lesson_id in outstanding
            ),
            "lessons": [
                {
                    "lessonId": str(lesson_id),
                    "unapprovedSegmentCount": segments_left.get(lesson_id, 0),
                    "outstandingKeyPointCount": unsettled.get(lesson_id, 0),
                    # Which step, not just that there is one. A teacher told
                    # only that they cannot assign does not know whether it
                    # is pictures, checks or rewrites.
                    "outstandingReviewSteps": steps_left.get(lesson_id, []),
                }
                for lesson_id in outstanding
            ],
        },
    )


#: What a teacher calls each review step, since the stored names are not
#: what the screen says. "pictures" rather than media, because that is the
#: word in the ruling and on the tab.
REVIEW_STEP_NAMES = {
    "key_points": "key points",
    "rewrites": "rewrites",
    "guided_steps": "guided steps",
    "checks": "checks",
    "calculation_parts": "calculation parts",
    "media": "pictures",
    "safety_hold": "content held for safety review",
}


def _outstanding_phrase(
    title: str, *, segments: int, key_points: int, steps: list[str] | None = None
) -> str:
    parts = []
    if key_points:
        parts.append(f"{key_points} key point{'s' if key_points != 1 else ''} to check")
    if segments:
        parts.append(f"{segments} segment{'s' if segments != 1 else ''} to approve")
    # Named, because "not ready" leaves a teacher with nowhere to go and no
    # way to tell pictures from checks from rewrites.
    named = [REVIEW_STEP_NAMES.get(step, step) for step in steps or []]
    if named:
        parts.append(f"{' and '.join(named)} still to sign off")
    if not parts:
        parts.append("review not complete")
    return f"{title}: {', '.join(parts)}"


async def covered_by_a_current_invoice(session: AsyncSession, school_id: UUID) -> bool:
    """Whether a child joining this school now may start straight away.

    SCRUM-309/SCRUM-312 era ruling, Lydia 7 November: a child activates when
    they are covered by an invoice that is not overdue. One rule at the point
    of activation rather than three rules on three routes, because a rule
    that lives in one path gets bypassed by the other two - adding one child
    checked an invoice, while a class upload and a child setting their own
    PIN from an invite did not.

    Deliberately not "paid". Paid before active punishes a child for the
    bursar's timing and would stop a whole school starting on day one: at the
    start of a term the invoice exists and is not yet due, so nothing is
    blocked. What this prevents is children piling onto a roster a school has
    stopped paying for.

    A school with no invoice at all has not been billed yet, so there is
    nothing for a child to be outside of and they start normally.
    """

    from nevo.db.models.billing import Invoice
    from nevo.domain.billing.vocabulary import InvoiceStatus

    invoices = (
        await session.execute(
            select(Invoice.status, Invoice.due_at, Invoice.access_until).where(
                Invoice.school_id == school_id
            )
        )
    ).all()
    if not invoices:
        return True
    today = datetime.now(UTC).date()
    # S97: a reversed payment's invoice keeps the school covered until its
    # access_until, fourteen days on, then this rule takes over as usual.
    return not any(
        status is not InvoiceStatus.PAID
        and due_at is not None
        and max(due_at, access_until or due_at) < today
        for status, due_at, access_until in invoices
    )


#: What a child's player is told when the lesson it has open was withdrawn.
LESSON_WITHDRAWN_MESSAGE = "Your teacher has taken this lesson off your list."


async def lesson_withdrawal(session: AsyncSession, student_id: UUID, lesson_id: UUID) -> str | None:
    """The reason a lesson was withdrawn from this child, or None if it was not.

    Withdrawn means every assignment of it to the child is cancelled and at
    least one was: a lesson never assigned is not withdrawn, it is absent.
    S52: an open online sitting learns this on its next save, answer or
    signal batch, as an offline copy already did on its next status check.
    """
    from nevo.db.models.frontend_support import LessonAssignment

    rows = (
        await session.execute(
            select(LessonAssignment.status, LessonAssignment.cancellation_reason)
            .where(
                LessonAssignment.student_id == student_id,
                LessonAssignment.lesson_id == lesson_id,
            )
            .order_by(LessonAssignment.updated_at.desc())
        )
    ).all()
    if not rows or any(row_status != "cancelled" for row_status, _ in rows):
        return None
    return rows[0][1] or "withdrawn"


def lesson_withdrawn_error(reason: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_410_GONE,
        detail={"code": "lesson_withdrawn", "reason": reason, "message": LESSON_WITHDRAWN_MESSAGE},
    )
