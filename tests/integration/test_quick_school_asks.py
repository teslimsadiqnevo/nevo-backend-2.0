"""The 8 Dec school asks fixed in one pass (S66 and the rest of the quick ones)."""

import asyncio
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest

from tests.integration.test_me_identity import URL, me  # noqa: F401

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]


def test_s66_a_past_invoice_keeps_the_name_it_was_issued_under(me):  # noqa: F811
    from nevo.billing.repositories import SqlAlchemyBillingRepository
    from nevo.db.models.account import School
    from nevo.db.models.billing import Invoice

    _, _, sessions = me
    tag = uuid.uuid4().hex[:6]

    async def run():
        async with sessions.begin() as session:
            school = School(
                name="Old Name College",
                school_code=uuid.uuid4().hex[:10].upper(),
                school_url_slug=f"s66-{tag}",
            )
            session.add(school)
            await session.flush()
            session.add(
                Invoice(
                    invoice_number=f"S66-{tag}",
                    school_id=school.id,
                    issued_at=date.today(),
                    amount=Decimal("10.00"),
                    status="pending",
                    due_at=date.today() + timedelta(days=14),
                    pdf_url="/x.pdf",
                    school_name_at_issue=school.name,
                )
            )
            school_id = school.id
        async with sessions.begin() as session:
            (await session.get(School, school_id)).name = "New Name College"
        repository = SqlAlchemyBillingRepository(sessions)
        return await repository.invoice_pdf_record(school_id=school_id, invoice_number=f"S66-{tag}")

    record = asyncio.run(run())
    assert record.school_name == "Old Name College"


def test_s67_a_pending_request_names_the_guardian_it_went_to(me):  # noqa: F811
    from datetime import UTC, datetime

    from nevo.consent.summary import student_consent_summaries
    from nevo.db.models.account import School, User
    from nevo.db.models.consent import ConsentInvitation, ConsentNotificationOutbox, ParentLink
    from nevo.domain.consent.vocabulary import ParentContactMethod

    _, _, sessions = me
    tag = uuid.uuid4().hex[:6]

    async def run():
        async with sessions.begin() as session:
            school = School(
                name="S67",
                school_code=uuid.uuid4().hex[:10].upper(),
                school_url_slug=f"s67-{tag}",
            )
            session.add(school)
            await session.flush()
            admin = User(
                school_id=school.id,
                role="other_admin",
                status="active",
                auth_method="email_password",
                email=f"a-{tag}@nevolearning-tests.com",
                first_name="Ada",
            )
            child = User(
                school_id=school.id,
                role="student",
                status="active",
                auth_method="pin",
                first_name="Tunde",
            )
            session.add_all([admin, child])
            await session.flush()
            link = ParentLink(
                school_id=school.id,
                student_id=child.id,
                parent_name="Mrs Bello",
                parent_contact=f"p-{tag}@nevolearning-tests.com",
                contact_method=ParentContactMethod.EMAIL,
            )
            session.add(link)
            await session.flush()
            invitation = ConsentInvitation(
                parent_link_id=link.id,
                school_id=school.id,
                student_id=child.id,
                token_digest=uuid.uuid4().hex + uuid.uuid4().hex,
                requested_by_user_id=admin.id,
                created_at=datetime.now(UTC),
                expires_at=datetime.now(UTC) + timedelta(days=30),
            )
            session.add(invitation)
            await session.flush()
            session.add(
                ConsentNotificationOutbox(
                    invitation_id=invitation.id,
                    contact_method=ParentContactMethod.EMAIL,
                    destination=link.parent_contact,
                    consent_url="https://x",
                )
            )
            await session.flush()
            summaries = await student_consent_summaries(session, [child.id])
            return summaries[child.id], link.id

    summary, link_id = asyncio.run(run())
    assert summary.actor_name == "Ada"
    assert summary.recipient_name == "Mrs Bello"
    assert summary.recipient_parent_link_id == link_id
