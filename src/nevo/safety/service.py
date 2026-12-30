"""Queries and writes behind the safeguarding and safety-review endpoints."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import Row, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.api.safety_retention import NOT_ACTIONABLE_ALONE
from nevo.db.models.account import Class, StudentClassEnrollment, User
from nevo.db.models.frontend_support import NotificationEmailDelivery
from nevo.db.models.safety import (
    ContentSafetyEvent,
    SafeguardingNotice,
    SafetyEventOpening,
    SafetyReviewAccess,
)

WEEKLY_METRICS_POLICY_VERSION = "child-safety-2026-11-v2"


class SafetyReviewNotFound(Exception):
    pass


class SafetyReviewAlreadyLabelled(Exception):
    pass


class SafetyEventNotFound(Exception):
    pass


async def weekly_metrics(session: AsyncSession, school_id: UUID) -> dict[str, object]:
    rows = await session.execute(
        select(ContentSafetyEvent.categories, ContentSafetyEvent.review_label).where(
            ContentSafetyEvent.school_id == school_id,
            ContentSafetyEvent.policy_version == WEEKLY_METRICS_POLICY_VERSION,
            ContentSafetyEvent.created_at >= datetime.now(UTC) - timedelta(days=7),
        )
    )
    counts: dict[str, dict[str, int]] = {}
    for categories, label in rows:
        for category in set(categories or []):
            entry = counts.setdefault(
                category, {"findings": 0, "falsePositives": 0, "truePositives": 0}
            )
            entry["findings"] += 1
            if label == "false_positive":
                entry["falsePositives"] += 1
            elif label == "true_positive":
                entry["truePositives"] += 1
    return {
        "windowDays": 7,
        "categories": [
            {
                "category": category,
                **entry,
                "falsePositiveRate": (
                    entry["falsePositives"] / (entry["falsePositives"] + entry["truePositives"])
                    if entry["falsePositives"] + entry["truePositives"]
                    else None
                ),
                "needsLydiaReview": (
                    entry["truePositives"] == 0
                    and entry["falsePositives"] > 0
                    and entry["falsePositives"] / entry["findings"] > 0.5
                ),
            }
            for category, entry in sorted(counts.items())
        ],
    }


async def review_queue(
    session: AsyncSession, school_id: UUID, limit: int
) -> list[ContentSafetyEvent]:
    rows = await session.scalars(
        select(ContentSafetyEvent)
        .where(
            ContentSafetyEvent.school_id == school_id,
            or_(
                ContentSafetyEvent.findings.is_not(None),
                ContentSafetyEvent.review_material.is_not(None),
            ),
            ContentSafetyEvent.review_label.is_(None),
        )
        .order_by(ContentSafetyEvent.created_at.desc())
        .limit(limit)
    )
    return list(rows)


async def review_detail(
    session: AsyncSession, school_id: UUID, event_id: UUID, actor_id: UUID
) -> ContentSafetyEvent:
    row = await session.get(ContentSafetyEvent, event_id)
    if (
        row is None
        or row.school_id != school_id
        or (row.findings is None and row.review_material is None)
        or row.review_material is None
        or row.material_expires_at is None
        or row.material_expires_at <= datetime.now(UTC)
    ):
        raise SafetyReviewNotFound()
    session.add(SafetyReviewAccess(event_id=row.id, actor_user_id=actor_id, action="read_material"))
    await session.commit()
    return row


async def label_review(
    session: AsyncSession,
    school_id: UUID,
    event_id: UUID,
    actor_id: UUID,
    label: Literal["true_positive", "false_positive", "uncertain"],
) -> ContentSafetyEvent:
    row = await session.get(ContentSafetyEvent, event_id, with_for_update=True)
    if (
        row is None
        or row.school_id != school_id
        or (row.findings is None and row.review_material is None)
    ):
        raise SafetyReviewNotFound()
    if row.review_label is not None:
        raise SafetyReviewAlreadyLabelled()
    row.review_label = label
    row.reviewed_by = actor_id
    row.reviewed_at = datetime.now(UTC)
    session.add(SafetyReviewAccess(event_id=row.id, actor_user_id=actor_id, action="label"))
    await session.commit()
    return row


async def classes_for_student(
    session: AsyncSession, student_id: UUID | None
) -> tuple[UUID | None, str | None, list[str]]:
    """S56: the child's current (unarchived) classes: first id, first name, all names."""
    if student_id is None:
        return None, None, []
    rows = (
        await session.execute(
            select(Class.id, Class.name)
            .join(StudentClassEnrollment, StudentClassEnrollment.class_id == Class.id)
            .where(StudentClassEnrollment.student_id == student_id, Class.archived_at.is_(None))
            .order_by(Class.name)
        )
    ).all()
    if not rows:
        return None, None, []
    return rows[0][0], rows[0][1], [row[1] for row in rows]


async def safety_event_names(
    session: AsyncSession, row: ContentSafetyEvent
) -> tuple[str, str | None]:
    """The student's and reviewer's display names for a safety-event row."""
    student = await session.get(User, row.student_id)
    reviewer = await session.get(User, row.acknowledged_by) if row.acknowledged_by else None
    student_name = (
        " ".join(filter(None, (student.first_name, student.last_name))) if student else ""
    )
    reviewer_name = (
        " ".join(filter(None, (reviewer.first_name, reviewer.last_name))) if reviewer else None
    )
    return student_name, reviewer_name


async def told_about(session: AsyncSession, event_id: UUID) -> list[Row[Any]]:
    """The record of who Nevo told: outcome, name, when, and when emailed."""

    return list(
        await session.execute(
            select(
                SafeguardingNotice.outcome,
                SafeguardingNotice.recipient_name,
                SafeguardingNotice.created_at,
                NotificationEmailDelivery.delivered_at,
            )
            .outerjoin(
                NotificationEmailDelivery,
                NotificationEmailDelivery.notification_id == SafeguardingNotice.notification_id,
            )
            .where(SafeguardingNotice.event_id == event_id)
            .order_by(SafeguardingNotice.created_at)
        )
    )


async def log_openings(
    session: AsyncSession,
    actor: User,
    event_ids: Iterable[UUID],
    place: Literal["list", "seen", "profile"],
) -> None:
    """S213: who was handed each entry, and when. Kept before it is handed over.

    A failure here is raised, so that no entry is read without its line.
    """

    name = " ".join(filter(None, (actor.first_name, actor.last_name))) or actor.email or ""
    session.add_all(
        SafetyEventOpening(
            event_id=event_id, opened_by_user_id=actor.id, opened_by_name=name, place=place
        )
        for event_id in event_ids
    )
    await session.commit()


async def pending_safety_events(
    session: AsyncSession,
    school_id: UUID,
    *,
    pending_only: bool,
    limit: int,
    before: datetime | None,
    actionable_filter,
    student_id: UUID | None = None,
) -> list[ContentSafetyEvent]:
    """Learning Support holders only; never child questions or responses."""
    query = (
        select(ContentSafetyEvent)
        .join(User, User.id == ContentSafetyEvent.student_id)
        .where(
            ContentSafetyEvent.school_id == school_id,
            User.school_id == school_id,
            User.role == "student",
            ContentSafetyEvent.action.in_(["block", "safeguard"]),
            actionable_filter,
        )
    )
    if student_id is not None:
        query = query.where(ContentSafetyEvent.student_id == student_id)
    if pending_only:
        query = query.where(ContentSafetyEvent.acknowledged_at.is_(None))
    if before is not None:
        query = query.where(ContentSafetyEvent.created_at < before)
    rows = await session.scalars(query.order_by(ContentSafetyEvent.created_at.desc()).limit(limit))
    return list(rows)


async def acknowledge_safety_event(
    session: AsyncSession, school_id: UUID, event_id: UUID, actor_id: UUID
) -> ContentSafetyEvent:
    row = await session.get(ContentSafetyEvent, event_id, with_for_update=True)
    student = await session.get(User, row.student_id) if row and row.student_id else None
    if (
        row is None
        or row.school_id != school_id
        or row.action not in {"block", "safeguard"}
        # Not acknowledgeable either, or a holder could clear something the
        # list never showed them and the two reads would disagree.
        or list(row.categories or ()) == [NOT_ACTIONABLE_ALONE]
        or student is None
        or student.school_id != school_id
        or student.role.value != "student"
    ):
        raise SafetyEventNotFound()
    if row.acknowledged_at is None:
        row.acknowledged_at, row.acknowledged_by = datetime.now(UTC), actor_id
    await session.commit()
    return row
