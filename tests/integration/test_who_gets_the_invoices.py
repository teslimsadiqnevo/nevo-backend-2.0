"""S97: who a school's billing emails go to, and the founding admin by default."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import update

from tests.integration.test_me_identity import URL
from tests.integration.test_payment_reversal_and_scoped_notices import _school_with_admins

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]


def test_contacts_get_what_they_are_set_to_and_somebody_always_gets_the_invoice(me):
    from nevo.billing.issuance import invoice_emails
    from nevo.billing.repositories import SqlAlchemyBillingRepository
    from nevo.db.models.permission import Admin
    from nevo.domain.billing.entities import BillingContactUpdate

    _, _, sessions = me

    async def run():
        async with sessions.begin() as session:
            school, admins = await _school_with_admins(session, billing_holder=True)
            school_id, founder = school.id, admins[0]
            founder_id, founder_email = founder.id, founder.email
            # Both were made in the same moment here, so say who came first.
            await session.execute(
                update(Admin)
                .where(Admin.user_id == founder_id)
                .values(created_at=datetime.now(UTC) - timedelta(days=1))
            )

        async def sent(kind):
            async with sessions() as session:
                return await invoice_emails(session, school_id, kind)

        assert await sent("issued") == ({founder_email}, True)

        def contact(email, **said):
            return BillingContactUpdate(
                email=email,
                phone=None,
                address_line1="1 School Road",
                address_line2=None,
                city="Lagos",
                region=None,
                postal_code=None,
                country="Nigeria",
                **said,
            )

        billing = SqlAlchemyBillingRepository(sessions)
        who = {"school_id": school_id, "actor_user_id": founder_id}
        late = await billing.add_billing_contact(
            **who,
            update_data=contact(
                "late@nevolearning-tests.com", name="Grace Eze", receives="attention_only"
            ),
        )
        assert await sent("issued") == ({founder_email}, True)
        assert await sent("reminder_overdue") == ({"late@nevolearning-tests.com"}, False)
        await billing.add_billing_contact(
            **who, update_data=contact("bursar@nevolearning-tests.com", role="Bursar")
        )
        assert await sent("issued") == ({"bursar@nevolearning-tests.com"}, False)
        assert len((await sent("reversed"))[0]) == 2

        # An app that does not send the new fields leaves them as they are.
        kept = await billing.edit_billing_contact(
            contact_id=late.id, **who, update_data=contact("late@nevolearning-tests.com")
        )
        assert (kept.name, kept.receives) == ("Grace Eze", "attention_only")
        cleared = await billing.edit_billing_contact(
            contact_id=late.id, **who, update_data=contact("late@nevolearning-tests.com", name="")
        )
        assert cleared.name is None

    asyncio.run(run())
