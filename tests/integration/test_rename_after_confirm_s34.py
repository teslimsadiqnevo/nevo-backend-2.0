"""S34: renaming, dropping or merging a class after Confirm reaches the class itself."""

import asyncio
import uuid

import pytest
from sqlalchemy import select

from tests.integration.test_me_identity import URL
from tests.integration.test_onboarding_activation_s53 import _client
from tests.integration.test_onboarding_pay_s9 import _post

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]


def _school(sessions):
    from nevo.db.models.account import School, User
    from nevo.db.models.onboarding import OnboardingRow, SchoolOnboarding
    from nevo.domain.onboarding.vocabulary import OnboardingRowKind

    tag = uuid.uuid4().hex[:6]

    async def run():
        async with sessions.begin() as session:
            school = School(
                name="S34",
                school_code=uuid.uuid4().hex[:10].upper(),
                school_url_slug=f"s34-{tag}",
            )
            session.add(school)
            await session.flush()
            admin = User(
                school_id=school.id,
                role="other_admin",
                status="active",
                auth_method="email_password",
                email=f"admin-{tag}@nevolearning-tests.com",
            )
            session.add(admin)
            record = SchoolOnboarding(school_id=school.id)
            session.add(record)
            await session.flush()
            for n, name in enumerate(["JSS 1A", "JSS 1A", "JSS 1B", "JSS 1C"]):
                session.add(
                    OnboardingRow(
                        onboarding_id=record.id,
                        kind=OnboardingRowKind.STUDENT,
                        row_number=n + 1,
                        values={"first_name": f"C{n}", "admission_number": f"{tag}-{n}"},
                        class_name=name,
                        normalised_class_name=name.casefold(),
                    )
                )
            return admin.id, school.id

    return asyncio.run(run())


def _live_classes(sessions, school_id):
    from nevo.db.models.account import Class

    async def run():
        async with sessions() as session:
            return sorted(
                (item.name, item.id)
                for item in await session.scalars(
                    select(Class).where(Class.school_id == school_id, Class.archived_at.is_(None))
                )
            )

    return asyncio.run(run())


def _patch(app, body):
    import httpx

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://t"
        ) as client:
            return await client.patch("/api/v1/onboarding/classes", json=body)

    return asyncio.run(run())


def test_edits_after_confirm_reach_the_classes(me):
    _, _, sessions = me
    admin_id, school_id = _school(sessions)
    app = _client(sessions, admin_id)
    assert _post(app, "/api/v1/onboarding/confirm").status_code == 200
    (a_name, a_id), (b_name, _), (c_name, _) = _live_classes(sessions, school_id)
    assert (a_name, b_name, c_name) == ("JSS 1A", "JSS 1B", "JSS 1C")

    # Rename: the same class, under its new name; nothing split.
    renamed = _patch(app, {"corrections": [{"normalisedName": "jss 1a", "renameTo": "JSS 1 Gold"}]})
    assert renamed.status_code == 200, renamed.text
    names = _live_classes(sessions, school_id)
    assert [name for name, _ in names] == ["JSS 1 Gold", "JSS 1B", "JSS 1C"]
    assert dict(names)["JSS 1 Gold"] == a_id

    # Rename into an existing class: a merge, and the emptied class goes.
    _patch(app, {"corrections": [{"normalisedName": "jss 1c", "renameTo": "JSS 1 Gold"}]})
    # Drop: the class goes with its rows.
    _patch(app, {"corrections": [{"normalisedName": "jss 1b", "drop": True}]})
    assert _live_classes(sessions, school_id) == [("JSS 1 Gold", a_id)]

    state = _post(app, "/api/v1/onboarding/confirm").json()
    assert [(item["name"], item["studentCount"]) for item in state["classes"]] == [
        ("JSS 1 Gold", 3)
    ]


def test_s76_no_drop_once_the_invoice_is_raised(me):
    from datetime import date, timedelta
    from decimal import Decimal

    from nevo.db.models.billing import Invoice
    from nevo.db.models.onboarding import SchoolOnboarding

    _, _, sessions = me
    admin_id, school_id = _school(sessions)
    app = _client(sessions, admin_id)
    assert _post(app, "/api/v1/onboarding/confirm").status_code == 200

    async def raise_invoice():
        async with sessions.begin() as session:
            invoice = Invoice(
                invoice_number=f"S76-{uuid.uuid4().hex[:6]}",
                school_id=school_id,
                issued_at=date.today(),
                amount=Decimal("10.00"),
                status="pending",
                due_at=date.today() + timedelta(days=14),
                pdf_url="/x.pdf",
            )
            session.add(invoice)
            await session.flush()
            record = await session.scalar(
                select(SchoolOnboarding).where(SchoolOnboarding.school_id == school_id)
            )
            record.invoice_id = invoice.id

    asyncio.run(raise_invoice())
    dropped = _patch(app, {"corrections": [{"normalisedName": "jss 1b", "drop": True}]})
    assert dropped.status_code == 409
    assert dropped.json()["detail"]["code"] == "invoice_already_raised"
    renamed = _patch(app, {"corrections": [{"normalisedName": "jss 1b", "renameTo": "JSS 1 Blue"}]})
    assert renamed.status_code == 200, renamed.text
