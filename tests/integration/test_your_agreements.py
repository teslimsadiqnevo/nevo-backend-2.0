"""S192: each account reads the versions it accepted; S193: the school's new agreement."""

import asyncio
import uuid
from datetime import UTC, datetime

import httpx
import pytest
from fastapi import FastAPI

from tests.integration.test_me_identity import URL

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]

WHEN = datetime(2026, 12, 20, 9, tzinfo=UTC)


def _people(sessions):
    from nevo.db.models.account import ConsentRecord, School, User
    from nevo.db.models.consent import ParentLink
    from nevo.db.models.product import DpaAcceptance
    from nevo.domain.consent.vocabulary import ParentContactMethod

    tag = uuid.uuid4().hex[:8]

    async def run():
        async with sessions.begin() as session:
            school = School(
                name="Agreements", school_code=tag.upper(), school_url_slug=f"agr-{tag}"
            )
            session.add(school)
            await session.flush()

            def person(role, name, **extra):
                return User(
                    **{
                        "school_id": school.id,
                        "role": role,
                        "status": "active",
                        "auth_method": "email_password",
                        "first_name": name,
                        "email": f"{name.lower()}-{tag}@nevolearning-tests.com",
                        **extra,
                    }
                )

            admin = person("senco_admin", "Ada", email_confirmed_at=WHEN)
            teacher = person("teacher", "Tola")
            child = person("student", "Bisi", auth_method="pin", email=None)
            mother = person("parent_guardian", "Ngozi")
            father = person("parent_guardian", "Emeka")
            learner = person(
                "student",
                "Kemi",
                school_id=None,
                account_type="individual",
                terms_version="2026-09-v1",
                terms_accepted_at=WHEN,
            )
            session.add_all([admin, teacher, child, mother, father, learner])
            await session.flush()
            for parent in (mother, father):
                session.add(
                    ParentLink(
                        school_id=school.id,
                        student_id=child.id,
                        parent_id=parent.id,
                        parent_name=parent.first_name,
                        parent_contact=parent.email,
                        contact_method=ParentContactMethod.EMAIL,
                        account_created=True,
                    )
                )
            session.add(
                ConsentRecord(
                    subject_user_id=child.id,
                    consent_type="cross_border_transfer",
                    status="confirmed",
                    confirmation_source="parent",
                    confirmed_by_parent_id=mother.id,
                    confirmed_via="digital",
                    confirmed_at=WHEN,
                    notice_version="2026-09-v1",
                )
            )
            session.add(
                DpaAcceptance(
                    school_id=school.id,
                    version="2026-10",
                    accepted_by_user_id=admin.id,
                    accepted_at=WHEN,
                )
            )
            await session.flush()
            return {
                p.first_name: (p.id, str(getattr(p.role, "value", p.role)))
                for p in (admin, teacher, mother, father, learner)
            }

    return asyncio.run(run())


def _get(sessions, person, url):
    from nevo.api.agreements import router as agreements
    from nevo.api.auth import authenticated_principal
    from nevo.api.dependencies import database_session
    from nevo.domain.auth.entities import AuthPrincipal

    app = FastAPI()
    app.include_router(agreements)

    async def db():
        async with sessions() as session:
            yield session

    app.dependency_overrides[database_session] = db
    app.dependency_overrides[authenticated_principal] = lambda: AuthPrincipal(
        user_id=person[0], role=person[1], session_id=uuid.uuid4()
    )

    async def go():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://t"
        ) as client:
            return await client.get(url)

    return asyncio.run(go())


def test_each_account_reads_what_it_accepted(me):
    _, _, sessions = me
    people = _people(sessions)

    def rows(name):
        response = _get(sessions, people[name], "/api/v1/agreements/me")
        assert response.status_code == 200, response.text
        return response.json()["agreements"]

    learner = {row["document"]: row for row in rows("Kemi")}
    assert set(learner) == {"learner_terms", "acceptable_use"}
    assert {row["acceptedVersion"] for row in learner.values()} == {"2026-09-v1"}

    school = {row["document"]: row for row in rows("Ada")}
    dsa = school["data_sharing_agreement"]
    assert (dsa["acceptedVersion"], dsa["currentVersion"]) == ("2026-10", "1.0")
    assert dsa["acceptedByName"] == "Ada" and dsa["isCurrent"] is False
    # Nothing records these two at setup, so nothing is claimed.
    assert school["school_terms"]["acceptedVersion"] is None
    assert school["school_terms"]["isCurrent"] is None

    (consent,) = rows("Ngozi")
    assert consent["childFirstName"] == "Bisi"
    assert consent["consentType"] == "cross_border_transfer"
    assert (consent["acceptedVersion"], consent["currentVersion"]) == ("2026-09-v1", "1.0")
    # The other parent did not give it, so it is not listed as theirs.
    assert rows("Emeka") == []

    assert _get(sessions, people["Tola"], "/api/v1/agreements/me").status_code == 403
