"""S101: a school's update reaches its parents, and the parent's switch governs email."""

import asyncio
import uuid

import pytest
from sqlalchemy import select

from tests.integration.test_me_identity import URL

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]


def test_a_class_update_reaches_each_parent_once(me):
    from nevo.api.parent_updates import ParentUpdateWrite, _send
    from nevo.db.models.account import School, User
    from nevo.db.models.consent import ParentLink
    from nevo.db.models.frontend_support import Notification

    _, _, sessions = me

    async def run():
        async with sessions.begin() as session:
            school = School(
                name="Updates",
                school_code=uuid.uuid4().hex[:10].upper(),
                school_url_slug=f"upd-{uuid.uuid4().hex[:8]}",
            )
            session.add(school)
            await session.flush()
            parent = User(
                school_id=school.id,
                role="parent_guardian",
                status="active",
                auth_method="email_password",
                first_name="Ngozi",
                email=f"p-{uuid.uuid4().hex[:6]}@nevolearning-tests.com",
            )
            kids = [
                User(
                    school_id=school.id,
                    role="student",
                    status="active",
                    auth_method="pin",
                    first_name=name,
                    login_identifier=f"NV-{uuid.uuid4().hex[:6]}",
                )
                for name in ("Ayo", "Bisi")
            ]
            session.add_all([parent, *kids])
            await session.flush()
            for kid in kids:
                session.add(
                    ParentLink(
                        school_id=school.id,
                        student_id=kid.id,
                        parent_id=parent.id,
                        account_created=True,
                        parent_name="Ngozi",
                        parent_contact=parent.email,
                        contact_method="email",
                    )
                )
            session.add(
                ParentLink(
                    school_id=school.id,
                    student_id=kids[1].id,
                    parent_name="Obi",
                    parent_contact="obi@nevolearning-tests.com",
                    contact_method="email",
                )
            )
            ids = [kid.id for kid in kids]
            parent_id = parent.id
        async with sessions() as session:
            sent = await _send(
                session, ids, ParentUpdateWrite(title="Sports day", message="Friday at 10.")
            )
        async with sessions() as session:
            rows = list(
                await session.scalars(
                    select(Notification).where(Notification.recipient_id == parent_id)
                )
            )
        return sent, rows

    sent, rows = asyncio.run(run())
    assert (sent.sent_count, sent.without_account_count) == (1, 1)
    (row,) = rows
    assert row.category == "school_updates" and row.type == "school_update"


def test_a_parents_screen_offers_the_email_updates_switch():
    from nevo.domain.accounts.vocabulary import (
        NOTIFICATION_CATEGORIES_BY_SCOPE,
        NotificationCategory,
        notification_scope,
    )

    scope = notification_scope("parent_guardian")
    assert scope == "parent"
    assert NOTIFICATION_CATEGORIES_BY_SCOPE[scope][0] is NotificationCategory.SCHOOL_UPDATES
